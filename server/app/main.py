"""HTTP and WebSocket API. Run: uvicorn app.main:app --reload (from the server folder)."""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .dispatch import Triage
from .system import System

system = System(simulate=os.environ.get("SIMULATE", "1") == "1")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    tasks = [asyncio.create_task(system.run())]
    if system.live:
        tasks.append(asyncio.create_task(system.live.run(system.priority_segments, system.now)))
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="Smart Ambulance System", lifespan=lifespan)
# The phone apps' web build is served from another origin during development.
app.add_middleware(CORSMiddleware, allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
                   allow_methods=["*"], allow_headers=["*"])


def bad(exc: Exception):
    raise HTTPException(400, str(exc))


def need(table: dict, key: str, what: str):
    if key not in table:
        raise HTTPException(404, f"{what} {key} not found")
    return table[key]


# ---------------------------------------------------------------- models
class SOSIn(BaseModel):
    lat: float | None = None
    lng: float | None = None
    profile_id: str | None = None
    phone: str = ""
    language: str = "en"
    source: str = "app"            # app, widget, family
    booked_by: str = ""


class TriageIn(BaseModel):
    answered: bool = True
    conscious: bool | None = None
    breathing: bool | None = None
    bleeding: bool | None = None
    chest_pain: bool | None = None


class VitalsIn(BaseModel):
    spo2: int | None = None
    pulse: int | None = None
    bp: str | None = None
    resp_rate: int | None = None
    temp_c: float | None = None
    consciousness: str | None = None
    sugar_mgdl: int | None = None
    ecg: str | None = None


class LocationIn(BaseModel):
    lat: float
    lng: float
    heading: float = 0.0
    speed_kmph: float = 0.0


class ReportIn(BaseModel):
    segment: str | None = None
    lat: float | None = None
    lng: float | None = None
    kind: str = "block"
    by: str = ""


class BedsIn(BaseModel):
    free_beds: int
    waiting_s: float | None = None


class SmsIn(BaseModel):
    sender: str
    body: str


class ProfileIn(BaseModel):
    name: str
    phone: str
    blood_group: str = ""
    allergies: str = ""
    conditions: str = ""
    medicines: str = ""
    contact_name: str = ""
    contact_phone: str = ""
    address: str = ""
    lat: float | None = None
    lng: float | None = None
    landmark: str = ""
    photo_url: str = ""
    language: str = "en"
    consent: bool = False


# ------------------------------------------------------------------- REST
@app.get("/api/network")
def network():
    return system.network_json()


@app.get("/api/state")
def state():
    return system.state_json()


@app.get("/api/metrics")
def metrics():
    return system.metrics_json()


@app.post("/api/profiles")
def create_profile(p: ProfileIn):
    from .system import Profile
    pid = f"P{len(system.profiles) + 1}"
    while pid in system.profiles:
        pid += "x"
    data = p.model_dump()
    lat, lng = data.pop("lat"), data.pop("lng")
    system.profiles[pid] = Profile(pid, home=(lat, lng) if lat is not None else None, **data)
    return {"id": pid}


@app.get("/api/profiles")
def list_profiles():
    """Demo only: the real app logs the user in and knows their own profile."""
    return [{"id": p.id, "name": p.name} for p in system.profiles.values()]


@app.get("/api/ambulances")
def list_ambulances():
    return [{"id": a.id, "vehicle_no": a.vehicle_no, "type": a.type, "status": a.status} for a in system.ambulances.values()]


@app.get("/api/ambulances/{aid}/trip")
def ambulance_trip(aid: str):
    """The crew app's current trip, or null."""
    need(system.ambulances, aid, "ambulance")
    e = system._trip_of(aid)
    if not e:
        return None
    d = system.emergency_json(e)
    h = system.hospitals.get(e.hospital) if e.hospital else None
    d["hospital_info"] = {"name": h.name, "phone": h.phone, "pos": list(system.net.junctions[h.junction].pos)} if h else None
    return d


@app.get("/api/profiles/{pid}")
def get_profile(pid: str):
    p = need(system.profiles, pid, "profile")
    return {**p.__dict__}


@app.post("/api/sos")
def sos(body: SOSIn):
    pos = (body.lat, body.lng) if body.lat is not None and body.lng is not None else None
    try:
        e = system.sos(pos, body.profile_id, body.phone, body.language, body.source, body.booked_by)
    except ValueError as exc:
        bad(exc)
    return {"id": e.id, "code": e.code, "call": "108",
            "sms_fallback": system.sms_text(body.profile_id or "-", e.pos)}


@app.post("/api/sms")
def sms_inbound(body: SmsIn):
    try:
        e = system.sos_from_sms(body.sender, body.body)
    except ValueError as exc:
        bad(exc)
    return {"id": e.id, "code": e.code}


@app.get("/api/emergencies/{eid}")
def get_emergency(eid: str):
    return system.emergency_json(need(system.emergencies, eid, "emergency"))


@app.post("/api/emergencies/{eid}/triage")
def triage(eid: str, body: TriageIn):
    need(system.emergencies, eid, "emergency")
    try:
        e = system.triage_and_dispatch(eid, Triage(**body.model_dump()))
    except ValueError as exc:
        bad(exc)
    return system.emergency_json(e)


@app.post("/api/emergencies/{eid}/vitals")
def vitals(eid: str, body: VitalsIn):
    need(system.emergencies, eid, "emergency")
    return system.add_vitals(eid, {k: v for k, v in body.model_dump().items() if v is not None})


@app.post("/api/emergencies/{eid}/status/{status}")
def status(eid: str, status: str):
    need(system.emergencies, eid, "emergency")
    try:
        return system.emergency_json(system.set_status(eid, status))
    except ValueError as exc:
        bad(exc)


@app.post("/api/emergencies/{eid}/reroute")
def reroute(eid: str):
    e = need(system.emergencies, eid, "emergency")
    return {"changed": system.check_reroute(e)}


@app.post("/api/hospitals/{hid}/beds")
def beds(hid: str, body: BedsIn):
    need(system.hospitals, hid, "hospital")
    h = system.set_beds(hid, body.free_beds, body.waiting_s)
    return {"id": h.id, "free_beds": h.free_beds, "beds_updated": h.beds_updated}


@app.post("/api/hospitals/{hid}/{answer}/{eid}")
def hospital_answer(hid: str, answer: str, eid: str):
    need(system.hospitals, hid, "hospital")
    need(system.emergencies, eid, "emergency")
    if answer not in ("accept", "decline"):
        raise HTTPException(404)
    try:
        return system.emergency_json(system.hospital_answer(hid, eid, answer == "accept"))
    except ValueError as exc:
        bad(exc)


@app.post("/api/ambulances/{aid}/location")
def ambulance_location(aid: str, body: LocationIn):
    need(system.ambulances, aid, "ambulance")
    system.ambulance_location(aid, (body.lat, body.lng), body.heading)
    return {"ok": True}


@app.post("/api/drivers/{did}/location")
def driver_location(did: str, body: LocationIn):
    return {"alerts": system.driver_update(did, (body.lat, body.lng), body.heading, body.speed_kmph)}


@app.post("/api/alerts/{alert_id}/ack")
def ack(alert_id: int):
    system.ack_alert(alert_id)
    return {"ok": True}


@app.post("/api/reports")
def report(body: ReportIn):
    sid = body.segment
    if not sid and body.lat is not None and body.lng is not None:
        sid = system.nearest_segment((body.lat, body.lng))
    if not sid:
        raise HTTPException(400, "give a segment or a position on a road")
    try:
        system.report(sid, body.kind, body.by)
    except ValueError as exc:
        bad(exc)
    # Block both directions of the road for a physical blockage.
    a, b = sid.split(">")
    rev = f"{b}>{a}"
    if body.kind != "clear" or rev in system.traffic.blocked:
        system.report(rev, body.kind, body.by)
    return {"segment": sid, "kind": body.kind}


@app.post("/api/sim/jam/{sid:path}")
def sim_jam(sid: str, minutes: float = 15, factor: float = 0.15):
    need(system.net.segments, sid, "segment")
    system.add_jam(sid, factor, minutes)
    return {"segment": sid, "until": system.incidents[sid][1]}


@app.get("/api/track/{code}")
def track(code: str):
    for e in system.emergencies.values():
        if e.code == code and e.active:
            return system.track_json(e)
    raise HTTPException(404, "trip ended or link not valid")


# ------------------------------------------------------------- WebSockets
async def pump(ws: WebSocket, channel: str, first: dict | None = None):
    await ws.accept()
    q = system.subscribe(channel)
    try:
        if first is not None:
            await ws.send_json(first)
        while True:
            msg = await q.get()
            await ws.send_json(msg)
            if msg.get("type") == "ended" and channel.startswith("track:"):
                await ws.close()
                return
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        system.unsubscribe(channel, q)


@app.websocket("/ws/track/{code}")
async def ws_track(ws: WebSocket, code: str):
    e = next((x for x in system.emergencies.values() if x.code == code and x.active), None)
    if e is None:
        await ws.close(code=4404)
        return
    await pump(ws, f"track:{code}", {"type": "update", "trip": system.track_json(e)})


@app.websocket("/ws/dispatch")
async def ws_dispatch(ws: WebSocket):
    await pump(ws, "dispatch")


@app.websocket("/ws/hospital/{hid}")
async def ws_hospital(ws: WebSocket, hid: str):
    await pump(ws, f"hospital:{hid}")


@app.websocket("/ws/police/{junction}")
async def ws_police(ws: WebSocket, junction: str):
    await pump(ws, f"police:{junction}")


@app.websocket("/ws/driver/{did}")
async def ws_driver(ws: WebSocket, did: str):
    await pump(ws, f"driver:{did}")


@app.websocket("/ws/ambulance/{aid}")
async def ws_ambulance(ws: WebSocket, aid: str):
    await pump(ws, f"ambulance:{aid}")


# ------------------------------------------------------------ web screens
WEB = Path(__file__).resolve().parents[2] / "web"
if WEB.exists():
    app.mount("/web", StaticFiles(directory=WEB, html=True), name="web")


@app.get("/")
def root():
    return RedirectResponse("/web/")
