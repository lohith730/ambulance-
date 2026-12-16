import pytest
import math

from app import alerts
from app.dispatch import Hospital, Triage, assess, rank_hospitals
from app.geo import Polyline, offset
from app.network import ORIGIN, build_pilot_network
from app.routing import Router, divergence_distance_m, should_reroute
from app.system import ManualClock, System
from app.traffic import TrafficModel, predict_speed, travel_time_s
from tests.helpers import staff

T0 = 1_765_000_000.0  # fixed start time for repeatable tests


# --------------------------------------------------------------- prediction
def test_document_example():
    # 600 m, 12 km/h now, 24 km/h usual, 10 minutes ahead -> w ~0.51, ~18 km/h, ~2 min
    w = math.exp(-10 / 15)
    assert round(w, 2) == 0.51
    v = predict_speed(12, 24, 10)
    assert round(v) == 18
    assert 110 < travel_time_s(600, v) < 130


def test_minimum_speed_floor():
    assert travel_time_s(300, 0) == 300 / (3 / 3.6)


# --------------------------------------------------------------- estimation
def make_traffic():
    net = build_pilot_network()
    return net, TrafficModel(net)


def test_median_of_moving_vehicles_and_parked_phones_ignored():
    net, tm = make_traffic()
    sid = "J0_0>J0_1"
    for i, v in enumerate([20, 22, 24]):
        tm.add_probe(sid, f"car{i}", v, T0)
    tm.add_probe(sid, "parked", 0.5, T0)
    tm.add_probe(sid, "walker", 5, T0)
    v, src, n = tm.current_speed(sid, T0 + 10)
    assert (v, src, n) == (22, "probes", 3)


def test_falls_back_with_fewer_than_three_vehicles():
    net, tm = make_traffic()
    sid = "J0_0>J0_1"
    tm.add_probe(sid, "a", 10, T0)
    tm.add_probe(sid, "b", 10, T0)
    assert tm.current_speed(sid, T0)[1] == "history"
    tm.set_map_speed(sid, 33, T0)
    assert tm.current_speed(sid, T0)[:2] == (33, "map")


def test_old_probes_expire_after_three_minutes():
    net, tm = make_traffic()
    sid = "J0_0>J0_1"
    for i in range(3):
        tm.add_probe(sid, f"c{i}", 30, T0)
    assert tm.current_speed(sid, T0 + 170)[1] == "probes"
    assert tm.current_speed(sid, T0 + 200)[1] == "history"


def test_car_stuck_in_jam_still_counts():
    net, tm = make_traffic()
    sid = "J0_0>J0_1"
    for i in range(3):
        tm.add_probe("J1_0>J1_1", f"c{i}", 35, T0 - 120)   # driving a minute ago
        tm.add_probe(sid, f"c{i}", 4, T0)                  # now crawling
    assert tm.current_speed(sid, T0)[:2] == (4, "probes")


def test_jam_only_after_two_minutes_under_40_percent():
    net, tm = make_traffic()
    sid = "J0_0>J0_1"  # free flow 50
    def feed(t, v):
        for i in range(3):
            tm.add_probe(sid, f"c{i}{t}", v, t)
    feed(T0, 10)
    assert tm.estimate(sid, T0).status == "slow"      # short signal stop is not a jam
    feed(T0 + 60, 10)
    assert tm.estimate(sid, T0 + 60).status == "slow"
    feed(T0 + 125, 10)
    assert tm.estimate(sid, T0 + 125).status == "jammed"
    for t in (T0 + 130, T0 + 135):
        for i in range(3):
            tm.add_probe(sid, f"f{i}{t}", 45, t)
    # median now high enough again
    tm.probes[sid] = [p for p in tm.probes[sid] if p.speed_kmph > 40]
    assert tm.estimate(sid, T0 + 140).status == "clear"


def test_status_bands():
    net, tm = make_traffic()
    sid = "J0_0>J0_1"
    for v, want in ((40, "clear"), (25, "slow")):
        tm.probes.clear()
        for i in range(3):
            tm.add_probe(sid, f"x{i}", v, T0)
        assert tm.estimate(sid, T0).status == want


# ------------------------------------------------------------------ routing
def test_blocked_road_is_avoided_and_jams_change_route():
    net, tm = make_traffic()
    r = Router(net, tm)
    base = r.fastest("J0_0", "J0_3", T0)
    assert base.segments == ["J0_0>J0_1", "J0_1>J0_2", "J0_2>J0_3"]
    tm.block("J0_1>J0_2")
    detour = r.fastest("J0_0", "J0_3", T0)
    assert "J0_1>J0_2" not in detour.segments
    assert detour.total_s > base.total_s


def test_alternatives_are_distinct():
    net, tm = make_traffic()
    routes = Router(net, tm).alternatives("J0_0", "J3_3", T0, k=4)
    assert 2 <= len(routes) <= 4
    assert len({tuple(x.segments) for x in routes}) == len(routes)
    assert routes == sorted(routes, key=lambda x: x.total_s)


def test_should_reroute_rules():
    assert should_reroute(600, 590, True, 0)          # blocked: switch at once
    assert not should_reroute(600, 400, False, 60)    # wait 2 minutes between changes
    assert should_reroute(600, 530, False, 200)       # saves 70 s and 11.7 %
    assert not should_reroute(600, 545, False, 200)   # saves 55 s
    assert not should_reroute(1000, 920, False, 200)  # 80 s but only 8 %


def test_divergence_distance():
    net = build_pilot_network()
    cur = ["J0_1>J0_2", "J0_2>J0_3"]
    assert divergence_distance_m(net, cur, ["J0_1>J1_1"], 150) == 150
    d = divergence_distance_m(net, cur, ["J0_1>J0_2", "J0_2>J1_2"], 150)
    assert 540 < d < 560


# ------------------------------------------------------------------- alerts
def test_driver_alert_only_for_car_ahead_same_direction():
    # Ambulance driving east along a straight road.
    a = ORIGIN
    line = Polyline([a, offset(a, 1200, 0)])
    amb_along = 100
    ahead = offset(a, 400, 5)      # 300 m ahead, 5 m off the line
    behind = offset(a, 50, 0)
    far = offset(a, 700, 0)        # 600 m ahead
    off_road = offset(a, 400, 40)
    assert alerts.driver_should_alert(line, amb_along, ahead, 90, False)
    assert not alerts.driver_should_alert(line, amb_along, ahead, 270, False)   # oncoming
    assert not alerts.driver_should_alert(line, amb_along, ahead, 90, True)     # already alerted
    assert not alerts.driver_should_alert(line, amb_along, behind, 90, False)
    assert not alerts.driver_should_alert(line, amb_along, far, 90, False)
    assert not alerts.driver_should_alert(line, amb_along, off_road, 90, False)
    assert alerts.driver_should_alert(line, amb_along, ahead, 130, False)       # 40 deg off
    assert not alerts.driver_should_alert(line, amb_along, ahead, 140, False)   # 50 deg off


def test_police_notified_about_90_seconds_ahead():
    etas = alerts.junction_etas(["J1", "J2", "J3"], [50, 60], 20)
    assert etas == {"J1": 20, "J2": 70, "J3": 130}
    assert alerts.police_to_notify(etas, {"J2", "J3"}, set()) == ["J2"]
    assert alerts.police_to_notify(etas, {"J2", "J3"}, {"J2"}) == []


# ------------------------------------------------------------- dispatching
def test_triage():
    assert assess(Triage(answered=False))["priority"] == "critical"
    assert assess(Triage(conscious=True, breathing=True, chest_pain=True))["specialty"] == "cardiology"
    a = assess(Triage(conscious=True, breathing=True, bleeding=True))
    assert (a["priority"], a["needs"], a["specialty"]) == ("urgent", "BLS", "trauma")


def test_hospital_ranking_prefers_specialty_and_free_bed():
    hs = [
        Hospital("near_no_bed", "A", "J0_0", {"cardiology"}, 0, 60, T0),
        Hospital("near_no_spec", "B", "J0_0", {"general"}, 5, 60, T0),
        Hospital("far_ok", "C", "J0_0", {"cardiology"}, 2, 300, T0),
    ]
    r = rank_hospitals(hs, "cardiology", {"near_no_bed": 100, "near_no_spec": 100, "far_ok": 900}, T0)
    assert [x["hospital"] for x in r] == ["far_ok", "near_no_bed", "near_no_spec"]


# --------------------------------------------------------- whole trip (sim)
def test_full_trip_end_to_end():
    clock = ManualClock(T0)
    s = System(clock=clock, seed=1)
    e = s.sos(s.net.junctions["J2_1"].pos, "P1")
    assert e.status == "requested"
    s.triage_and_dispatch(e.id, Triage(conscious=True, breathing=True, chest_pain=True))
    assert e.status == "assigned" and e.needs == "ALS"
    assert s.ambulances[e.ambulance].type == "ALS"
    assert e.hospital == "H2"  # the cardiology hospital
    seen = set()
    for _ in range(4000):
        clock.advance(1)
        s.tick(1)
        seen.add(e.status)
        if e.status == "reached":
            break
    assert {"on_the_way", "arrived", "to_hospital", "reached"} <= seen
    assert e.hospital_status == "accepted"
    assert e.vitals, "vitals sent to hospital during the trip"
    assert s.ambulances[e.ambulance].status == "available"
    m = s.metrics_json()
    assert m["segments_measured"] > 0


def test_block_on_route_triggers_reroute():
    clock = ManualClock(T0)
    s = System(clock=clock, seed=2, simulate=False)
    e = s.sos(s.net.junctions["J5_5"].pos)
    s.triage_and_dispatch(e.id, Triage(answered=False))
    ahead = e.route.segments[1]
    s.report(ahead, "block")
    assert ahead not in e.route.segments[1:]
    assert any("blocked" in ev["text"] for ev in e.events)


def test_unanswered_call_is_dispatched_automatically():
    clock = ManualClock(T0)
    s = System(clock=clock, simulate=False)
    e = s.sos(s.net.junctions["J3_0"].pos)
    clock.advance(100)
    s.tick(100)
    assert e.status == "assigned" and e.priority == "critical"


def test_sms_fallback_parsing():
    s = System(clock=ManualClock(T0), simulate=False)
    text = s.sms_text("P2", (17.42, 78.45))
    e = s.sos_from_sms("+91-1", text)
    assert e.source == "sms" and e.profile.id == "P2" and e.pos == (17.42, 78.45)
    e2 = s.sos_from_sms("+91-1", "sos P2")  # no location: use saved address
    assert e2.pos == s.profiles["P2"].home


def test_tracking_link_stops_after_trip():
    from fastapi.testclient import TestClient
    from app import main
    with TestClient(main.app) as c:
        d = staff(c, "dispatcher")
        r = c.post("/api/sos", json={"lat": 17.425, "lng": 78.445, "profile_id": "P1"}, headers=d).json()
        assert c.get(f"/api/track/{r['code']}").status_code == 200  # the code is the key: no sign-in
        c.post(f"/api/emergencies/{r['id']}/triage", json={"answered": False}, headers=d)
        c.post(f"/api/emergencies/{r['id']}/status/closed", headers=d)
        assert c.get(f"/api/track/{r['code']}").status_code == 404


def test_jam_seen_by_probes_triggers_reroute_with_saving():
    clock = ManualClock(T0)
    s = System(clock=clock, seed=3, simulate=False)
    e = s.sos(s.net.junctions["J5_5"].pos)
    s.triage_and_dispatch(e.id, Triage(answered=False))
    ahead = e.route.segments[1:]
    assert len(ahead) >= 2
    clock.advance(130)  # past the 2-minute hold since the route was chosen
    for sid in ahead:  # app users crawl along every road ahead at 4 km/h
        for i in range(4):
            s.traffic.add_probe("J0_0>J0_1", f"slow{i}", 30, clock.now() - 300)  # was driving earlier
            s.traffic.add_probe(sid, f"slow{i}", 4, clock.now())
    before = list(e.route.segments)
    assert s.check_reroute(e)
    assert e.route.segments != before
    assert "saves" in e.events[-1]["text"]


def test_real_crew_gps_drives_the_trip():
    clock = ManualClock(T0)
    s = System(clock=clock, seed=5)
    e = s.sos(s.net.junctions["J2_3"].pos)
    s.triage_and_dispatch(e.id, Triage(answered=False))
    amb = s.ambulances[e.ambulance]
    start = amb.pos
    clock.advance(5)
    s.tick(5)
    assert amb.pos != start  # simulated until the phone reports
    poly = e.route.polyline(s.net)
    for along in range(0, int(poly.length) + 20, 40):
        s.ambulance_location(amb.id, poly.point_at(along), 0)
        clock.advance(4)
        s.tick(4)  # the simulation must not move a phone-tracked ambulance
        if e.status == "arrived":
            break
        assert amb.pos == poly.point_at(along)
    assert amb.live_gps and e.status == "arrived"


def test_crew_trip_endpoint_and_cors():
    from fastapi.testclient import TestClient
    from app import main
    with TestClient(main.app) as c:
        d = staff(c, "dispatcher")
        aid = c.get("/api/ambulances", headers=d).json()[0]["id"]
        r = c.options(f"/api/ambulances/{aid}/trip", headers={"Origin": "http://localhost:5000", "Access-Control-Request-Method": "GET"})
        assert r.headers.get("access-control-allow-origin") in ("*", "http://localhost:5000")
        assert [p["id"] for p in c.get("/api/profiles", headers=d).json()][:2] == ["P1", "P2"]


def test_sos_outside_the_test_area_is_refused():
    """The map covers all of India, but only the area with road data can be routed."""
    s = System(clock=ManualClock(1_765_000_000.0), seed=1, simulate=False)
    with pytest.raises(ValueError, match="outside the test area"):
        s.sos((28.6139, 77.2090))  # New Delhi
    j = next(iter(s.net.junctions.values()))
    assert s.sos(j.pos).id
