"""HTTP and WebSocket API. Run: uvicorn app.main:app --reload (from the server folder)."""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth as authmod
from . import store as storemod
from .auth import AuthError, Session, phone_key
from .dispatch import Triage
from .areas import MapBusy
from .system import OutsideArea, System

log = logging.getLogger("smart_ambulance")


class _HideTokens(logging.Filter):
    """WebSockets carry the sign-in token in the address; keep it out of the server logs."""
    pattern = re.compile(r"(token=)[^&\s\"']+")

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if "token=" in msg:
            record.msg, record.args = self.pattern.sub(r"\1[hidden]", msg), ()
        return True


for _name in ("uvicorn.access", "uvicorn.error"):
    logging.getLogger(_name).addFilter(_HideTokens())
SIMULATE = os.environ.get("SIMULATE", "1") == "1"
store = storemod.from_env(SIMULATE)
system = System(simulate=SIMULATE, store=store)
auth, _warnings = authmod.from_env(demo=SIMULATE, store=store)
for _w in _warnings:
    log.warning(_w)
if SIMULATE:
    # Simulated city only: demo staff accounts, password "demo". Never with real data.
    auth.seed_demo(system.hospitals.values(), system.ambulances.values(),
                   [j for j, jn in system.net.junctions.items() if jn.police_post])
    # Places loaded later, anywhere in India, get demo accounts the same way.
    system.on_new_places = lambda hs, ams, police: auth.seed_demo(hs, ams, police)
SMS_GATEWAY_KEY = os.environ.get("SMS_GATEWAY_KEY", "")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    tasks = [asyncio.create_task(system.run())]
    if system.live:
        tasks.append(asyncio.create_task(system.live.run(system.priority_segments, system.now)))
    yield
    for t in tasks:
        t.cancel()
    system.save_fleet()  # last positions and learned values


app = FastAPI(title="Smart Ambulance System", lifespan=lifespan)
# The phone apps' web build is served from another origin during development.
# Which web addresses may call the API: CORS_ORIGINS, comma-separated (blank means any).
# Sign-in uses a token header, not cookies, so "any" exposes nothing a token does not already allow.
# An entry may have one * for a part of the host name, e.g. https://*.vercel.app for Vercel's
# preview addresses.
CORS = [o.strip().rstrip("/") for o in (os.environ.get("CORS_ORIGINS") or "*").split(",") if o.strip()] or ["*"]


def _cors_regex(origins: list[str]) -> str | None:
    pats = [re.escape(o).replace(r"\*", "[a-z0-9-]+") for o in origins if "*" in o and o != "*"]
    return "^(" + "|".join(pats) + ")$" if pats else None


app.add_middleware(GZipMiddleware, minimum_size=1000)  # /api/state carries thousands of roads: about 8x smaller
app.add_middleware(CORSMiddleware, allow_origins=[o for o in CORS if "*" not in o or o == "*"],
                   allow_origin_regex=_cors_regex(CORS), allow_methods=["*"], allow_headers=["*"])


# ------------------------------------------------------------ sign-in rules
def _token(request: Request) -> str:
    h = request.headers.get("authorization", "")
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    return request.query_params.get("token", "")


def current(request: Request) -> Session:
    try:
        return auth.verify(_token(request))
    except AuthError as exc:
        raise HTTPException(exc.status, str(exc))


def role(*roles: str):
    """Dependency: the caller must be signed in with one of these roles."""
    def dep(s: Session = Depends(current)) -> Session:
        if s.role not in roles:
            raise HTTPException(403, "not allowed for this account")
        return s
    return dep


STAFF = ("dispatcher", "hospital", "police", "crew")


def deny():
    raise HTTPException(403, "not allowed for this account")


def owns_profile(s: Session, p) -> bool:
    """A patient may use their own profile, and a family member the profile that lists them."""
    return s.role == "patient" and s.scope in (phone_key(p.phone), phone_key(p.contact_phone))


def emergency_view(s: Session, e) -> dict:
    if s.role == "dispatcher":
        return system.emergency_json(e)
    if s.is_("hospital", e.hospital):
        return system.emergency_json(e, for_hospital=True)
    if s.is_("crew", e.ambulance):
        return system.emergency_json(e, for_crew=True)
    deny()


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


class LoginIn(BaseModel):
    user: str
    password: str


class RegisterIn(BaseModel):
    user: str = Field(max_length=64)
    password: str = Field(max_length=256)
    name: str = Field(max_length=120)
    role: str
    scope: str = ""
    code: str = Field("", max_length=128)


class OtpIn(BaseModel):
    phone: str


class OtpVerifyIn(BaseModel):
    phone: str
    code: str


# ---------------------------------------------------------------- sign-in
def _signed(token: str, s: Session) -> dict:
    return {"token": token, "role": s.role, "scope": s.scope, "name": s.name}


@app.get("/api/auth/config")
def auth_config():
    """What the sign-in screens should offer. demo: the simulated city with demo accounts."""
    # The default demo password is shown on the sign-in screens; one you chose is not.
    shown = auth.demo and authmod.DEMO_PASSWORD == "demo"
    return {"demo": auth.demo, "demo_password": authmod.DEMO_PASSWORD if shown else None,
            "sms_signin": auth.demo or auth.send_sms is not None,
            "signup": auth.signup_mode, "places": _places() if auth.signup_mode != "off" else None}


def _places() -> dict:
    """What a new staff account can belong to: the choices on the sign-up form."""
    return {
        "hospital": [{"id": h.id, "name": h.name} for h in system.hospitals.values()],
        "crew": [{"id": a.id, "name": f"{a.vehicle_no} ({a.type})"} for a in system.ambulances.values()],
        "police": [{"id": j, "name": jn.name or j} for j, jn in system.net.junctions.items() if jn.police_post],
    }


def _client(request: Request) -> str:
    # Behind Render's proxy the caller is the last address it added.
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[-1].strip() if fwd else (request.client.host if request.client else "")


@app.post("/api/auth/register")
def register(body: RegisterIn, request: Request):
    """Create a staff account and sign it in. Needs the sign-up code when SIGNUP_CODE is set."""
    role_ = body.role.strip()
    scope = "" if role_ == "dispatcher" else body.scope.strip()
    if role_ in ("hospital", "crew", "police") and scope not in {p["id"] for p in _places()[role_]}:
        raise HTTPException(400, f"choose which {'ambulance' if role_ == 'crew' else role_} you work at")
    try:
        return _signed(*auth.register(body.user, body.password, role_, scope, body.name, body.code, _client(request)))
    except AuthError as exc:
        raise HTTPException(exc.status, str(exc))


@app.post("/api/auth/login")
def login(body: LoginIn):
    try:
        return _signed(*auth.login(body.user.strip(), body.password))
    except AuthError as exc:
        raise HTTPException(exc.status, str(exc))


@app.post("/api/auth/otp")
def otp(body: OtpIn):
    try:
        code = auth.request_otp(body.phone)
    except AuthError as exc:
        raise HTTPException(exc.status, str(exc))
    # Demo only: no SMS gateway, so the code is shown on screen.
    return {"sent": True, "demo_code": code} if code else {"sent": True}


@app.post("/api/auth/otp/verify")
def otp_verify(body: OtpVerifyIn):
    try:
        return _signed(*auth.verify_otp(body.phone, body.code))
    except AuthError as exc:
        raise HTTPException(exc.status, str(exc))


@app.post("/api/auth/driver")
def new_driver():
    """An anonymous driver-app identity: a random id and its token, linked to nobody."""
    token, s = auth.new_driver()
    return _signed(token, s)


@app.get("/api/auth/me")
def me(s: Session = Depends(current)):
    return {"role": s.role, "scope": s.scope, "name": s.name}


# ------------------------------------------------------------------- REST
@app.get("/api/network")
def network(area: str = ""):
    """The road map is public. Without area: the first map; area=R1 etc.: a place loaded later."""
    try:
        return system.network_json(area)
    except KeyError:
        raise HTTPException(404, "no such area (it may have been unloaded: reload the page)")


@app.get("/api/areas")
def list_areas():
    """Places loaded on demand, besides the first map."""
    return {"auto": system.auto_areas, "areas": system.areas_json(), "base": system.net.name}


class PlaceIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


MAP_BUSY = ("The map service is busy, so the roads for this place could not be loaded. "
            "Try again in a minute. In an emergency call 108.")


def _ensure(pos):
    try:
        return system.ensure_area(pos)
    except MapBusy:
        raise HTTPException(503, MAP_BUSY)


@app.post("/api/areas/prepare")
def prepare_area(body: PlaceIn, _: Session = Depends(current)):
    """Load the roads around a place before the SOS is sent (the SOS screen calls this as soon
    as the phone knows where it is). Returns the area, or null when the first map covers it."""
    try:
        a = _ensure((body.lat, body.lng))
    except OutsideArea as exc:
        raise HTTPException(422, str(exc))
    return {"area": a.json() if a else None}


def _areas_param(areas: str | None) -> set[str] | None:
    if areas is None:
        return None
    return {"" if x.strip() == "base" else x.strip() for x in areas.split(",")}


@app.get("/api/state")
def state(traffic: bool = True, areas: str | None = None, s: Session = Depends(role(*STAFF))):
    """areas: which areas' traffic to send, comma-separated ("base" is the first map); default all."""
    st = system.state_json(traffic=traffic, areas=_areas_param(areas))
    if s.role == "dispatcher":
        return st
    keep = {k: st[k] for k in ("time", "speed", "traffic", "hospitals", "ambulances", "areas")}
    active = [e for e in system.emergencies.values() if e.status != "closed"]
    if s.role == "hospital":
        keep["emergencies"] = [system.emergency_json(e, for_hospital=True) for e in active if e.hospital == s.scope]
    elif s.role == "crew":
        keep["emergencies"] = [system.emergency_json(e, for_crew=True) for e in active if e.ambulance == s.scope]
    else:  # police: where ambulances are going, no patient details
        keep["emergencies"] = [system.emergency_json(e, for_police=True) for e in active if e.active]
    return keep


@app.get("/api/metrics")
def metrics(_: Session = Depends(role("dispatcher"))):
    return system.metrics_json()


@app.post("/api/profiles")
def create_profile(p: ProfileIn, s: Session = Depends(role("patient", "dispatcher"))):
    from .system import Profile
    if s.role == "patient" and s.scope not in (phone_key(p.phone), phone_key(p.contact_phone)):
        raise HTTPException(403, "the profile's phone or emergency-contact phone must be your own number")
    # Random, never reused: a stored trip must never point at somebody else's profile.
    pid = "P" + secrets.token_hex(5)
    while pid in system.profiles:
        pid = "P" + secrets.token_hex(5)
    data = p.model_dump()
    lat, lng = data.pop("lat"), data.pop("lng")
    system.add_profile(Profile(pid, home=(lat, lng) if lat is not None else None, **data))
    return {"id": pid}


@app.get("/api/profiles")
def list_profiles(s: Session = Depends(role("patient", "dispatcher"))):
    """A patient sees their own profile and those of relatives who list them as contact."""
    return [{"id": p.id, "name": p.name, "own": phone_key(p.phone) == s.scope}
            for p in system.profiles.values() if s.role == "dispatcher" or owns_profile(s, p)]


@app.get("/api/ambulances")
def list_ambulances(_: Session = Depends(role(*STAFF))):
    return [{"id": a.id, "vehicle_no": a.vehicle_no, "type": a.type, "status": a.status, "pos": list(a.pos)}
            for a in system.ambulances.values()]


@app.get("/api/ambulances/{aid}/trip")
def ambulance_trip(aid: str, s: Session = Depends(role("crew", "dispatcher"))):
    """The crew app's current trip, or null."""
    need(system.ambulances, aid, "ambulance")
    if s.role == "crew" and s.scope != aid:
        deny()
    e = system._trip_of(aid)
    if not e:
        return None
    d = system.emergency_json(e, for_crew=True)
    h = system.hospitals.get(e.hospital) if e.hospital else None
    d["hospital_info"] = {"name": h.name, "phone": h.phone, "pos": list(system.net.junctions[h.junction].pos)} if h else None
    return d


@app.get("/api/profiles/{pid}")
def get_profile(pid: str, s: Session = Depends(role("patient", "dispatcher"))):
    p = need(system.profiles, pid, "profile")
    if s.role == "patient" and not owns_profile(s, p):
        deny()
    return {**p.__dict__}


@app.delete("/api/profiles/{pid}")
def delete_profile(pid: str, s: Session = Depends(role("patient", "dispatcher"))):
    """Delete a medical profile (the user's right to erasure). Open trips keep working."""
    p = need(system.profiles, pid, "profile")
    if s.role == "patient" and phone_key(p.phone) != s.scope:
        raise HTTPException(403, "only the profile's own phone number can delete it")
    system.delete_profile(pid)
    return {"deleted": pid}


@app.post("/api/sos")
def sos(body: SOSIn, s: Session = Depends(role("patient", "dispatcher"))):
    if s.role == "patient":
        if body.profile_id:
            p = need(system.profiles, body.profile_id, "profile")
            if not owns_profile(s, p):
                deny()
        body.phone = body.phone or s.scope
    pos = (body.lat, body.lng) if body.lat is not None and body.lng is not None else None
    if pos is not None:
        try:
            _ensure(pos)
        except OutsideArea as exc:
            raise HTTPException(422, str(exc))
    try:
        e = system.sos(pos, body.profile_id, body.phone, body.language, body.source, body.booked_by)
    except MapBusy:
        raise HTTPException(503, MAP_BUSY)
    except OutsideArea as exc:  # the screens show this one differently: the phone works, the place is not covered
        raise HTTPException(422, str(exc))
    except ValueError as exc:
        bad(exc)
    return {"id": e.id, "code": e.code, "call": "108",
            "sms_fallback": system.sms_text(body.profile_id or "-", e.pos)}


@app.post("/api/sms")
def sms_inbound(body: SmsIn, request: Request, x_gateway_key: str = Header("")):
    """Called by the SMS gateway with its key, or by the dispatcher screen to test."""
    if not (SMS_GATEWAY_KEY and hmac.compare_digest(x_gateway_key.encode(), SMS_GATEWAY_KEY.encode())):
        s = current(request)
        if s.role != "dispatcher":
            deny()
    try:
        e = system.sos_from_sms(body.sender, body.body)
    except MapBusy:
        raise HTTPException(503, MAP_BUSY)
    except ValueError as exc:
        bad(exc)
    return {"id": e.id, "code": e.code}


@app.get("/api/emergencies/{eid}")
def get_emergency(eid: str, s: Session = Depends(role("dispatcher", "hospital", "crew"))):
    return emergency_view(s, need(system.emergencies, eid, "emergency"))


@app.post("/api/emergencies/{eid}/triage")
def triage(eid: str, body: TriageIn, _: Session = Depends(role("dispatcher"))):
    need(system.emergencies, eid, "emergency")
    try:
        e = system.triage_and_dispatch(eid, Triage(**body.model_dump()))
    except ValueError as exc:
        bad(exc)
    return system.emergency_json(e)


@app.post("/api/emergencies/{eid}/vitals")
def vitals(eid: str, body: VitalsIn, s: Session = Depends(role("crew", "dispatcher"))):
    e = need(system.emergencies, eid, "emergency")
    if s.role == "crew" and e.ambulance != s.scope:
        deny()
    return system.add_vitals(eid, {k: v for k, v in body.model_dump().items() if v is not None})


@app.post("/api/emergencies/{eid}/status/{status}")
def status(eid: str, status: str, s: Session = Depends(role("crew", "dispatcher"))):
    e = need(system.emergencies, eid, "emergency")
    if s.role == "crew" and e.ambulance != s.scope:
        deny()
    try:
        return system.emergency_json(system.set_status(eid, status))
    except ValueError as exc:
        bad(exc)


@app.post("/api/emergencies/{eid}/reroute")
def reroute(eid: str, _: Session = Depends(role("dispatcher"))):
    e = need(system.emergencies, eid, "emergency")
    return {"changed": system.check_reroute(e)}


@app.post("/api/hospitals/{hid}/beds")
def beds(hid: str, body: BedsIn, s: Session = Depends(role("hospital", "dispatcher"))):
    need(system.hospitals, hid, "hospital")
    if s.role == "hospital" and s.scope != hid:
        deny()
    h = system.set_beds(hid, body.free_beds, body.waiting_s)
    return {"id": h.id, "free_beds": h.free_beds, "beds_updated": h.beds_updated}


@app.post("/api/hospitals/{hid}/{answer}/{eid}")
def hospital_answer(hid: str, answer: str, eid: str, s: Session = Depends(role("hospital", "dispatcher"))):
    need(system.hospitals, hid, "hospital")
    if s.role == "hospital" and s.scope != hid:
        deny()
    need(system.emergencies, eid, "emergency")
    if answer not in ("accept", "decline"):
        raise HTTPException(404)
    try:
        return system.emergency_json(system.hospital_answer(hid, eid, answer == "accept"))
    except ValueError as exc:
        bad(exc)


@app.post("/api/ambulances/{aid}/location")
def ambulance_location(aid: str, body: LocationIn, s: Session = Depends(role("crew"))):
    """Only the signed-in crew of this ambulance can move it."""
    need(system.ambulances, aid, "ambulance")
    if s.scope != aid:
        deny()
    system.ambulance_location(aid, (body.lat, body.lng), body.heading)
    return {"ok": True}


@app.post("/api/drivers/{did}/location")
def driver_location(did: str, body: LocationIn, s: Session = Depends(role("driver"))):
    if s.scope != did:
        deny()
    return {"alerts": system.driver_update(did, (body.lat, body.lng), body.heading, body.speed_kmph)}


@app.post("/api/alerts/{alert_id}/ack")
def ack(alert_id: int, s: Session = Depends(role("driver", "police"))):
    rec = next((a for a in system.alerts if a.id == alert_id), None)
    if rec is None:
        raise HTTPException(404, "alert not found")
    if rec.receiver != s.scope or rec.kind != s.role:
        deny()
    system.ack_alert(alert_id)
    return {"ok": True}


@app.post("/api/reports")
def report(body: ReportIn, s: Session = Depends(role("dispatcher", "police", "crew"))):
    body.by = f"{s.role} {s.scope}".strip()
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
def sim_jam(sid: str, minutes: float = 15, factor: float = 0.15, _: Session = Depends(role("dispatcher"))):
    if not SIMULATE:
        raise HTTPException(404)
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
def ws_session(ws: WebSocket, allowed) -> Session | None:
    """Browsers cannot set headers on a WebSocket, so the token comes as ?token=."""
    try:
        s = auth.verify(ws.query_params.get("token", ""))
    except AuthError:
        return None
    return s if allowed(s) else None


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
    if ws_session(ws, lambda s: s.role == "dispatcher") is None:
        await ws.accept()  # accept first, so the app sees code 4401 and asks to sign in
        await ws.close(code=4401)
        return
    await pump(ws, "dispatch")


@app.websocket("/ws/hospital/{hid}")
async def ws_hospital(ws: WebSocket, hid: str):
    if ws_session(ws, lambda s: s.role == "dispatcher" or s.is_("hospital", hid)) is None:
        await ws.accept()  # accept first, so the app sees code 4401 and asks to sign in
        await ws.close(code=4401)
        return
    await pump(ws, f"hospital:{hid}")


@app.websocket("/ws/police/{junction}")
async def ws_police(ws: WebSocket, junction: str):
    if ws_session(ws, lambda s: s.role == "dispatcher" or s.is_("police", junction)) is None:
        await ws.accept()  # accept first, so the app sees code 4401 and asks to sign in
        await ws.close(code=4401)
        return
    await pump(ws, f"police:{junction}")


@app.websocket("/ws/driver/{did}")
async def ws_driver(ws: WebSocket, did: str):
    if ws_session(ws, lambda s: s.is_("driver", did)) is None:
        await ws.accept()  # accept first, so the app sees code 4401 and asks to sign in
        await ws.close(code=4401)
        return
    await pump(ws, f"driver:{did}")


@app.websocket("/ws/ambulance/{aid}")
async def ws_ambulance(ws: WebSocket, aid: str):
    if ws_session(ws, lambda s: s.role == "dispatcher" or s.is_("crew", aid)) is None:
        await ws.accept()  # accept first, so the app sees code 4401 and asks to sign in
        await ws.close(code=4401)
        return
    await pump(ws, f"ambulance:{aid}")


# ------------------------------------------------------------ web screens
WEB = Path(__file__).resolve().parents[2] / "web"
if WEB.exists():
    app.mount("/web", StaticFiles(directory=WEB, html=True), name="web")


@app.get("/")
def root():
    return RedirectResponse("/web/")
