"""Build the road network from OpenStreetMap data.

Download an area (south, west, north, east):
    python -m app.osm fetch 17.415 78.435 17.440 78.460 -o data/hyderabad_pilot.osm.json
Check a downloaded file:
    python -m app.osm info data/hyderabad_pilot.osm.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request

from .geo import LatLng, distance_m, interpolate
from .network import Junction, RoadNetwork

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
MAX_SEGMENT_M = 500.0
MIN_SPLIT_M = 100.0

# Typical free-flow speeds on Indian city roads when OSM has no maxspeed tag (km/h).
DEFAULT_KMPH = {
    "motorway": 80, "trunk": 60, "primary": 50, "secondary": 40, "tertiary": 35,
    "unclassified": 25, "residential": 20, "living_street": 15,
}
MAIN_CLASSES = {"motorway", "trunk", "primary", "secondary"}
DRIVABLE = set(DEFAULT_KMPH) | {f"{k}_link" for k in ("motorway", "trunk", "primary", "secondary", "tertiary")}


def overpass_query(south: float, west: float, north: float, east: float) -> str:
    classes = "|".join(sorted(DRIVABLE))
    return (f'[out:json][timeout:90];(way["highway"~"^({classes})$"]'
            f'["access"!~"^(no|private)$"]["area"!="yes"]({south},{west},{north},{east}););(._;>;);out body;')


def fetch(south: float, west: float, north: float, east: float, timeout: float = 120) -> dict:
    body = urllib.parse.urlencode({"data": overpass_query(south, west, north, east)}).encode()
    req = urllib.request.Request(OVERPASS_URL, data=body, headers={"User-Agent": "smart-ambulance-pilot/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def parse_maxspeed(v: str | None) -> float | None:
    if not v:
        return None
    m = re.match(r"\s*(\d+(?:\.\d+)?)\s*(mph)?", v)
    if not m:
        return None
    kmph = float(m.group(1)) * (1.609 if m.group(2) else 1.0)
    return kmph if 5 <= kmph <= 130 else None


def free_flow(tags: dict) -> float:
    hw = tags.get("highway", "")
    base = hw.removesuffix("_link")
    v = parse_maxspeed(tags.get("maxspeed")) or DEFAULT_KMPH.get(base, 25)
    return v * (0.8 if hw.endswith("_link") else 1.0)


def direction(tags: dict) -> int:
    """1 forward only, -1 backward only, 0 both ways."""
    ow = tags.get("oneway", "").lower()
    if ow in ("yes", "true", "1"):
        return 1
    if ow == "-1" or ow == "reverse":
        return -1
    if ow == "no":
        return 0
    if tags.get("junction") in ("roundabout", "circular") or tags.get("highway") in ("motorway", "motorway_link"):
        return 1
    return 0


def _split(points: list[tuple[str, LatLng]], prefix: str) -> list[list[tuple[str, LatLng]]]:
    """Cut a piece of road into parts of at most MAX_SEGMENT_M, adding points where needed."""
    # First make sure no single edge is longer than the limit.
    dense: list[tuple[str, LatLng]] = [points[0]]
    k = 0
    for (aid, a), (bid, b) in zip(points, points[1:]):
        d = distance_m(a, b)
        n = int(d // MAX_SEGMENT_M)
        for i in range(1, n + 1):
            f = i / (n + 1)
            k += 1
            dense.append((f"v{prefix}_{k}", interpolate(a, b, f)))
        dense.append((bid, b))
    parts, cur, run = [], [dense[0]], 0.0
    for prev, nxt in zip(dense, dense[1:]):
        d = distance_m(prev[1], nxt[1])
        if run + d > MAX_SEGMENT_M and run >= MIN_SPLIT_M:
            parts.append(cur)
            cur, run = [prev], 0.0
        cur.append(nxt)
        run += d
    parts.append(cur)
    return parts


def build_from_osm(data: dict, name: str = "", keep_largest: bool = True) -> RoadNetwork:
    nodes = {e["id"]: (e["lat"], e["lon"]) for e in data["elements"] if e["type"] == "node"}
    ways = [e for e in data["elements"] if e["type"] == "way"
            and e.get("tags", {}).get("highway") in DRIVABLE]
    use: dict[int, int] = {}
    for w in ways:
        ids = [n for n in w["nodes"] if n in nodes]
        w["_ids"] = ids
        for i, n in enumerate(ids):
            # Ends of a way count twice so they always become junctions.
            use[n] = use.get(n, 0) + (2 if i in (0, len(ids) - 1) else 1)
    net = RoadNetwork(name=name)

    def junction(jid: str, pos: LatLng) -> str:
        if jid not in net.junctions:
            net.add_junction(Junction(jid, pos, name=jid))
        return jid

    for w in ways:
        ids, tags = w["_ids"], w.get("tags", {})
        if len(ids) < 2:
            continue
        cuts = [i for i, n in enumerate(ids) if i == 0 or i == len(ids) - 1 or use[n] >= 2]
        ff, dirn = free_flow(tags), direction(tags)
        road = tags.get("name") or tags.get("ref") or tags.get("highway", "")
        main = tags.get("highway", "").removesuffix("_link") in MAIN_CLASSES
        for a, b in zip(cuts, cuts[1:]):
            piece = [(f"n{n}", nodes[n]) for n in ids[a:b + 1]]
            for part in _split(piece, f"{w['id']}_{a}"):
                if len(part) < 2 or part[0][0] == part[-1][0]:
                    continue
                s = junction(*part[0])
                e = junction(*part[-1])
                pts = [p for _, p in part]
                if dirn >= 0:
                    net.add_segment(s, e, pts, ff, road, main)
                if dirn <= 0:
                    net.add_segment(e, s, pts[::-1], ff, road, main)
    if keep_largest:
        keep_strongly_connected(net)
    for j in net.junctions.values():
        roads = sorted({net.segments[s].road for s in net.out[j.id] if net.segments[s].road})
        j.name = " / ".join(roads[:2]) or j.id
    return net


def keep_strongly_connected(net: RoadNetwork) -> None:
    """Keep only the largest part of the map where every junction can reach every other."""
    index, low, on, stack, comps, counter = {}, {}, set(), [], [], [0]
    for root in net.junctions:
        if root in index:
            continue
        work = [(root, iter(net.out[root]))]
        index[root] = low[root] = counter[0]
        counter[0] += 1
        stack.append(root)
        on.add(root)
        while work:
            v, it = work[-1]
            for sid in it:
                w = net.segments[sid].end
                if w not in index:
                    index[w] = low[w] = counter[0]
                    counter[0] += 1
                    stack.append(w)
                    on.add(w)
                    work.append((w, iter(net.out[w])))
                    break
                if w in on:
                    low[v] = min(low[v], index[w])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[v])
                if low[v] == index[v]:
                    comp = set()
                    while True:
                        x = stack.pop()
                        on.discard(x)
                        comp.add(x)
                        if x == v:
                            break
                    comps.append(comp)
    if not comps:
        return
    keep = max(comps, key=len)
    for sid in [s for s, seg in net.segments.items() if seg.start not in keep or seg.end not in keep]:
        del net.segments[sid]
        net._polys.pop(sid, None)
    for jid in [j for j in net.junctions if j not in keep]:
        del net.junctions[jid]
        del net.out[jid]
    for jid in net.out:
        net.out[jid] = [s for s in net.out[jid] if s in net.segments]
    net._grid = None


def summary(net: RoadNetwork) -> dict:
    lengths = sorted(s.length_m for s in net.segments.values())
    return {
        "junctions": len(net.junctions), "segments": len(net.segments),
        "main_segments": sum(1 for s in net.segments.values() if s.main),
        "km_of_road": round(sum(lengths) / 1000, 1),
        "segment_m_median": round(lengths[len(lengths) // 2]) if lengths else 0,
        "segment_m_max": round(lengths[-1]) if lengths else 0,
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="download roads from OpenStreetMap (Overpass API)")
    f.add_argument("south", type=float)
    f.add_argument("west", type=float)
    f.add_argument("north", type=float)
    f.add_argument("east", type=float)
    f.add_argument("-o", "--out", required=True)
    i = sub.add_parser("info", help="summarise a downloaded file")
    i.add_argument("file")
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        data = fetch(a.south, a.west, a.north, a.east)
        with open(a.out, "w") as fh:
            json.dump(data, fh)
        print(f"saved {len(data['elements'])} elements to {a.out}")
        print(json.dumps(summary(build_from_osm(data)), indent=1))
    else:
        with open(a.file) as fh:
            print(json.dumps(summary(build_from_osm(json.load(fh))), indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
