"""Areas anywhere in India: roads downloaded when an SOS comes from a new place.

The map service is faked with the pilot area's real roads moved to Delhi (new ids), so the
tests need no network.
"""
import copy
import json
from pathlib import Path

import pytest

from app import areas as areamod
from app.store import Store
from app.system import ManualClock, OutsideArea, System

DATA = Path(__file__).resolve().parents[1] / "data"
HYD = (17.428, 78.448)
DELHI = (28.6315, 77.2167)      # Connaught Place
MUMBAI = (19.0760, 72.8777)
_raw = None


def osm_at(center, id_shift: int) -> dict:
    """The pilot area's roads moved to center, plus one hospital and one place name."""
    global _raw
    if _raw is None:
        _raw = json.loads((DATA / "hyderabad_pilot.osm.json").read_text())
    d = copy.deepcopy(_raw)
    dlat, dlng = center[0] - HYD[0], center[1] - HYD[1]
    for e in d["elements"]:
        e["id"] += id_shift
        if e["type"] == "node":
            e["lat"] += dlat
            e["lon"] += dlng
        elif e["type"] == "way":
            e["nodes"] = [n + id_shift for n in e["nodes"]]
    d["elements"].append({"type": "node", "id": id_shift + 1, "lat": center[0] + 0.004, "lon": center[1] + 0.003,
                          "tags": {"amenity": "hospital", "name": "Test Hospital"}})
    d["elements"].append({"type": "way", "id": id_shift + 2, "center": {"lat": center[0] - 0.006, "lon": center[1] - 0.004},
                          "tags": {"amenity": "hospital", "name": "Second Test Hospital"}})
    d["elements"].append({"type": "node", "id": id_shift + 3, "lat": center[0] + 0.001, "lon": center[1],
                          "tags": {"place": "suburb", "name": "Testpur"}})
    return d


class FakeMaps:
    def __init__(self):
        self.calls = []

    def __call__(self, bbox):
        self.calls.append(bbox)
        c = ((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)
        return osm_at(c, 10_000_000_000 * len(self.calls))


def make(store=None, seed=1):
    s = System(clock=ManualClock(1_765_000_000.0), seed=seed, simulate=True,
               city=str(DATA / "hyderabad_pilot.json"), store=store)
    s.auto_areas = True
    s.fetch_area = FakeMaps()
    return s


def run(s, seconds, dt=1.0):
    for _ in range(int(seconds / dt)):
        s.clock.advance(dt)
        s.tick(dt)


def test_sos_from_a_new_place_loads_its_roads_and_sends_a_local_ambulance():
    s = make()
    base_junctions = len(s.net.junctions)
    e = s.sos(DELHI, phone="+91-90000-00001")
    assert len(s.fetch_area.calls) == 1
    (a,) = s.areas.values()
    assert a.name == "Testpur" and len(s.net.junctions) > base_junctions
    assert {h.name for h in s.hospitals.values() if h.id.startswith(a.id)} >= {"Test Hospital (demo beds)"}
    assert all(s.ambulances[x].vehicle_no.startswith("DEMO") for x in a.ambulances)
    assert s.area_at(DELHI) == a.id
    s.triage_and_dispatch(e.id, __import__("app.dispatch", fromlist=["Triage"]).Triage(answered=False))
    assert e.ambulance in a.ambulances           # never a Hyderabad ambulance for Delhi
    assert e.hospital and e.hospital.startswith(a.id)
    assert all(sid.startswith(a.id + ".") for sid in e.route.segments)
    # A second SOS nearby uses the same roads: no new download.
    s.sos((DELHI[0] + 0.003, DELHI[1] + 0.002))
    assert len(s.fetch_area.calls) == 1
    run(s, 600)
    assert e.status in ("arrived", "to_hospital", "reached", "closed")


def test_no_route_between_areas_and_cars_stay_in_their_area():
    s = make()
    s.ensure_area(DELHI)
    hyd_j = next(j for j in s.net.junctions if not s.net.area(j))
    delhi_j = next(j for j in s.net.junctions if s.net.area(j))
    assert s.router.fastest(hyd_j, delhi_j, s.now()) is None
    run(s, 30)
    for cid in s.areas["R1"].cars:
        assert all(sid.startswith("R1.") for sid in s.cars[cid].route)
    # Each area's roads come separately, and traffic can be asked for per area.
    assert all(sg["id"].startswith("R1.") for sg in s.network_json("R1")["segments"])
    assert not any(sg["id"].startswith("R1.") for sg in s.network_json()["segments"])
    t = s.traffic_json({"R1"})
    assert t and all(k.startswith("R1.") for k in t)


def test_outside_india_and_unmapped_places_are_refused():
    s = make()
    with pytest.raises(OutsideArea, match="outside India"):
        s.sos((51.5, -0.12))                      # London
    s.fetch_area = lambda bbox: {"elements": []}  # sea, desert: no roads in the map data
    with pytest.raises(OutsideArea, match="no roads"):
        s.sos((22.0, 88.9))
    s.auto_areas = False
    with pytest.raises(OutsideArea, match="outside the test area"):
        s.sos(DELHI)


def test_map_service_down_says_busy(monkeypatch):
    s = make()

    def down(bbox):
        raise areamod.MapBusy("all map servers are busy")
    s.fetch_area = down
    with pytest.raises(areamod.MapBusy):
        s.sos(DELHI)
    assert not s.areas


def test_old_idle_areas_make_room(monkeypatch):
    monkeypatch.setattr(areamod, "MAX_AREAS", 2)
    s = make()
    from app.dispatch import Triage
    e = s.sos(DELHI)
    s.triage_and_dispatch(e.id, Triage(answered=False))
    s.clock.advance(10)
    s.ensure_area(MUMBAI)
    s.clock.advance(10)
    s.ensure_area((12.9716, 77.5946))             # Bengaluru: one area must go, but not Delhi (trip under way)
    assert set(s.areas) == {"R1", "R3"}
    assert not any(j.startswith("R2.") for j in s.net.junctions)
    assert not any(a.startswith("R2") for a in s.ambulances)


@pytest.fixture
def db(tmp_path):
    st = Store(f"sqlite:///{tmp_path / 'amb.db'}")
    yield st
    st.close()


def test_areas_come_back_after_a_restart(db):
    from app.dispatch import Triage
    a = make(store=db)
    e = a.sos(DELHI)
    a.triage_and_dispatch(e.id, Triage(answered=False))
    amb, n = e.ambulance, len(a.net.segments)
    a.save_fleet()
    b = make(store=db)
    assert set(b.areas) == {"R1"} and len(b.net.segments) == n
    assert b.emergencies[e.id].ambulance == amb and b.ambulances[amb].status == "busy"
    assert not b.fetch_area.calls                 # from the store, not downloaded again
    b.ensure_area(MUMBAI)
    assert "R2" in b.areas                        # ids are never reused


def test_area_endpoints(monkeypatch):
    from fastapi.testclient import TestClient

    from app import main
    from tests.helpers import patient, staff
    s = make()
    monkeypatch.setattr(main, "system", s)
    made = []
    s.on_new_places = lambda hs, ams, pol: made.extend([*hs, *ams, *pol])
    c = TestClient(main.app)
    me = patient(c, "+91-98480-00041")
    assert c.post("/api/areas/prepare", json={"lat": DELHI[0], "lng": DELHI[1]}).status_code == 401
    r = c.post("/api/areas/prepare", json={"lat": DELHI[0], "lng": DELHI[1]}, headers=me)
    assert r.status_code == 200 and r.json()["area"]["id"] == "R1" and made
    assert c.get("/api/areas").json()["areas"][0]["name"] == "Testpur"
    net = c.get("/api/network?area=R1").json()
    assert net["area"] == "R1" and net["segments"]
    assert c.get("/api/network?area=R9").status_code == 404
    # Inside the pilot area nothing is loaded.
    r = c.post("/api/areas/prepare", json={"lat": HYD[0], "lng": HYD[1]}, headers=me)
    assert r.json()["area"] is None
    r = c.post("/api/sos", json={"lat": DELHI[0] + 0.002, "lng": DELHI[1]}, headers=me)
    assert r.status_code == 200
    d = staff(c, "dispatcher")
    st = c.get("/api/state?areas=R1", headers=d).json()
    assert st["traffic"] and all(k.startswith("R1.") for k in st["traffic"]) and st["areas"]

    def down(bbox):
        raise areamod.MapBusy("x")
    s.fetch_area = down
    r = c.post("/api/sos", json={"lat": MUMBAI[0], "lng": MUMBAI[1]}, headers=me)
    assert r.status_code == 503 and "108" in r.json()["detail"]
