"""City set-up: the road map plus where hospitals, ambulances, police posts and demo patients are.

A city file is JSON (see data/hyderabad_pilot.json). Places are given as lat/lng and snapped
to the nearest junction of the road map, so the same file works when the map is refreshed.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .geo import LatLng, distance_m
from .network import RoadNetwork, build_pilot_network
from .osm import build_from_osm


@dataclass
class CityLayout:
    hospitals: list[dict] = field(default_factory=list)
    ambulances: list[dict] = field(default_factory=list)
    profiles: list[dict] = field(default_factory=list)
    police_posts: list[LatLng] = field(default_factory=list)
    auto_police_posts: int = 0
    sim_cars: int = 60
    # Hospitals and ambulance bases join the nearest main road within this many metres (0: off),
    # so trips do not start or end down a side lane.
    main_road_within_m: float = 0.0


def grid_city() -> tuple[RoadNetwork, CityLayout]:
    net = build_pilot_network()
    j = {k: list(v.pos) for k, v in net.junctions.items()}
    layout = CityLayout(
        hospitals=[
            {"id": "H1", "name": "City General Hospital", "at": j["J1_4"], "specialties": ["general", "emergency", "trauma"], "free_beds": 4, "waiting_min": 10},
            {"id": "H2", "name": "Heart & Care Institute", "at": j["J4_1"], "specialties": ["general", "cardiology", "emergency"], "free_beds": 2, "waiting_min": 5},
            {"id": "H3", "name": "Lakeview Trauma Centre", "at": j["J5_5"], "specialties": ["general", "trauma", "emergency"], "free_beds": 0, "waiting_min": 4},
        ],
        ambulances=[
            {"id": "A1", "vehicle_no": "TS09 EM 1081", "type": "ALS", "at": j["J0_0"]},
            {"id": "A2", "vehicle_no": "TS09 EM 1082", "type": "BLS", "at": j["J3_3"]},
            {"id": "A3", "vehicle_no": "TS09 EM 1083", "type": "ALS", "at": j["J5_2"]},
            {"id": "A4", "vehicle_no": "TS09 EM 1084", "type": "BLS", "at": j["J1_1"]},
        ],
        profiles=DEMO_PROFILES([j["J2_1"], j["J4_4"]]),
    )
    return net, layout


def DEMO_PROFILES(homes: list) -> list[dict]:
    return [
        {"id": "P1", "name": "Ravi Kumar", "phone": "+91-98480-00001", "blood_group": "B+", "allergies": "Penicillin",
         "conditions": "Diabetes, hypertension", "medicines": "Metformin, Amlodipine", "contact_name": "Lakshmi (wife)",
         "contact_phone": "+91-98480-00002", "address": "Flat 3B, Sai Residency", "home": homes[0],
         "landmark": "Opposite the blue water tank", "language": "te"},
        {"id": "P2", "name": "Fatima Begum", "phone": "+91-98480-00011", "blood_group": "O+", "allergies": "",
         "conditions": "Asthma", "medicines": "Salbutamol inhaler", "contact_name": "Imran (son)",
         "contact_phone": "+91-98480-00012", "address": "House 12, Street 4", "home": homes[1 % len(homes)],
         "landmark": "Green gate next to the mosque", "language": "hi"},
    ]


def load_city(path: str | Path) -> tuple[RoadNetwork, CityLayout]:
    path = Path(path)
    cfg = json.loads(path.read_text())
    osm_file = path.parent / cfg["osm_file"]
    if not osm_file.exists():
        b = cfg.get("bbox", [])
        raise FileNotFoundError(
            f"{osm_file} not found. Download it with:\n  python -m app.osm fetch {' '.join(map(str, b))} -o {osm_file}")
    net = build_from_osm(json.loads(osm_file.read_text()), name=cfg.get("name", path.stem))
    layout = CityLayout(
        hospitals=cfg.get("hospitals", []),
        ambulances=cfg.get("ambulances", []),
        profiles=cfg.get("profiles") or DEMO_PROFILES([p["at"] for p in cfg.get("demo_homes", [])] or
                                                      [h["at"] for h in cfg.get("hospitals", [])]),
        police_posts=[tuple(p) for p in cfg.get("police_posts", [])],
        auto_police_posts=cfg.get("auto_police_posts", 0),
        sim_cars=cfg.get("sim_cars", 60),
        main_road_within_m=float(cfg.get("main_road_within_m", 0)),
    )
    mark_police_posts(net, layout)
    return net, layout


def mark_police_posts(net: RoadNetwork, layout: CityLayout) -> None:
    for p in layout.police_posts:
        net.junctions[net.nearest_junction(p)].police_post = True
    if layout.auto_police_posts:
        # Busiest main-road junctions, kept at least 400 m apart.
        def score(jid: str) -> int:
            return sum(2 if net.segments[s].main else 1 for s in net.out[jid])
        chosen: list[str] = [j for j, x in net.junctions.items() if x.police_post]
        for jid in sorted(net.junctions, key=score, reverse=True):
            if len(chosen) >= layout.auto_police_posts:
                break
            pos = net.junctions[jid].pos
            if all(distance_m(pos, net.junctions[c].pos) >= 400 for c in chosen):
                net.junctions[jid].police_post = True
                chosen.append(jid)
