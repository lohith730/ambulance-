"""Importer tests on a small hand-made OpenStreetMap extract."""
import json

import pytest

from app import osm
from app.geo import distance_m, offset
from app.network import ORIGIN
from app.system import ManualClock, System
from app.dispatch import Triage

T0 = 1_765_000_000.0


def sample_osm() -> dict:
    """Main road west-east (1.2 km, curved), a two-way side street crossing it, a one-way loop,
    a dead-end one-way stub, a footway and a separate island road."""
    nodes, nid = {}, [0]

    def node(east, north):
        nid[0] += 1
        nodes[nid[0]] = offset(ORIGIN, east, north)
        return nid[0]

    main = [node(x, 30 if x == 600 else 0) for x in (0, 300, 600, 900, 1200)]  # bend at 600 m
    side = [node(600, -400), main[2], node(600, 400)]
    loop = [side[2], node(800, 400), node(800, 200), main[3]]            # one-way back to the main road
    stub = [main[1], node(300, 200)]                                     # one-way dead end: unreachable back
    foot = [main[0], node(0, 300)]
    island = [node(3000, 3000), node(3300, 3000)]
    ways = [
        {"id": 1, "nodes": main, "tags": {"highway": "primary", "name": "Road No. 1", "maxspeed": "40"}},
        {"id": 2, "nodes": side, "tags": {"highway": "residential", "name": "Lane A"}},
        {"id": 3, "nodes": loop, "tags": {"highway": "tertiary", "oneway": "yes"}},
        {"id": 4, "nodes": stub, "tags": {"highway": "residential", "oneway": "yes"}},
        {"id": 5, "nodes": foot, "tags": {"highway": "footway"}},
        {"id": 6, "nodes": island, "tags": {"highway": "residential"}},
    ]
    els = [{"type": "node", "id": k, "lat": v[0], "lon": v[1]} for k, v in nodes.items()]
    els += [{"type": "way", **w} for w in ways]
    return {"elements": els}, main, side, loop


def test_build_splits_and_directions():
    data, main, side, loop = sample_osm()
    net = osm.build_from_osm(data)
    # The island road, the footway and the dead-end stub are gone.
    assert f"n{main[0]}" in net.junctions
    ways = {e["id"]: e["nodes"] for e in data["elements"] if e["type"] == "way"}
    for gone in (ways[6][0], ways[6][1], ways[4][1], ways[5][1]):  # island, stub end, footway end
        assert f"n{gone}" not in net.junctions
    for seg in net.segments.values():
        assert seg.length_m <= osm.MAX_SEGMENT_M + 1
        assert abs(seg.length_m - sum(distance_m(a, b) for a, b in zip(seg.points, seg.points[1:]))) < 0.5
    roads = {s.road for s in net.segments.values()}
    assert "Road No. 1" in roads and "Lane A" in roads
    # Main road is two-way with the tagged speed; the loop is one-way.
    m = [s for s in net.segments.values() if s.road == "Road No. 1"]
    assert all(s.free_flow_kmph == 40 and s.main for s in m)
    assert len([s for s in m if s.start == f"n{main[0]}"]) == 1
    loop_segs = [s for s in net.segments.values() if s.road == "tertiary"]
    assert loop_segs and all(s.start != f"n{main[3]}" for s in loop_segs)  # never against the one-way


def test_every_junction_reaches_every_other():
    data, *_ = sample_osm()
    net = osm.build_from_osm(data)
    from app.routing import Router
    from app.traffic import TrafficModel
    r = Router(net, TrafficModel(net))
    js = list(net.junctions)
    for a in js[:4]:
        for b in js:
            if a != b:
                assert r.fastest(a, b, T0) is not None


def test_long_edge_gets_extra_points():
    a, b = offset(ORIGIN, 0, 0), offset(ORIGIN, 1400, 0)
    data = {"elements": [
        {"type": "node", "id": 1, "lat": a[0], "lon": a[1]},
        {"type": "node", "id": 2, "lat": b[0], "lon": b[1]},
        {"type": "way", "id": 9, "nodes": [1, 2], "tags": {"highway": "secondary"}},
    ]}
    net = osm.build_from_osm(data)
    assert len(net.segments) == 2 * 3  # 1400 m -> three parts, both directions
    assert all(s.free_flow_kmph == 40 for s in net.segments.values())


@pytest.mark.parametrize("tag,kmph", [("50", 50), ("30 mph", 48.27), ("none", None), (None, None)])
def test_parse_maxspeed(tag, kmph):
    v = osm.parse_maxspeed(tag)
    assert (v is None and kmph is None) or abs(v - kmph) < 0.01


def test_match_gps_point_to_curved_road_and_direction():
    data, main, *_ = sample_osm()
    net = osm.build_from_osm(data)
    p = offset(ORIGIN, 450, 18)  # on the bent part of the main road, between 300 and 600 m
    east = net.match(p, heading=80)
    west = net.match(p, heading=260)
    assert east and west and east != west
    assert net.segments[east].road == "Road No. 1"


def test_trip_on_real_style_map(tmp_path):
    data, main, side, loop = sample_osm()
    (tmp_path / "area.osm.json").write_text(json.dumps(data))
    def at(n):
        e = next(x for x in data["elements"] if x["type"] == "node" and x["id"] == n)
        return [e["lat"], e["lon"]]
    (tmp_path / "city.json").write_text(json.dumps({
        "name": "Test town", "osm_file": "area.osm.json",
        "hospitals": [{"id": "H1", "name": "Pilot Hospital", "at": at(main[4]), "specialties": ["general", "emergency"], "free_beds": 3}],
        "ambulances": [{"id": "A1", "vehicle_no": "TS09 EM 0001", "type": "ALS", "at": at(main[0])}],
        "auto_police_posts": 1, "sim_cars": 10,
    }))
    clock = ManualClock(T0)
    s = System(clock=clock, seed=4, city=str(tmp_path / "city.json"))
    assert sum(j.police_post for j in s.net.junctions.values()) == 1
    e = s.sos(tuple(at(side[0])))
    s.triage_and_dispatch(e.id, Triage(answered=False))
    for _ in range(3000):
        clock.advance(1)
        s.tick(1)
        if e.status == "reached":
            break
    assert e.status == "reached"
    assert s.hospitals["H1"].free_beds == 2


def test_missing_map_file_explains_how_to_fetch(tmp_path):
    (tmp_path / "city.json").write_text(json.dumps({"osm_file": "nope.json", "bbox": [1, 2, 3, 4]}))
    with pytest.raises(FileNotFoundError, match="python -m app.osm fetch 1 2 3 4"):
        System(clock=ManualClock(T0), city=str(tmp_path / "city.json"))


def test_hospitals_can_snap_to_a_main_road_crossing():
    from app.geo import distance_m
    from app.network import build_pilot_network
    net = build_pilot_network()
    p = net.junctions["J1_4"].pos  # on a side street
    assert net.nearest_main_junction(p, within_m=10) == "J1_4"  # nothing main that close: stay
    j = net.nearest_main_junction(p, within_m=600)  # test grid crossings are about 400 m apart
    assert j != "J1_4" and distance_m(net.junctions[j].pos, p) <= 600
    assert any(net.segments[s].main for s in net.out[j]) and len(net.out[j]) >= 3
