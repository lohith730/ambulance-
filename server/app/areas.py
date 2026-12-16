"""Road maps for anywhere in India, loaded when someone needs them.

The server starts with one map (the pilot area). When an SOS, or a phone getting its GPS fix,
comes from a place that map does not cover, the roads around that place are downloaded from
OpenStreetMap (the Overpass API), with the hospitals there, and added as a separate "area".
Each area gets two demo ambulances so the whole flow can be tried. All of it is test data:
hospital names are real, but their beds and everything else are invented, and say so.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field

from .geo import LatLng, distance_m, offset
from .network import RoadNetwork
from .osm import DRIVABLE, build_from_osm

# Half the side of the square of roads loaded around a place: 1.4 km gives about 2.8 x 2.8 km,
# the size of the pilot area.
HALF_SIDE_M = float(os.environ.get("AREA_HALF_SIDE_M", "1400"))
MAX_AREAS = int(os.environ.get("MAX_AREAS", "6"))
AREAS_PER_HOUR = int(os.environ.get("AREAS_PER_HOUR", "30"))
MIN_JUNCTIONS = 20
DEMO_CARS = 15
POLICE_POSTS = 3
# Public Overpass servers, tried in turn: each one is busy now and then.
OVERPASS_URLS = [u.strip() for u in os.environ.get("OVERPASS_URLS", ",".join([
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
])).split(",") if u.strip()]
# India, roughly: areas are only made inside this box.
INDIA_BOX = (6.5, 68.0, 35.7, 97.5)  # south, west, north, east


class MapBusy(RuntimeError):
    """No map server answered: the place may be fine, try again in a minute."""


@dataclass
class Area:
    id: str
    name: str
    center: LatLng
    bbox: tuple[float, float, float, float]  # south, west, north, east
    created: float
    last_used: float
    hospitals: list[str] = field(default_factory=list)
    ambulances: list[str] = field(default_factory=list)
    cars: list[str] = field(default_factory=list)

    def json(self) -> dict:
        return {"id": self.id, "name": self.name, "center": list(self.center), "bbox": list(self.bbox),
                "hospitals": len(self.hospitals), "ambulances": len(self.ambulances), "created": self.created}


def in_india(p: LatLng) -> bool:
    s, w, n, e = INDIA_BOX
    return s <= p[0] <= n and w <= p[1] <= e


def box_around(p: LatLng, half: float = HALF_SIDE_M) -> tuple[float, float, float, float]:
    sw, ne = offset(p, -half, -half), offset(p, half, half)
    return (round(sw[0], 5), round(sw[1], 5), round(ne[0], 5), round(ne[1], 5))


def query(bbox: tuple[float, float, float, float]) -> str:
    """Roads, hospitals and place names in one request."""
    b = ",".join(map(str, bbox))
    classes = "|".join(sorted(DRIVABLE))
    return (f'[out:json][timeout:40];'
            f'(way["highway"~"^({classes})$"]["access"!~"^(no|private)$"]["area"!="yes"]({b}););(._;>;);out body;'
            f'nwr["amenity"="hospital"]["name"]({b});out center tags;'
            f'node["place"~"^(city|town|suburb|village|neighbourhood|quarter)$"]["name"]({b});out body;')


def fetch(bbox: tuple[float, float, float, float], timeout: float = 45) -> dict:
    body = urllib.parse.urlencode({"data": query(bbox)}).encode()
    errors = []
    for url in OVERPASS_URLS:
        req = urllib.request.Request(url, data=body, headers={"User-Agent": "smart-ambulance-pilot/0.2"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.load(r)
            if "elements" in data:
                return data
            errors.append(f"{url}: no data")
        except Exception as exc:  # noqa: BLE001 - any failure: try the next server
            errors.append(f"{url}: {exc}")
    raise MapBusy("; ".join(errors))


def place_name(data: dict, center: LatLng) -> str:
    rank = {"city": 0, "town": 1, "suburb": 2, "quarter": 3, "neighbourhood": 4, "village": 5}
    places = [e for e in data["elements"] if e["type"] == "node" and e.get("tags", {}).get("place") in rank
              and e.get("tags", {}).get("name")]
    if not places:
        return f"Area near {center[0]:.3f}, {center[1]:.3f}"
    near = min(places, key=lambda e: distance_m((e["lat"], e["lon"]), center))
    t = near["tags"]
    return t.get("name:en") or t["name"]


def hospitals_in(data: dict) -> list[tuple[str, LatLng]]:
    out = []
    for e in data["elements"]:
        t = e.get("tags", {})
        if t.get("amenity") != "hospital" or not t.get("name"):
            continue
        if e["type"] == "node":
            pos = (e["lat"], e["lon"])
        elif "center" in e:
            pos = (e["center"]["lat"], e["center"]["lon"])
        else:
            continue
        out.append((t.get("name:en") or t["name"], pos))
    return out


def build(data: dict, name: str) -> RoadNetwork:
    return build_from_osm(data, name=name, keep_largest=True)


def pack(obj) -> str:
    return base64.b64encode(zlib.compress(json.dumps(obj, separators=(",", ":")).encode(), 9)).decode()


def unpack(text: str):
    return json.loads(zlib.decompress(base64.b64decode(text)))


def slim(data: dict) -> dict:
    """Keep only what building the area needs, to store it small."""
    keep = []
    for e in data["elements"]:
        if e["type"] == "node":
            x = {"type": "node", "id": e["id"], "lat": round(e["lat"], 7), "lon": round(e["lon"], 7)}
            t = e.get("tags", {})
            small = {k: t[k] for k in ("place", "name", "name:en", "amenity") if k in t}
            if small:
                x["tags"] = small
            keep.append(x)
        elif e["type"] == "way" and "nodes" in e:
            t = e.get("tags", {})
            keep.append({"type": "way", "id": e["id"], "nodes": e["nodes"],
                         "tags": {k: t[k] for k in ("highway", "name", "ref", "oneway", "junction", "maxspeed") if k in t}})
        elif "center" in e:
            t = e.get("tags", {})
            keep.append({"type": e["type"], "id": e["id"], "center": e["center"],
                         "tags": {k: t[k] for k in ("amenity", "name", "name:en") if k in t}})
    return {"elements": keep}


def far_from(pos: LatLng, net: RoadNetwork) -> float:
    if not net.junctions:
        return float("inf")
    return distance_m(net.junctions[net.nearest_junction(pos)].pos, pos)
