"""The central server: keeps every trip, decides who hears about it, and runs the pilot simulation.

State is in memory for the demo; db/schema.sql shows the PostgreSQL/PostGIS tables
for a real deployment.
"""
from __future__ import annotations

import asyncio
import os
import random
import re
import secrets
import threading
import time
from dataclasses import dataclass, field

from . import alerts, areas as areamod, live_traffic
from .areas import Area, MapBusy
from .dispatch import Ambulance, Hospital, Triage, assess, rank_hospitals, suitable
from .geo import LatLng, distance_m, offset
from .city import CityLayout, grid_city, load_city, mark_police_posts
from .network import RoadNetwork
from .routing import (MIN_TURN_NOTICE_M, Route, Router, divergence_distance_m, should_reroute)
from .traffic import TrafficModel, rush_factor, slot_key, travel_time_s

REROUTE_EVERY_S = 60
ON_SCENE_S = 90
AUTO_DISPATCH_S = 90       # no call-back answer in time -> treat as emergency
ARRIVE_WITHIN_M = 30       # real GPS this close to the end of the route counts as arrived
AUTO_ACCEPT_S = 45         # simulated hospital accepts if nobody answers the dashboard
STATUSES = ["requested", "waiting", "assigned", "on_the_way", "arrived", "to_hospital", "reached", "closed"]


# How far from the nearest known junction an SOS may be (metres).
class OutsideArea(ValueError):
    """The place has no road data on this server, so no ambulance can be routed there."""


ESTIMATE_EVERY_S = 2.0
SERVICE_RADIUS_M = float(os.environ.get("SERVICE_RADIUS_M", "1500"))

class Clock:
    """Simulated time, running `speed` times faster than real time."""

    def __init__(self, speed: float = 1.0, start: float | None = None):
        self.speed = speed
        self.real0 = time.time()
        self.sim0 = start if start is not None else self.real0

    def now(self) -> float:
        return self.sim0 + (time.time() - self.real0) * self.speed


class ManualClock:
    def __init__(self, start: float):
        self.t = start
        self.speed = 1.0

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


@dataclass
class Profile:
    id: str
    name: str
    phone: str
    blood_group: str = ""
    allergies: str = ""
    conditions: str = ""
    medicines: str = ""
    contact_name: str = ""
    contact_phone: str = ""
    address: str = ""
    home: LatLng | None = None
    landmark: str = ""
    photo_url: str = ""
    language: str = "en"
    consent: bool = True


@dataclass
class Emergency:
    id: str
    pos: LatLng
    created: float
    profile: Profile | None
    caller_phone: str
    language: str = "en"
    source: str = "app"          # app, sms, family, widget
    booked_by: str = ""
    status: str = "requested"
    priority: str = ""
    needs: str = ""
    specialty: str = "general"
    triage: dict = field(default_factory=dict)
    ambulance: str | None = None
    hospital: str | None = None
    hospital_status: str = ""     # requested, accepted, declined
    hospital_requested_at: float = 0.0
    declined: set[str] = field(default_factory=set)
    ranking: list[dict] = field(default_factory=list)
    code: str = field(default_factory=lambda: secrets.token_urlsafe(16))
    route: Route | None = None
    seg_idx: int = 0
    seg_progress: float = 0.0
    eta_s: float = 0.0
    last_route_change: float = -1e9
    last_reroute_check: float = 0.0
    alerted_drivers: set[str] = field(default_factory=set)
    notified_police: set[str] = field(default_factory=set)
    vitals: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    times: dict[str, float] = field(default_factory=dict)
    scene_until: float = 0.0
    seg_entry: tuple[float, float] | None = None  # (entry time, car time predicted at entry)
    plan: dict[str, tuple[float, float]] = field(default_factory=dict)  # seg -> (blend forecast, current-speed-only forecast), as planned

    @property
    def active(self) -> bool:
        return self.status not in ("reached", "closed")


@dataclass
class Car:
    """A driver-app user: sends speed in, gets a voice alert out."""
    id: str
    pos: LatLng
    heading: float = 0.0
    speed_kmph: float = 0.0
    simulated: bool = True
    factor: float = 1.0
    route: list[str] = field(default_factory=list)
    progress: float = 0.0
    parked: bool = False
    last_probe: float = 0.0


@dataclass
class AlertRecord:
    id: int
    emergency: str
    receiver: str     # driver id or police junction
    kind: str         # driver, police
    sent: float
    received: float | None = None
    message: str = ""


class System:
    def __init__(self, clock=None, seed: int = 7, simulate: bool = True, city: str | None = None, store=None):
        self.clock = clock or Clock(float(os.environ.get("SIM_SPEED", "4" if simulate else "1")))
        self.rng = random.Random(seed)
        city = city if city is not None else os.environ.get("CITY", "")
        self.net, self.layout = load_city(city) if city else grid_city()
        self.net: RoadNetwork
        self.traffic = TrafficModel(self.net)
        self.router = Router(self.net, self.traffic, ambulance_factor=0.9)
        self.simulate = simulate
        self.profiles: dict[str, Profile] = {}
        self.ambulances: dict[str, Ambulance] = {}
        self.hospitals: dict[str, Hospital] = {}
        self.emergencies: dict[str, Emergency] = {}
        self.cars: dict[str, Car] = {}
        self.alerts: list[AlertRecord] = []
        self.subs: dict[str, set[asyncio.Queue]] = {}
        self.truth_noise = {sid: self.rng.uniform(0.75, 1.5) for sid in self.net.segments}
        self.incidents: dict[str, tuple[float, float]] = {}  # seg -> (factor, until)
        self.estimates = {}
        self.metrics = {"pred_err": [], "naive_err": [], "sos_latency": []}
        self._eid = 0
        self._aid = 0
        self._last_map = -1e9
        self._last_usual = -1e9
        self.live = live_traffic.from_env(self.net, self.traffic)
        self.store = store
        self._last_save = -1e9
        self._last_est = -1e9
        # Areas loaded on demand anywhere in India (see areas.py).
        self.areas: dict[str, Area] = {}
        self.auto_areas = os.environ.get("AUTO_AREAS", "1" if simulate else "0") == "1"
        self.fetch_area = areamod.fetch          # tests put a fake map service here
        self.on_new_places = None               # called with (hospitals, ambulances, police junctions)
        self._area_lock = threading.Lock()      # one download at a time
        self._area_times: list[float] = []
        self._area_n = 0
        self._area_js: tuple[int, dict[str, list[str]]] = (-1, {})
        self._seed_demo()
        if store is not None:
            self._restore_areas()
            self._restore()

    # ------------------------------------------------------------------ setup
    def now(self) -> float:
        return self.clock.now()

    def clock_speed(self) -> float:
        return float(getattr(self.clock, "speed", 1.0))

    def _seed_demo(self) -> None:
        now = self.now()
        L = self.layout
        within = L.main_road_within_m

        def snap(p):
            return self.net.nearest_main_junction(p, within) if within > 0 else self.net.nearest_junction(p)
        for h in L.hospitals:
            self.hospitals[h["id"]] = Hospital(
                h["id"], h["name"], snap(tuple(h["at"])), set(h.get("specialties", ["general"])),
                int(h.get("free_beds", 0)), float(h.get("waiting_min", 5)) * 60, now, h.get("phone", ""))
        for i, a in enumerate(L.ambulances):
            pos = self.net.junctions[snap(tuple(a["at"]))].pos
            self.ambulances[a["id"]] = Ambulance(a["id"], a["vehicle_no"], a.get("type", "BLS"), pos,
                                                 a.get("crew_phone", f"+91-90000-1108{i + 1}"), last_update=now)
        for p in L.profiles:
            d = dict(p)
            home = d.pop("home", None)
            self.profiles[d["id"]] = Profile(home=tuple(home) if home else None, **d)
        if self.simulate:
            for i in range(L.sim_cars):
                self._spawn_car(f"C{i}")
            for i in range(5):  # phones left in parked cars and walkers: must be filtered out
                sid = self.rng.choice(list(self.net.segments))
                poly = self.net.seg_poly(sid)
                self.cars[f"PK{i}"] = Car(f"PK{i}", poly.point_at(poly.length / 2), self.net.segments[sid].bearing,
                                          0.0, True, route=[sid], parked=True)

    def area_junctions(self, aid: str) -> list[str]:
        v = self.net.version
        if self._area_js[0] != v:
            by: dict[str, list[str]] = {}
            for j in self.net.junctions:
                by.setdefault(self.net.area(j), []).append(j)
            self._area_js = (v, by)
        return self._area_js[1].get(aid, [])

    def _random_route(self, start: str) -> list[str]:
        js = self.area_junctions(self.net.area(start))
        if len(js) < 2:
            return []
        dst = start
        while dst == start:
            dst = self.rng.choice(js)
        r = self.router.fastest(start, dst, self.now())
        return r.segments if r else []

    def _spawn_car(self, cid: str, area: str = "") -> None:
        start = self.rng.choice(self.area_junctions(area))
        self.cars[cid] = Car(cid, self.net.junctions[start].pos, factor=self.rng.uniform(0.85, 1.1),
                             route=self._random_route(start))

    # ---------------------------------------------------------------- pub/sub
    def subscribe(self, channel: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.subs.setdefault(channel, set()).add(q)
        return q

    def unsubscribe(self, channel: str, q: asyncio.Queue) -> None:
        self.subs.get(channel, set()).discard(q)

    def publish(self, channel: str, msg: dict) -> None:
        for q in list(self.subs.get(channel, ())):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(msg)

    def log(self, e: Emergency, text: str) -> None:
        e.events.append({"t": self.now(), "text": text})
        self._save(e)  # every change worth logging is worth keeping

    # ------------------------------------------------------------ the record
    def _save(self, e: Emergency) -> None:
        if self.store is not None:
            self.store.save_emergency(self._record(e))

    def _record(self, e: Emergency) -> dict:
        return {
            "id": e.id, "pos": list(e.pos), "created": e.created, "profile": e.profile.id if e.profile else None,
            "caller_phone": e.caller_phone, "language": e.language, "source": e.source, "booked_by": e.booked_by,
            "status": e.status, "priority": e.priority, "needs": e.needs, "specialty": e.specialty,
            "triage": e.triage, "ambulance": e.ambulance, "hospital": e.hospital,
            "hospital_status": e.hospital_status, "hospital_requested_at": e.hospital_requested_at,
            "declined": sorted(e.declined), "ranking": e.ranking, "code": e.code,
            "route": {"segments": e.route.segments, "junctions": e.route.junctions} if e.route else None,
            "eta_s": e.eta_s, "vitals": e.vitals, "events": e.events, "times": e.times,
            "scene_until": e.scene_until, "alerted_drivers": sorted(e.alerted_drivers),
            "notified_police": sorted(e.notified_police),
        }

    def save_fleet(self) -> None:
        """Ambulance positions and learned values; called every few seconds and at shutdown."""
        if self.store is None:
            return
        self.store.save_ambulances(self.ambulances.values())
        self.store.set_meta("ambulance_factor", self.router.ambulance_factor)
        if self.simulate:
            self.store.set_meta("sim_time", self.now())

    def add_profile(self, p: Profile) -> None:
        self.profiles[p.id] = p
        self._save_profile(p)

    def _save_profile(self, p: Profile) -> None:
        if self.store is not None:
            from .auth import phone_key
            d = {**p.__dict__, "home": list(p.home) if p.home else None}
            self.store.save_profile(d, phone_key(p.phone), phone_key(p.contact_phone), self.now())

    def delete_profile(self, pid: str) -> None:
        """Right to erasure: the profile goes; past trips keep only what the record needs."""
        self.profiles.pop(pid, None)
        if self.store is not None:
            self.store.delete_profile(pid)

    def _restore(self) -> None:
        """Load the record after a restart and pick up trips that were under way."""
        st = self.store
        saved_time = st.meta("sim_time")
        if self.simulate and saved_time and isinstance(self.clock, Clock) and saved_time > self.clock.now():
            self.clock.sim0, self.clock.real0 = saved_time, time.time()  # simulated time never goes back
        for d in st.profiles():
            home = d.pop("home", None)
            self.profiles[d["id"]] = Profile(home=tuple(home) if home else None, **d)
        for hid, (beds, wait, upd) in st.hospitals().items():
            if hid in self.hospitals:
                h = self.hospitals[hid]
                h.free_beds, h.waiting_s, h.beds_updated = beds, wait, upd
        for aid, (lat, lng, heading, _status, upd) in st.ambulances().items():
            if aid in self.ambulances:
                a = self.ambulances[aid]
                a.pos, a.heading, a.last_update, a.status = (lat, lng), heading, upd, "available"
        for sid, wd, slot, v in st.usual():
            if sid in self.net.segments:
                self.traffic.usual[(sid, wd, slot)] = v
        for sid in st.blocked_segments():
            if sid in self.net.segments:
                self.traffic.block(sid)
        self.alerts = [AlertRecord(*row) for row in st.alerts()]
        self.router.ambulance_factor = float(st.meta("ambulance_factor", self.router.ambulance_factor))
        self._eid = st.last_emergency_number()
        for d in st.emergencies(open_only=True):
            self._restore_emergency(d)

    def _restore_emergency(self, d: dict) -> None:
        e = Emergency(d["id"], tuple(d["pos"]), d["created"], self.profiles.get(d["profile"]) if d["profile"] else None,
                      d["caller_phone"], d["language"], d["source"], d["booked_by"], d["status"], d["priority"],
                      d["needs"], d["specialty"], d["triage"], d["ambulance"], d["hospital"], d["hospital_status"],
                      d["hospital_requested_at"], set(d["declined"]), d["ranking"], d["code"])
        e.eta_s, e.vitals, e.events, e.times = d["eta_s"], d["vitals"], d["events"], d["times"]
        e.scene_until = d["scene_until"]
        e.alerted_drivers, e.notified_police = set(d["alerted_drivers"]), set(d["notified_police"])
        now = self.now()
        e.last_reroute_check = now
        self.emergencies[e.id] = e
        amb = self.ambulances.get(e.ambulance) if e.ambulance else None
        if e.ambulance and amb is None:  # the ambulance is no longer in the fleet
            e.ambulance, e.status = None, "waiting"
            self.log(e, "Server restarted: the assigned ambulance is gone; waiting for another")
            return
        if amb and e.active:
            amb.status = "busy"
        r = d.get("route")
        if r and all(sid in self.net.segments for sid in r["segments"]):
            e.route = self.router.evaluate(r["segments"], r["junctions"], now)
        # The ambulance kept moving while the server was down: plan again from where it is now.
        if amb and e.status in ("assigned", "on_the_way"):
            self._route_to(e, self.net.nearest_junction(e.pos), "Server restarted: route planned again")
        elif amb and e.status == "to_hospital" and e.hospital in self.hospitals:
            self._route_to(e, self.hospitals[e.hospital].junction, "Server restarted: route planned again")

    # ------------------------------------------------------------ ground truth
    def true_speed(self, sid: str, now: float) -> float:
        seg = self.net.segments[sid]
        if sid in self.traffic.blocked:
            return 2.0
        m = self.traffic.map_speed.get(sid) if self.live else None
        if m and now - m[0] <= 900:
            v = m[1]  # live traffic from the map service: simulated cars drive at the real speed
        else:
            v = min(seg.free_flow_kmph, seg.free_flow_kmph * rush_factor(now) * self.truth_noise[sid])
        inc = self.incidents.get(sid)
        if inc:
            if now < inc[1]:
                v *= inc[0]
            else:
                del self.incidents[sid]
        return v

    def add_jam(self, sid: str, factor: float = 0.15, minutes: float = 15) -> None:
        self.incidents[sid] = (factor, self.now() + minutes * 60)

    # ---------------------------------------------------------------- SOS flow
    def sos(self, pos: LatLng | None, profile_id: str | None = None, phone: str = "", language: str = "en",
            source: str = "app", booked_by: str = "") -> Emergency:
        profile = self.profiles.get(profile_id) if profile_id else None
        if pos is None:
            if not (profile and profile.home):
                raise ValueError("location needed: no GPS and no saved address")
            pos = profile.home
        self.ensure_area(pos)
        self.check_in_area(pos)
        self._eid += 1
        e = Emergency(f"E{self._eid}", pos, self.now(), profile, phone or (profile.phone if profile else ""),
                      language or (profile.language if profile else "en"), source, booked_by)
        e.times["sos"] = e.created
        self.emergencies[e.id] = e
        self.log(e, f"SOS received via {source}" + (f", booked by {booked_by}" if booked_by else ""))
        t0 = time.time()
        self.publish("dispatch", {"type": "sos", "emergency": self.emergency_json(e)})
        self.metrics["sos_latency"].append(time.time() - t0)
        return e

    def check_in_area(self, pos: LatLng) -> None:
        """Only places this server has roads for can be routed. Anywhere else in India the map
        still shows, but an SOS must go to 108 instead of being matched to a far-away junction."""
        from .geo import distance_m
        j = self.net.nearest_junction(pos)
        far = distance_m(self.net.junctions[j].pos, pos)
        if far > SERVICE_RADIUS_M:
            if self.auto_areas and self.areas_near(pos):
                raise OutsideArea("no roads are mapped near this place in OpenStreetMap, so no ambulance "
                                  "can be routed there. Call 108.")
            raise OutsideArea(f"this place is {far / 1000:.0f} km outside the test area, {self.net.name}. "
                              "This test version cannot send an ambulance there. Call 108.")

    # ------------------------------------------------------- areas anywhere in India
    def areas_near(self, pos: LatLng) -> list[Area]:
        return [a for a in self.areas.values()
                if a.bbox[0] <= pos[0] <= a.bbox[2] and a.bbox[1] <= pos[1] <= a.bbox[3]]

    def area_at(self, pos: LatLng) -> str:
        """The area whose roads serve this place ("" is the first map)."""
        return self.net.area(self.net.nearest_junction(pos))

    def ensure_area(self, pos: LatLng) -> Area | None:
        """Make sure there are roads, hospitals and ambulances around pos, downloading them if needed.
        Returns the area (None for the first map). Raises OutsideArea or MapBusy."""
        if areamod.far_from(pos, self.net) <= SERVICE_RADIUS_M or (self.auto_areas and self.areas_near(pos)):
            a = self.areas.get(self.area_at(pos))
            if a:
                a.last_used = self.now()
            return a
        if not self.auto_areas:
            return None  # check_in_area explains
        if not areamod.in_india(pos):
            raise OutsideArea("this place is outside India. This test version covers India only.")
        with self._area_lock:
            if areamod.far_from(pos, self.net) <= SERVICE_RADIUS_M or self.areas_near(pos):
                return self.areas.get(self.area_at(pos))  # loaded while this request waited
            t = time.time()
            self._area_times = [x for x in self._area_times if t - x < 3600]
            if len(self._area_times) >= areamod.AREAS_PER_HOUR:
                raise MapBusy("too many new places were loaded in the last hour")
            self._area_times.append(t)
            bbox = areamod.box_around(pos)
            data = areamod.slim(self.fetch_area(bbox))
            self._area_n += 1
            aid = f"R{self._area_n}"
            area = self._add_area(aid, data, pos, bbox, self.now())
            if self.store is not None:
                self.store.save_area(aid, area.name, areamod.pack({"center": list(pos), "bbox": list(bbox), "osm": data}), area.created)
                self.save_fleet()
            self._evict_areas(keep=aid)
            return area

    def _add_area(self, aid: str, data: dict, center: LatLng, bbox, created: float) -> Area:
        name = areamod.place_name(data, center)
        sub = areamod.build(data, name)
        if len(sub.junctions) < areamod.MIN_JUNCTIONS:
            raise OutsideArea("almost no roads are mapped around this place in OpenStreetMap, so no "
                              "ambulance can be routed there. Call 108.")
        mark_police_posts(sub, CityLayout(auto_police_posts=areamod.POLICE_POSTS))
        now = self.now()
        rng = random.Random(f"{aid}:{center}")
        pre = f"{aid}."
        # Real hospitals from the map, nearest first, each on its own nearby main road.
        hospitals, used = {}, set()
        found = sorted(areamod.hospitals_in(data), key=lambda h: distance_m(h[1], center))
        for hname, hpos in found:
            if len(hospitals) >= 4:
                break
            if not (bbox[0] <= hpos[0] <= bbox[2] and bbox[1] <= hpos[1] <= bbox[3]):
                continue
            j = sub.nearest_main_junction(hpos, 300)
            if j in used or distance_m(sub.junctions[j].pos, hpos) > 600:
                continue
            used.add(j)
            hid = f"{aid}H{len(hospitals) + 1}"
            hospitals[hid] = Hospital(hid, f"{hname} (demo beds)", pre + j,
                                      {"general", "emergency", "trauma", "cardiology"},
                                      rng.randint(1, 5), rng.randint(5, 15) * 60.0, now)
        if not hospitals:
            hid = f"{aid}H1"
            j = sub.nearest_main_junction(center, 800)
            hospitals[hid] = Hospital(hid, "Demo hospital (none mapped here)", pre + j,
                                      {"general", "emergency", "trauma", "cardiology"}, 4, 600.0, now)
        ambulances = {}
        for k, (east, north, kind) in enumerate([(-700, 500, "ALS"), (700, -500, "BLS")]):
            j = sub.nearest_main_junction(offset(center, east, north), 500)
            amb_id = f"{aid}A{k + 1}"
            ambulances[amb_id] = Ambulance(amb_id, f"DEMO {aid}-{k + 1}", kind, sub.junctions[j].pos, "", last_update=now)
        self.net.merge_area(aid, sub)
        noise = {sid: self.rng.uniform(0.75, 1.5) for sid in self.net.segments if sid.startswith(pre)}
        self.truth_noise = {**self.truth_noise, **noise}
        self.hospitals = {**self.hospitals, **hospitals}
        self.ambulances = {**self.ambulances, **ambulances}
        area = Area(aid, name, tuple(center), tuple(bbox), created, now, list(hospitals), list(ambulances))
        if self.simulate:
            for i in range(areamod.DEMO_CARS):
                cid = f"{aid}C{i}"
                self._spawn_car(cid, aid)
                area.cars.append(cid)
        self.areas = {**self.areas, aid: area}
        police = [pre + j for j, x in sub.junctions.items() if x.police_post]
        if self.on_new_places:
            self.on_new_places(list(hospitals.values()), list(ambulances.values()), police)
        self.publish("dispatch", {"type": "area", "area": area.json()})
        return area

    def _evict_areas(self, keep: str = "") -> None:
        """Keep at most MAX_AREAS: drop the one used longest ago that has no trip under way."""
        while len(self.areas) > areamod.MAX_AREAS:
            busy = {self.area_at(e.pos) for e in self.emergencies.values() if e.status != "closed"}
            idle = [a for a in self.areas.values() if a.id not in busy and a.id != keep]
            if not idle:
                return
            self.remove_area(min(idle, key=lambda a: a.last_used).id)

    def remove_area(self, aid: str) -> None:
        a = self.areas[aid]
        gone_e = [e.id for e in self.emergencies.values() if self.area_at(e.pos) == aid]
        self.areas = {k: v for k, v in self.areas.items() if k != aid}
        self.emergencies = {k: v for k, v in self.emergencies.items() if k not in gone_e}  # closed ones: still in the store
        self.ambulances = {k: v for k, v in self.ambulances.items() if k not in a.ambulances}
        self.hospitals = {k: v for k, v in self.hospitals.items() if k not in a.hospitals}
        self.cars = {k: v for k, v in self.cars.items() if k not in a.cars}
        self.net.remove_area(aid)
        self.truth_noise = {k: v for k, v in self.truth_noise.items() if k in self.net.segments}
        if self.store is not None:
            self.store.delete_area(aid)
        self.publish("dispatch", {"type": "area_removed", "id": aid})

    def _restore_areas(self) -> None:
        for aid, _name, blob, created in self.store.areas():
            try:
                d = areamod.unpack(blob)
                self._add_area(aid, d["osm"], tuple(d["center"]), tuple(d["bbox"]), created)
            except Exception:  # noqa: BLE001 - a bad saved area must not stop the server
                self.store.delete_area(aid)
                continue
            self._area_n = max(self._area_n, int(aid[1:]) if aid[1:].isdigit() else 0)
        self._evict_areas()

    def areas_json(self) -> list[dict]:
        return [a.json() for a in self.areas.values()]

    def sms_text(self, profile_id: str, pos: LatLng) -> str:
        return f"SOS {profile_id} {pos[0]:.5f},{pos[1]:.5f}"

    def sos_from_sms(self, sender: str, body: str) -> Emergency:
        m = re.match(r"\s*SOS\s+(\S+)?\s*(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)", body, re.I)
        if m:
            return self.sos((float(m.group(2)), float(m.group(3))), m.group(1), sender, source="sms")
        m = re.match(r"\s*SOS\s+(\S+)", body, re.I)
        if m:
            return self.sos(None, m.group(1), sender, source="sms")
        raise ValueError("SMS not understood; expected 'SOS <profile id> <lat>,<lng>'")

    def triage_and_dispatch(self, eid: str, t: Triage) -> Emergency:
        e = self.emergencies[eid]
        if e.status != "requested":
            raise ValueError("already dispatched")
        a = assess(t)
        e.priority, e.needs, e.specialty = a["priority"], a["needs"], a["specialty"]
        e.triage = {**t.__dict__, **a}
        self.log(e, "No answer or unclear: treated as emergency" if a["unclear"]
                 else f"Triage: {e.priority}, needs {e.needs}, {e.specialty}")
        self._assign(e)
        return e

    def _assign(self, e: Emergency) -> None:
        now = self.now()
        dst = self.net.nearest_junction(e.pos)
        options = []
        for amb in self.ambulances.values():
            if not suitable(amb, e.needs):
                continue
            r = self.router.fastest(self.net.nearest_junction(amb.pos), dst, now)
            if r:
                options.append((r.total_s, amb, r))
        if not options and e.needs == "ALS":
            # No advanced crew free: send the fastest basic one rather than nothing.
            for amb in self.ambulances.values():
                if amb.status == "available":
                    r = self.router.fastest(self.net.nearest_junction(amb.pos), dst, now)
                    if r:
                        options.append((r.total_s, amb, r))
            if options:
                self.log(e, "No ALS free: nearest BLS sent")
        if not options:
            e.status = "waiting"
            self.log(e, "No ambulance free: waiting")
            self.publish("dispatch", {"type": "update", "emergency": self.emergency_json(e)})
            return
        options.sort(key=lambda o: o[0])
        _, amb, route = options[0]
        amb.status = "busy"
        e.ambulance = amb.id
        e.route, e.seg_idx, e.seg_progress = route, 0, 0.0
        e.last_route_change = now
        e.last_reroute_check = now
        e.eta_s = route.total_s
        self._plan(e)
        e.status = "assigned"
        e.times["assigned"] = now
        self.log(e, f"Ambulance {amb.vehicle_no} assigned, ETA {round(route.total_s / 60, 1)} min")
        self._rank(e)
        self._broadcast(e)

    def _rank(self, e: Emergency) -> None:
        now = self.now()
        src = self.net.nearest_junction(e.pos)
        travel = {}
        for h in self.hospitals.values():
            if h.id in e.declined:
                continue
            r = self.router.fastest(src, h.junction, now)
            if r:
                travel[h.id] = r.total_s
        e.ranking = rank_hospitals(list(self.hospitals.values()), e.specialty, travel, now)
        if e.ranking and (e.hospital is None or e.hospital in e.declined):
            self._request_hospital(e, e.ranking[0]["hospital"])

    def _request_hospital(self, e: Emergency, hid: str) -> None:
        e.hospital, e.hospital_status, e.hospital_requested_at = hid, "requested", self.now()
        self.log(e, f"Pre-alert sent to {self.hospitals[hid].name}")
        self.publish(f"hospital:{hid}", {"type": "request", "emergency": self.emergency_json(e, for_hospital=True)})

    def hospital_answer(self, hid: str, eid: str, accept: bool) -> Emergency:
        e = self.emergencies[eid]
        h = self.hospitals[hid]
        if e.hospital != hid:
            raise ValueError("this hospital was not asked for this patient")
        if accept:
            e.hospital_status = "accepted"
            h.accepted.add(eid)
            self.log(e, f"{h.name} accepted the patient")
        else:
            e.declined.add(hid)
            e.hospital_status = "declined"
            self.log(e, f"{h.name} declined; asking the next hospital")
            self._rank(e)
            if e.status == "to_hospital" and e.hospital not in e.declined:
                self._route_to(e, self.hospitals[e.hospital].junction, "Hospital changed")
        self._broadcast(e)
        return e

    def set_beds(self, hid: str, free_beds: int, waiting_s: float | None = None) -> Hospital:
        h = self.hospitals[hid]
        h.free_beds = max(0, free_beds)
        if waiting_s is not None:
            h.waiting_s = waiting_s
        h.beds_updated = self.now()
        if self.store is not None:
            self.store.save_hospital(h)
        return h

    def add_vitals(self, eid: str, readings: dict) -> dict:
        e = self.emergencies[eid]
        rec = {"t": self.now(), **readings}
        e.vitals.append(rec)
        self._save(e)
        if e.hospital:
            self.publish(f"hospital:{e.hospital}", {"type": "vitals", "emergency": eid, "vitals": rec})
        self.publish("dispatch", {"type": "vitals", "emergency": eid, "vitals": rec})
        return rec

    def set_status(self, eid: str, status: str) -> Emergency:
        e = self.emergencies[eid]
        if status not in STATUSES:
            raise ValueError(f"unknown status {status}")
        if status == "to_hospital" and e.status != "to_hospital":
            self._leave_scene(e)
        elif status in ("reached", "closed"):
            self._finish(e, status)
        else:
            e.status = status
            e.times[status] = self.now()
            self._save(e)
        self._broadcast(e)
        return e

    # ---------------------------------------------------------------- reports
    def report(self, sid: str, kind: str, by: str = "") -> None:
        if sid not in self.net.segments:
            raise ValueError("unknown segment")
        if kind in ("block", "accident", "flooding", "procession"):
            self.traffic.block(sid)
        elif kind == "clear":
            self.traffic.clear(sid)
            self.incidents.pop(sid, None)
        else:
            raise ValueError("kind must be block, accident, flooding, procession or clear")
        if self.store is not None:
            self.store.save_report(sid, kind, by, self.now())
        self.publish("dispatch", {"type": "report", "segment": sid, "kind": kind, "by": by})
        if kind != "clear":
            for e in self.emergencies.values():
                if e.active and e.route and sid in e.route.segments[e.seg_idx + 1:]:
                    self.check_reroute(e, force=True)

    # ------------------------------------------------------------- movement
    def ambulance_location(self, aid: str, pos: LatLng, heading: float = 0.0) -> None:
        """Location from a real ambulance app: match it to the route."""
        amb = self.ambulances[aid]
        amb.pos, amb.heading, amb.last_update, amb.live_gps = pos, heading, self.now(), True
        e = self._trip_of(aid)
        if e and e.route and e.status in ("assigned", "on_the_way", "to_hospital"):
            if e.status == "assigned":
                e.status, e.times["on_the_way"] = "on_the_way", self.now()
                self.log(e, "Ambulance on the way")
            poly = e.route.polyline(self.net)
            along = poly.project(pos)[0]
            if along >= poly.length - ARRIVE_WITHIN_M:
                self._arrive(e)
                return
            d = 0.0
            for i, sid in enumerate(e.route.segments):
                L = self.net.segments[sid].length_m
                if along <= d + L or i == len(e.route.segments) - 1:
                    e.seg_idx, e.seg_progress = i, min(L, along - d)
                    break
                d += L
            self._after_move(e)

    def _trip_of(self, aid: str) -> Emergency | None:
        for e in self.emergencies.values():
            if e.ambulance == aid and e.active:
                return e
        return None

    def _advance_ambulance(self, e: Emergency, dt: float, now: float) -> None:
        amb = self.ambulances[e.ambulance]
        if e.status == "assigned":
            e.status, e.times["on_the_way"] = "on_the_way", now
            self.log(e, "Ambulance on the way")
        if not e.route or not e.route.segments:
            self._arrive(e)
            return
        left = dt
        while left > 0 and e.seg_idx < len(e.route.segments):
            sid = e.route.segments[e.seg_idx]
            seg = self.net.segments[sid]
            if e.seg_entry is None:
                e.seg_entry = (now - (dt - left), travel_time_s(seg.length_m, self.traffic.predicted_speed(sid, now, 0)))
            v = self.true_speed(sid, now) * 1.15 / 3.6  # ambulances move a bit faster than cars
            need = (seg.length_m - e.seg_progress) / max(v, 0.5)
            if need <= left:
                left -= need
                self._segment_done(e, sid, now - left)
                e.seg_idx += 1
                e.seg_progress = 0.0
            else:
                e.seg_progress += v * left
                left = 0
            amb.heading = self.net.seg_poly(sid).project(self.net.seg_poly(sid).point_at(e.seg_progress))[2]
        if e.seg_idx >= len(e.route.segments):
            e.seg_idx = len(e.route.segments) - 1
            e.seg_progress = self.net.segments[e.route.segments[-1]].length_m
            self._arrive(e)
            return
        amb.pos = self._pos(e)
        amb.last_update = now
        self._after_move(e)

    def _segment_done(self, e: Emergency, sid: str, t: float) -> None:
        """Learn from the real ambulance time: tunes the ambulance factor and measures error."""
        if not e.seg_entry:
            return
        t0, car_pred = e.seg_entry
        actual = t - t0
        e.seg_entry = None
        if actual <= 0:
            return
        f = self.router.ambulance_factor
        if sid in e.plan:  # forecast made when the route was planned, minutes before reaching this road
            blend, naive = e.plan.pop(sid)
            self.metrics["pred_err"].append(abs(blend - actual))
            self.metrics["naive_err"].append(abs(naive - actual))
        ratio = max(0.5, min(1.5, actual / car_pred))
        self.router.ambulance_factor = 0.9 * f + 0.1 * ratio

    def _plan(self, e: Emergency) -> None:
        """Remember the travel-time forecast for each road ahead, to measure prediction error later."""
        now, t, f = self.now(), 0.0, self.router.ambulance_factor
        e.plan = {}
        for i, sid in enumerate(e.route.segments):
            if i < e.seg_idx:
                continue
            seg = self.net.segments[sid]
            blend = self.router.seg_time(sid, now, t)
            naive = travel_time_s(seg.length_m, self.traffic.current_speed(sid, now)[0]) * f
            if i > e.seg_idx or e.seg_progress == 0:
                e.plan[sid] = (blend, naive)
            t += blend

    def _pos(self, e: Emergency) -> LatLng:
        return self.net.seg_poly(e.route.segments[e.seg_idx]).point_at(e.seg_progress)

    def along_m(self, e: Emergency) -> float:
        return sum(self.net.segments[s].length_m for s in e.route.segments[:e.seg_idx]) + e.seg_progress

    def _time_left_on_current(self, e: Emergency, now: float) -> float:
        sid = e.route.segments[e.seg_idx]
        seg = self.net.segments[sid]
        frac = max(0.0, 1 - e.seg_progress / seg.length_m)
        return self.router.seg_time(sid, now, 0) * frac

    def _after_move(self, e: Emergency) -> None:
        now = self.now()
        first_left = self._time_left_on_current(e, now)
        rest = e.route.segments[e.seg_idx + 1:]
        seg_s, t = [], first_left
        for sid in rest:
            dt = self.router.seg_time(sid, now, t)
            seg_s.append(dt)
            t += dt
        e.eta_s = t
        # Police at junctions about 90 s ahead.
        etas = alerts.junction_etas(e.route.junctions[e.seg_idx + 1:], seg_s, first_left)
        police = {j for j, jn in self.net.junctions.items() if jn.police_post}
        for j in alerts.police_to_notify(etas, police, e.notified_police):
            e.notified_police.add(j)
            self._send_alert(e, j, "police", f"Ambulance {self.ambulances[e.ambulance].vehicle_no} reaching "
                             f"{self.net.junctions[j].name} in about {round(etas[j])} s. Please clear the way.",
                             extra={"eta_s": round(etas[j]), "junction": j})
        # Drivers ahead on the route.
        line = e.route.polyline(self.net)
        along = self.along_m(e)
        for car in self.cars.values():
            if car.parked:
                continue
            key = car.id
            if alerts.driver_should_alert(line, along, car.pos, car.heading, key in e.alerted_drivers):
                e.alerted_drivers.add(key)
                self._send_alert(e, car.id, "driver", "Ambulance behind you. Please move to the left.")
        if now - e.last_reroute_check >= REROUTE_EVERY_S:
            self.check_reroute(e)
        self._broadcast(e)

    def _send_alert(self, e: Emergency, receiver: str, kind: str, message: str, extra: dict | None = None) -> None:
        rec = AlertRecord((self.alerts[-1].id if self.alerts else 0) + 1, e.id, receiver, kind, self.now(), message=message)
        if self.cars.get(receiver, None) is not None and self.cars[receiver].simulated:
            rec.received = rec.sent + self.rng.uniform(0.3, 1.5)  # simulated phone delivery delay
        self.alerts.append(rec)
        if self.store is not None:
            self.store.save_alert(rec)
        channel = f"police:{receiver}" if kind == "police" else f"driver:{receiver}"
        payload = {"type": "alert", "alert_id": rec.id, "message": message, "sent": rec.sent, **(extra or {})}
        if kind == "police":
            payload["emergency"] = self.emergency_json(e, for_police=True)
        self.publish(channel, payload)
        self.publish("dispatch", {"type": "alert", "kind": kind, "receiver": receiver, "emergency": e.id})

    def ack_alert(self, alert_id: int) -> None:
        for a in self.alerts:
            if a.id == alert_id and a.received is None:
                a.received = self.now()
                if self.store is not None:
                    self.store.save_alert(a)

    # ------------------------------------------------------------- rerouting
    def check_reroute(self, e: Emergency, force: bool = False) -> bool:
        now = self.now()
        e.last_reroute_check = now
        if not e.route or not e.route.segments or e.status not in ("assigned", "on_the_way", "to_hospital"):
            return False
        nxt_j = e.route.junctions[e.seg_idx + 1]
        dst = e.route.junctions[-1]
        current_rest = e.route.segments[e.seg_idx + 1:]
        first_left = self._time_left_on_current(e, now)
        if not current_rest:
            return False
        blocked = any(s in self.traffic.blocked for s in current_rest)
        current = self.router.evaluate(current_rest, e.route.junctions[e.seg_idx + 1:], now, first_left)
        options = self.router.alternatives(nxt_j, dst, now, k=4, start_offset_s=first_left)
        options = [o for o in options if o.segments != current_rest]
        if not options:
            return False
        best = options[0]
        current_s = float("inf") if blocked else current.total_s
        if not should_reroute(current_s, best.total_s, blocked, now - e.last_route_change):
            return False
        cur_seg = self.net.segments[e.route.segments[e.seg_idx]]
        to_next = cur_seg.length_m - e.seg_progress
        if not blocked and divergence_distance_m(self.net, current_rest, best.segments, to_next) < MIN_TURN_NOTICE_M:
            return False  # too late to tell the driver; try again next check
        saved = (current.total_s - best.total_s) if not blocked else None
        e.route = Route([e.route.segments[e.seg_idx]] + best.segments,
                        [e.route.junctions[e.seg_idx]] + best.junctions, best.total_s)
        e.seg_idx = 0
        e.last_route_change = now
        self._plan(e)
        msg = "Road ahead blocked. New route." if blocked else f"New route, saves {max(1, round(saved / 60))} minutes."
        self.log(e, msg)
        self.publish(f"ambulance:{e.ambulance}", {"type": "voice", "message": msg})
        self.publish(f"track:{e.code}", {"type": "voice", "message": msg})
        e.alerted_drivers.clear()  # new road: drivers on it have not heard yet
        self._broadcast(e)
        return True

    def _route_to(self, e: Emergency, dst: str, reason: str) -> None:
        now = self.now()
        start = self.net.nearest_junction(self.ambulances[e.ambulance].pos)
        r = self.router.fastest(start, dst, now)
        if r is None:
            self.log(e, "No route found")
            return
        if not r.segments:  # already there
            r = Route([], [start], 0.0)
        e.route, e.seg_idx, e.seg_progress = r, 0, 0.0
        e.last_route_change = now
        e.notified_police.clear()
        e.alerted_drivers.clear()
        e.eta_s = r.total_s
        self._plan(e)
        self.log(e, f"{reason}: ETA {round(r.total_s / 60, 1)} min")

    def _arrive(self, e: Emergency) -> None:
        now = self.now()
        amb = self.ambulances[e.ambulance]
        if e.status in ("assigned", "on_the_way"):
            e.status, e.times["arrived"] = "arrived", now
            amb.pos = self.net.junctions[e.route.junctions[-1]].pos
            e.scene_until = now + ON_SCENE_S
            e.eta_s = 0
            self.log(e, "Ambulance arrived at patient")
        elif e.status == "to_hospital":
            self._finish(e, "reached")
        self._broadcast(e)

    def _leave_scene(self, e: Emergency) -> None:
        e.status, e.times["to_hospital"] = "to_hospital", self.now()
        self._rank(e)
        if not e.ranking:  # every hospital declined: start again and let the dispatcher phone them
            e.declined.clear()
            e.hospital = None
            self.log(e, "All hospitals declined: dispatcher to phone hospitals")
            self._rank(e)
        if e.hospital:
            self._route_to(e, self.hospitals[e.hospital].junction, f"Going to {self.hospitals[e.hospital].name}")

    def _finish(self, e: Emergency, status: str) -> None:
        now = self.now()
        e.status = status
        e.times[status] = now
        if e.ambulance:
            amb = self.ambulances[e.ambulance]
            amb.status = "available"
            if e.hospital and status == "reached":
                amb.pos = self.net.junctions[self.hospitals[e.hospital].junction].pos
                h = self.hospitals[e.hospital]
                h.free_beds = max(0, h.free_beds - 1)
                h.beds_updated = now
                if self.store is not None:
                    self.store.save_hospital(h)
        e.eta_s = 0
        self.log(e, "Reached hospital" if status == "reached" else "Trip closed")
        self.publish(f"track:{e.code}", {"type": "ended"})
        # Anyone waiting for an ambulance can now get this one.
        for other in self.emergencies.values():
            if other.status == "waiting":
                self._assign(other)

    # ----------------------------------------------------------- simulation
    def tick(self, dt: float) -> None:
        now = self.now()
        if self.simulate:
            self._move_cars(dt, now)
            if not self.live and now - self._last_map >= 60:  # simulated map service: main roads, a minute late
                self._last_map = now
                for sid, seg in self.net.segments.items():
                    if seg.main:
                        self.traffic.set_map_speed(sid, self.true_speed(sid, now) * self.rng.uniform(0.9, 1.1), now)
        # Estimate traffic and learn each road's usual speed, from real or simulated phones alike.
        # The estimates only feed the map and the learning, so every 2 s (real time) is enough.
        # With several areas loaded this is the most costly step: then it runs less often
        # (about every 10 s with 7 areas), to stay light on a small server.
        every = max(ESTIMATE_EVERY_S, len(self.net.segments) / 4000 * 1.5)
        if time.monotonic() - self._last_est >= every or not self.estimates:
            self._last_est = time.monotonic()
            self.estimates = self.traffic.estimate_all(now)
        if now - self._last_usual >= 300:
            self._last_usual = now
            learned = []
            for sid, est in self.estimates.items():
                if est.source == "probes":
                    self.traffic.record_usual(sid, now, est.speed_kmph, alpha=0.05)
                    key = (sid, *slot_key(now))
                    learned.append((*key, self.traffic.usual[key]))
            if self.store is not None:
                self.store.save_usual(learned)
        if self.store is not None and now - self._last_save >= 10 * self.clock_speed():
            self._last_save = now
            self.save_fleet()
        if not self.simulate:
            for e in list(self.emergencies.values()):
                self._auto_steps(e, now)
            return
        for e in list(self.emergencies.values()):
            if e.ambulance and e.status in ("assigned", "on_the_way", "to_hospital") \
                    and not self.ambulances[e.ambulance].live_gps:
                self._advance_ambulance(e, dt, now)
            self._auto_steps(e, now)
        self.publish("dispatch", {"type": "tick", "t": now})

    def _auto_steps(self, e: Emergency, now: float) -> None:
        if e.status == "requested" and now - e.created >= AUTO_DISPATCH_S:
            self.log(e, "No call-back answer in time")
            self.triage_and_dispatch(e.id, Triage(answered=False))
        if e.status == "arrived" and self.simulate and now >= e.scene_until:
            self._leave_scene(e)
            self._broadcast(e)
        if e.hospital_status == "requested" and now - e.hospital_requested_at >= AUTO_ACCEPT_S:
            if self.simulate:
                self.hospital_answer(e.hospital, e.id, True)
        if self.simulate and e.status == "to_hospital" and (not e.vitals or now - e.vitals[-1]["t"] >= 60):
            self.add_vitals(e.id, self._sim_vitals(e))

    def _sim_vitals(self, e: Emergency) -> dict:
        r = self.rng
        cardiac = e.specialty == "cardiology"
        return {"spo2": r.randint(88, 95) if cardiac else r.randint(94, 99), "pulse": r.randint(95, 125) if cardiac else r.randint(70, 100),
                "bp": f"{r.randint(100, 160)}/{r.randint(60, 100)}", "resp_rate": r.randint(14, 26),
                "temp_c": round(r.uniform(36.4, 38.2), 1), "consciousness": "Alert" if e.triage.get("conscious") is not False else "Responds to pain",
                "sugar_mgdl": r.randint(80, 220), "ecg": "ST elevation (to confirm)" if cardiac else "Sinus rhythm",
                "simulated": True}

    def _move_cars(self, dt: float, now: float) -> None:
        for car in self.cars.values():
            if not car.simulated:
                continue
            if car.parked:
                if now - car.last_probe >= 5:
                    car.last_probe = now
                    self.traffic.add_probe(car.route[0], car.id, self.rng.uniform(0, 4), now)
                continue
            if not car.route:
                car.route = self._random_route(self.net.nearest_junction(car.pos))
                car.progress = 0.0
                if not car.route:
                    continue
            sid = car.route[0]
            seg = self.net.segments[sid]
            v = self.true_speed(sid, now) * car.factor / 3.6
            car.progress += v * dt
            car.speed_kmph = v * 3.6
            car.heading = seg.bearing
            if car.progress >= seg.length_m:
                car.progress -= seg.length_m
                car.route.pop(0)
                if not car.route:
                    car.pos = self.net.junctions[seg.end].pos
                    continue
                sid = car.route[0]
                seg = self.net.segments[sid]
                car.progress = min(car.progress, seg.length_m)
            poly = self.net.seg_poly(sid)
            car.pos = poly.point_at(car.progress)
            car.heading = poly.project(car.pos)[2]
            if now - car.last_probe >= 2:
                car.last_probe = now
                self.traffic.add_probe(sid, car.id, max(0.0, car.speed_kmph * self.rng.uniform(0.9, 1.1)), now)

    def driver_update(self, did: str, pos: LatLng, heading: float, speed_kmph: float) -> list[dict]:
        """A real driver app sends its speed; returns any alerts it should speak."""
        now = self.now()
        car = self.cars.get(did) or Car(did, pos, simulated=False)
        car.pos, car.heading, car.speed_kmph, car.simulated = pos, heading, speed_kmph, False
        self.cars[did] = car
        sid = self.net.match(pos, heading if speed_kmph > 5 else None)
        if sid:
            self.traffic.add_probe(sid, did, speed_kmph, now)
        out = []
        for e in self.emergencies.values():
            if e.active and e.route and e.status in ("on_the_way", "to_hospital", "assigned"):
                if alerts.driver_should_alert(e.route.polyline(self.net), self.along_m(e), pos, heading,
                                              did in e.alerted_drivers):
                    e.alerted_drivers.add(did)
                    self._send_alert(e, did, "driver", "Ambulance behind you. Please move to the left.")
                    out.append({"alert_id": self.alerts[-1].id, "message": self.alerts[-1].message})
        return out

    async def run(self, real_interval: float = 0.5) -> None:
        last = self.now()
        while True:
            await asyncio.sleep(real_interval)
            now = self.now()
            try:
                self.tick(now - last)
            except Exception as exc:  # keep the server alive; show the error in logs
                print("tick error:", repr(exc))
            last = now

    # ---------------------------------------------------------- serialising
    def _broadcast(self, e: Emergency) -> None:
        self.publish(f"track:{e.code}", {"type": "update", "trip": self.track_json(e)})
        self.publish("dispatch", {"type": "update", "emergency": self.emergency_json(e)})
        if e.hospital:
            self.publish(f"hospital:{e.hospital}", {"type": "update", "emergency": self.emergency_json(e, for_hospital=True)})
        if e.ambulance:
            self.publish(f"ambulance:{e.ambulance}", {"type": "update", "emergency": self.emergency_json(e, for_crew=True)})

    def _amb_json(self, a: Ambulance) -> dict:
        return {"id": a.id, "vehicle_no": a.vehicle_no, "type": a.type, "pos": list(a.pos), "status": a.status,
                "heading": a.heading, "crew_phone": a.crew_phone, "last_update": a.last_update}

    def emergency_json(self, e: Emergency, for_hospital: bool = False, for_police: bool = False,
                       for_crew: bool = False) -> dict:
        """for_police: no medical detail. for_hospital: medical detail, no caller details.
        for_crew: as for the hospital, plus the caller's phone so the crew can call."""
        if for_crew:
            d = self.emergency_json(e, for_hospital=True)
            d.update({"caller_phone": e.caller_phone, "source": e.source, "booked_by": e.booked_by})
            return d
        d = {
            "id": e.id, "status": e.status, "priority": e.priority, "needs": e.needs, "specialty": e.specialty,
            "pos": list(e.pos), "ambulance": self._amb_json(self.ambulances[e.ambulance]) if e.ambulance else None,
            "hospital": e.hospital, "hospital_status": e.hospital_status,
            "eta_s": round(e.eta_s), "route": e.route.to_json(self.net) if e.route else None,
            "along_m": round(self.along_m(e)) if e.route else 0, "created": e.created,
        }
        if for_police:
            return d
        d.update({"vitals": e.vitals[-5:], "triage": e.triage, "language": e.language})
        p = e.profile
        if p and p.consent:
            d["profile"] = {"id": p.id, "name": p.name, "blood_group": p.blood_group, "allergies": p.allergies,
                            "conditions": p.conditions, "medicines": p.medicines,
                            "landmark": p.landmark, "photo_url": p.photo_url}
        if for_hospital:
            return d
        d.update({"caller_phone": e.caller_phone, "source": e.source, "booked_by": e.booked_by,
                  "ranking": e.ranking, "events": e.events[-12:], "code": e.code,
                  "alerts": {"drivers": sum(1 for a in self.alerts if a.emergency == e.id and a.kind == "driver"),
                             "police": sorted({a.receiver for a in self.alerts if a.emergency == e.id and a.kind == "police"})}})
        if p and p.consent:
            d["profile"].update({"contact": f"{p.contact_name} {p.contact_phone}", "address": p.address})
        return d

    def track_json(self, e: Emergency) -> dict:
        amb = self.ambulances[e.ambulance] if e.ambulance else None
        h = self.hospitals.get(e.hospital) if e.hospital else None
        return {
            "status": e.status, "eta_s": round(e.eta_s), "language": e.language,
            "specialty": e.specialty,  # picks the first-aid steps; no other medical detail here
            "patient_pos": list(e.pos),
            "ambulance": {"vehicle_no": amb.vehicle_no, "pos": list(amb.pos), "heading": amb.heading,
                          "crew_phone": amb.crew_phone, "last_update": amb.last_update} if amb else None,
            "route": e.route.to_json(self.net)["points"] if e.route else [],
            "along_m": round(self.along_m(e)) if e.route else 0,
            "hospital": {"name": h.name, "pos": list(self.net.junctions[h.junction].pos)} if h else None,
            "server_time": self.now(),
        }

    def network_json(self, area: str = "") -> dict:
        """The roads of one area ("" is the first map)."""
        net = self.net
        a = self.areas.get(area)
        if area and not a:
            raise KeyError(area)
        if a:
            a.last_used = self.now()
        js = [j for j in net.junctions.values() if net.area(j.id) == area]
        segs = [s for s in net.segments.values() if net.area(s.start) == area]
        return {
            "junctions": [{"id": j.id, "pos": list(j.pos), "police": j.police_post, "name": j.name} for j in js],
            "segments": [{"id": s.id, "start": s.start, "end": s.end, "free_flow": s.free_flow_kmph,
                          "length_m": round(s.length_m), "road": s.road, "main": s.main,
                          "points": [[round(p[0], 6), round(p[1], 6)] for p in s.points]}
                         for s in segs],
            "name": a.name if a else net.name,
            "area": area,
        }

    def traffic_json(self, areas: set[str] | None = None) -> dict:
        """Road speeds for the map, for some areas or all. Built once per traffic update, not per request."""
        est = self.estimates or self.traffic.estimate_all(self.now())
        if getattr(self, "_traffic_cache", (None,))[0] is not est:
            by: dict[str, dict] = {}
            for sid, x in est.items():
                seg = self.net.segments.get(sid)
                if seg is None:
                    continue
                by.setdefault(self.net.area(seg.start), {})[sid] = {
                    "v": x.speed_kmph, "status": x.status, "src": x.source, "n": x.vehicles}
            self._traffic_cache = (est, by, {k: v for d in by.values() for k, v in d.items()})
        if areas is None:
            return self._traffic_cache[2]
        out: dict = {}
        for a in areas:
            out.update(self._traffic_cache[1].get(a, {}))
        return out

    def state_json(self, traffic: bool = True, areas: set[str] | None = None) -> dict:
        now = self.now()
        return {
            "time": now, "speed": self.clock.speed,
            "traffic": self.traffic_json(areas) if traffic else {},
            "areas": self.areas_json(),
            "ambulances": [self._amb_json(a) for a in self.ambulances.values()],
            "hospitals": [{"id": h.id, "name": h.name, "junction": h.junction, "pos": list(self.net.junctions[h.junction].pos),
                           "specialties": sorted(h.specialties), "free_beds": h.free_beds, "waiting_s": h.waiting_s,
                           "beds_updated": h.beds_updated} for h in self.hospitals.values()],
            "emergencies": [self.emergency_json(e) for e in self.emergencies.values() if e.status != "closed"],
            "cars": [{"id": c.id, "pos": list(c.pos), "parked": c.parked} for c in self.cars.values()],
            "profiles": [{"id": p.id, "name": p.name} for p in self.profiles.values()],
        }

    def priority_segments(self) -> list[str]:
        """Roads ahead of every active ambulance: these get live traffic first."""
        out = []
        for e in self.emergencies.values():
            if e.active and e.route:
                out.extend(e.route.segments[e.seg_idx:e.seg_idx + 15])
        return out

    def metrics_json(self) -> dict:
        def mean(x):
            return round(sum(x) / len(x), 2) if x else None
        delays = [a.received - a.sent for a in self.alerts if a.received is not None]
        return {
            "storage": self.store.kind if self.store else "none (memory only: lost on restart)",
            "sos_to_dispatcher_s": mean(self.metrics["sos_latency"]),
            "alert_delay_s": mean(delays),
            "alerts_sent": len(self.alerts),
            "alerts_by_kind": {k: sum(1 for a in self.alerts if a.kind == k) for k in ("driver", "police")},
            "segment_time_mae_blend_s": mean(self.metrics["pred_err"]),
            "segment_time_mae_current_only_s": mean(self.metrics["naive_err"]),
            "ambulance_factor": round(self.router.ambulance_factor, 3),
            "segments_measured": len(self.metrics["pred_err"]),
            "map": {"name": self.net.name, "junctions": len(self.net.junctions), "segments": len(self.net.segments)},
            "live_traffic": self.live.status() if self.live else None,
        }

    def nearest_segment(self, pos: LatLng) -> str | None:
        return self.net.match(pos, None, max_off_m=80)

    def distance_to_patient(self, e: Emergency) -> float:
        return distance_m(self.ambulances[e.ambulance].pos, e.pos) if e.ambulance else 0.0


