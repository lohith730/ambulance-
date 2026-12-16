"""Sign-in and access rules: each account sees and changes only what its role allows."""
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import auth as authmod
from app import main
from app.auth import Auth, AuthError, Session
from tests.helpers import driver, patient, staff

P1_PHONE, P1_CONTACT, P2_PHONE = "+91-98480-00001", "+91-98480-00002", "+91-98480-00011"


@pytest.fixture(scope="module")
def c():
    with TestClient(main.app) as client:
        yield client


def make_auth(demo=True):
    a = Auth(b"k" * 32, None, demo=demo)
    t = [1_000_000.0]
    a.now = lambda: t[0]
    return a, t


# ------------------------------------------------------------------ unit
def test_tokens_are_signed_and_expire():
    a, t = make_auth()
    tok = a.issue(Session("crew", "A1", "Crew"))
    assert a.verify(tok) == Session("crew", "A1", "Crew")
    payload, sig = tok.split(".")
    forged = authmod._b64(authmod._unb64(payload).replace(b'"A1"', b'"A2"'))
    for bad in (f"{forged}.{sig}", tok[:-2] + "xx", "garbage", "", "a.b"):
        with pytest.raises(AuthError):
            a.verify(bad)
    other = Auth(b"z" * 32, None)
    with pytest.raises(AuthError):
        other.verify(tok)
    t[0] += 13 * 3600
    with pytest.raises(AuthError, match="expired"):
        a.verify(tok)


def test_passwords_are_hashed_and_wrong_ones_lock_out():
    a, t = make_auth()
    a.add_account("h1", "correct horse", "hospital", "H1", persist=False)
    assert "correct horse" not in str(a.accounts)
    assert a.accounts["h1"]["hash"].startswith("pbkdf2_sha512$")
    tok, s = a.login("h1", "correct horse")
    assert s == Session("hospital", "H1", "h1")
    for _ in range(authmod.LOGIN_FAILS_ALLOWED):
        with pytest.raises(AuthError) as e:
            a.login("h1", "wrong")
        assert e.value.status == 401
    with pytest.raises(AuthError) as e:
        a.login("h1", "correct horse")  # locked even with the right password
    assert e.value.status == 429
    t[0] += authmod.LOCK_S + 1
    a.login("h1", "correct horse")


def test_accounts_need_a_scope():
    a, _ = make_auth()
    with pytest.raises(ValueError):
        a.add_account("x", "pw", "crew", "", persist=False)
    with pytest.raises(ValueError):
        a.add_account("x", "pw", "patient", "1", persist=False)


def test_accounts_file_round_trip(tmp_path):
    f = tmp_path / "accounts.json"
    a = Auth(b"k" * 32, f)
    a.add_account("crew7", "long password here", "crew", "A3")
    assert oct(f.stat().st_mode & 0o777) == "0o600"
    b = Auth(b"k" * 32, f)
    b.load()
    assert b.login("crew7", "long password here")[1].scope == "A3"


def test_otp_rules():
    a, t = make_auth()
    with pytest.raises(AuthError):
        a.request_otp("12345")
    code = a.request_otp(P1_PHONE)
    with pytest.raises(AuthError, match="wrong code"):
        a.verify_otp(P1_PHONE, "000000" if code != "000000" else "111111")
    _, s = a.verify_otp("9848000001", code)  # same number written differently
    assert s == Session("patient", "9848000001", "9848000001")
    with pytest.raises(AuthError):
        a.verify_otp(P1_PHONE, code)  # used once only
    code = a.request_otp(P1_PHONE)
    t[0] += authmod.OTP_TTL_S + 1
    with pytest.raises(AuthError, match="expired"):
        a.verify_otp(P1_PHONE, code)
    with pytest.raises(AuthError) as e:
        a.request_otp(P1_PHONE)  # third request in 10 minutes is the limit
        a.request_otp(P1_PHONE)
    assert e.value.status == 429


def test_otp_guessing_is_limited():
    a, _ = make_auth()
    code = a.request_otp(P2_PHONE)
    wrong = "123456" if code != "123456" else "654321"
    for _ in range(authmod.OTP_MAX_TRIES):
        with pytest.raises(AuthError):
            a.verify_otp(P2_PHONE, wrong)
    with pytest.raises(AuthError):
        a.verify_otp(P2_PHONE, code)


def test_real_mode_needs_secret_and_sms_gateway(monkeypatch):
    monkeypatch.delenv("AUTH_SECRET", raising=False)
    with pytest.raises(RuntimeError):
        authmod.from_env(demo=False)
    a, _ = make_auth(demo=False)
    with pytest.raises(AuthError) as e:
        a.request_otp(P1_PHONE)
    assert e.value.status == 503
    sent = []
    a.send_sms = lambda phone, text: sent.append((phone, text))
    assert a.request_otp(P1_PHONE) is None  # never shown on screen outside the demo
    assert sent and sent[0][0] == P1_PHONE


# ------------------------------------------------------------------- API
def test_private_endpoints_need_sign_in(c):
    assert c.get("/api/network").status_code == 200
    for path in ("/api/state", "/api/metrics", "/api/profiles", "/api/ambulances", "/api/profiles/P1"):
        assert c.get(path).status_code == 401, path
    assert c.post("/api/sos", json={"lat": 17.42, "lng": 78.44}).status_code == 401
    assert c.post("/api/ambulances/A1/location", json={"lat": 17.42, "lng": 78.44}).status_code == 401
    assert c.get("/api/state", headers={"Authorization": "Bearer nonsense"}).status_code == 401
    assert c.post("/api/auth/login", json={"user": "dispatcher", "password": "nope"}).status_code == 401
    assert c.get("/api/auth/config").json()["demo"] is True


def test_patient_sees_only_own_and_family_profiles(c):
    me = patient(c, P1_PHONE)
    assert [p["id"] for p in c.get("/api/profiles", headers=me).json()] == ["P1"]
    assert c.get("/api/profiles/P1", headers=me).status_code == 200
    assert c.get("/api/profiles/P2", headers=me).status_code == 403
    relative = patient(c, P1_CONTACT)  # listed as P1's emergency contact
    assert [p["id"] for p in c.get("/api/profiles", headers=relative).json()] == ["P1"]
    assert c.post("/api/sos", json={"profile_id": "P2", "source": "family"}, headers=relative).status_code == 403
    r = c.post("/api/sos", json={"profile_id": "P1", "source": "family"}, headers=relative)
    assert r.status_code == 200
    assert c.get("/api/state", headers=me).status_code == 403  # patients do not see the city
    # A new profile must carry the patient's own number.
    assert c.post("/api/profiles", json={"name": "X", "phone": "+91-90000-00000"}, headers=me).status_code == 403
    assert c.post("/api/profiles", json={"name": "Mother", "phone": "+91-90000-00000",
                                         "contact_phone": P1_PHONE}, headers=me).status_code == 200


def test_full_trip_with_each_role_limited(c):
    me = patient(c, P2_PHONE)
    r = c.post("/api/sos", json={"lat": 17.425, "lng": 78.445, "profile_id": "P2"}, headers=me).json()
    eid = r["id"]
    track = c.get(f"/api/track/{r['code']}").json()
    assert "caller_phone" not in track and "profile" not in track
    assert c.get(f"/api/emergencies/{eid}", headers=me).status_code == 403

    d = staff(c, "dispatcher")
    e = c.post(f"/api/emergencies/{eid}/triage", json={"answered": False}, headers=d).json()
    aid, hid = e["ambulance"]["id"], e["hospital"]
    other_amb = next(a for a in ("A1", "A2", "A3", "A4") if a != aid)

    crew = staff(c, f"crew-{aid}")
    trip = c.get(f"/api/ambulances/{aid}/trip", headers=crew).json()
    assert trip["id"] == eid and trip["caller_phone"]
    assert "ranking" not in trip and "code" not in trip
    assert c.get(f"/api/ambulances/{other_amb}/trip", headers=crew).status_code == 403
    pos = {"lat": e["ambulance"]["pos"][0], "lng": e["ambulance"]["pos"][1]}
    assert c.post(f"/api/ambulances/{aid}/location", json=pos, headers=crew).status_code == 200
    assert c.post(f"/api/ambulances/{other_amb}/location", json=pos, headers=crew).status_code == 403
    assert c.post(f"/api/ambulances/{aid}/location", json=pos, headers=d).status_code == 403  # only the crew's phone
    assert c.post(f"/api/emergencies/{eid}/vitals", json={"spo2": 96}, headers=crew).status_code == 200
    other_crew = staff(c, f"crew-{other_amb}")
    assert c.post(f"/api/emergencies/{eid}/vitals", json={"spo2": 50}, headers=other_crew).status_code == 403
    assert c.post(f"/api/emergencies/{eid}/triage", json={"answered": False}, headers=crew).status_code == 403
    st = c.get("/api/state", headers=crew).json()
    assert [x["id"] for x in st["emergencies"]] == [eid]
    assert "cars" not in st and "profiles" not in st

    hosp = staff(c, f"hospital-{hid}")
    other_h = next(h for h in ("H1", "H2", "H3") if h != hid)
    hv = c.get(f"/api/emergencies/{eid}", headers=hosp).json()
    assert hv["vitals"] and "caller_phone" not in hv
    assert c.get(f"/api/emergencies/{eid}", headers=staff(c, f"hospital-{other_h}")).status_code == 403
    assert c.post(f"/api/hospitals/{other_h}/beds", json={"free_beds": 9}, headers=hosp).status_code == 403
    assert c.post(f"/api/hospitals/{hid}/beds", json={"free_beds": 4}, headers=hosp).status_code == 200

    police_j = next(j["id"] for j in c.get("/api/network").json()["junctions"] if j["police"])
    pol = staff(c, f"police-{police_j}")
    pst = c.get("/api/state", headers=pol).json()
    assert pst["emergencies"]
    for x in pst["emergencies"]:
        assert not {"vitals", "profile", "caller_phone", "triage"} & set(x)
    assert c.post(f"/api/hospitals/{hid}/beds", json={"free_beds": 1}, headers=pol).status_code == 403
    assert c.get("/api/metrics", headers=pol).status_code == 403


def test_reports_record_who_sent_them(c):
    pol_j = next(j["id"] for j in c.get("/api/network").json()["junctions"] if j["police"])
    pol = staff(c, f"police-{pol_j}")
    q = main.system.subscribe("dispatch")
    try:
        r = c.post("/api/reports", json={"segment": "J0_0>J0_1", "kind": "block", "by": "someone else"}, headers=pol)
        assert r.status_code == 200
        msgs = []
        while not q.empty():
            msgs.append(q.get_nowait())
        assert {m["by"] for m in msgs if m["type"] == "report"} == {f"police {pol_j}"}
    finally:
        main.system.unsubscribe("dispatch", q)
    c.post("/api/reports", json={"segment": "J0_0>J0_1", "kind": "clear"}, headers=pol)
    _, drv = driver(c)
    assert c.post("/api/reports", json={"segment": "J0_0>J0_1", "kind": "block"}, headers=drv).status_code == 403


def test_drivers_are_anonymous_and_cannot_pose_as_others(c):
    did, me = driver(c)
    other, _ = driver(c)
    assert did != other and did.startswith("D")
    body = {"lat": 17.43, "lng": 78.44, "heading": 90, "speed_kmph": 30}
    assert c.post(f"/api/drivers/{did}/location", json=body, headers=me).status_code == 200
    assert c.post(f"/api/drivers/{other}/location", json=body, headers=me).status_code == 403
    assert c.get("/api/state", headers=me).status_code == 403
    rec = next((a for a in main.system.alerts if a.kind == "police"), None)
    if rec:
        assert c.post(f"/api/alerts/{rec.id}/ack", headers=me).status_code == 403


def test_sms_needs_gateway_key_or_dispatcher(c, monkeypatch):
    body = {"sender": P1_PHONE, "body": "SOS P1 17.42500,78.44500"}
    assert c.post("/api/sms", json=body).status_code == 401
    monkeypatch.setattr(main, "SMS_GATEWAY_KEY", "gw-secret-123")
    assert c.post("/api/sms", json=body, headers={"X-Gateway-Key": "wrong"}).status_code == 401
    assert c.post("/api/sms", json=body, headers={"X-Gateway-Key": "gw-secret-123"}).status_code == 200
    assert c.post("/api/sms", json=body, headers=staff(c, "dispatcher")).status_code == 200


def test_websockets_need_the_right_token(c):
    def refused(path):
        with pytest.raises(WebSocketDisconnect) as e:
            with c.websocket_connect(path) as ws:
                ws.receive_json()
        return e.value.code == 4401

    d = staff(c, "dispatcher")["Authorization"][7:]
    crew = staff(c, "crew-A1")["Authorization"][7:]
    assert refused("/ws/dispatch")
    assert refused(f"/ws/dispatch?token={crew}")
    assert refused(f"/ws/ambulance/A2?token={crew}")
    assert refused(f"/ws/hospital/H1?token={crew}")
    did, drv = driver(c)
    assert refused(f"/ws/driver/Dsomeoneelse?token={drv['Authorization'][7:]}")
    with c.websocket_connect(f"/ws/dispatch?token={d}") as ws:
        assert ws.receive_json()["type"]
    with c.websocket_connect(f"/ws/ambulance/A1?token={crew}"):
        pass


def test_tokens_are_hidden_in_server_logs():
    import logging
    rec = logging.LogRecord("uvicorn.error", logging.INFO, "", 0,
                            '%s - "WebSocket %s" [accepted]', ("127.0.0.1:5", "/ws/dispatch?token=abc.def-ghi"), None)
    for f in logging.getLogger("uvicorn.error").filters:
        f.filter(rec)
    assert "abc.def" not in rec.getMessage() and "token=[hidden]" in rec.getMessage()


def test_state_is_compressed_and_can_leave_out_traffic(c):
    d = staff(c, "dispatcher")
    full = c.get("/api/state", headers={**d, "Accept-Encoding": "gzip"})
    assert full.headers.get("content-encoding") == "gzip" and full.json()["traffic"]
    light = c.get("/api/state?traffic=0", headers=d).json()
    assert light["traffic"] == {} and "hospitals" in light


def test_signup_rules():
    a, _ = make_auth(demo=True)
    assert a.signup_mode == "open"
    with pytest.raises(AuthError, match="user name"):
        a.register("A", "long-enough-pw", "dispatcher", "", "Asha")
    with pytest.raises(AuthError, match="8 characters"):
        a.register("asha", "short", "dispatcher", "", "Asha")
    with pytest.raises(AuthError, match="harder"):
        a.register("asha", "password", "dispatcher", "", "Asha")
    token, s = a.register("Asha.R", "long-enough-pw", "dispatcher", "", "  Asha   R ")
    assert s.name == "Asha R" and a.verify(token).role == "dispatcher"
    with pytest.raises(AuthError, match="taken"):
        a.register("asha.r", "long-enough-pw", "dispatcher", "", "Asha")
    assert a.login("asha.r", "long-enough-pw")[1].role == "dispatcher"
    for i in range(10):  # right or wrong, every try counts
        try:
            a.register(f"user{i}", "x" if i % 2 else "long-enough-pw", "dispatcher", "", "Someone", source="1.2.3.4")
        except AuthError:
            pass
    with pytest.raises(AuthError) as e:
        a.register("user99", "long-enough-pw", "dispatcher", "", "Someone", source="1.2.3.4")
    assert e.value.status == 429


def test_signup_needs_the_code_when_one_is_set():
    real, _ = make_auth(demo=False)
    assert real.signup_mode == "off"
    with pytest.raises(AuthError) as e:
        real.register("asha", "long-enough-pw", "dispatcher", "", "Asha")
    assert e.value.status == 403
    real.signup_code = "ward-7-2026"
    with pytest.raises(AuthError, match="sign-up code"):
        real.register("asha", "long-enough-pw", "dispatcher", "", "Asha", code="nope")
    assert real.register("asha", "long-enough-pw", "dispatcher", "", "Asha", code=" ward-7-2026 ")[1].role == "dispatcher"


def test_register_endpoint(c, monkeypatch, tmp_path):
    monkeypatch.setattr(main.auth, "accounts_file", tmp_path / "accounts.json")
    monkeypatch.setattr(main.auth, "store", None)
    cfg = c.get("/api/auth/config").json()
    assert cfg["signup"] == "open" and cfg["places"]["hospital"]
    hid = cfg["places"]["hospital"][0]["id"]
    bad = c.post("/api/auth/register", json={"user": "nurse.k", "password": "long-enough-pw", "name": "K", "role": "hospital", "scope": "nowhere"})
    assert bad.status_code == 400
    r = c.post("/api/auth/register", json={"user": "nurse.k", "password": "long-enough-pw", "name": "Nurse K", "role": "hospital", "scope": hid})
    assert r.status_code == 200, r.text
    me = {"Authorization": f"Bearer {r.json()['token']}"}
    assert c.get("/api/auth/me", headers=me).json() == {"role": "hospital", "scope": hid, "name": "Nurse K"}
    assert c.post("/api/auth/login", json={"user": "nurse.k", "password": "long-enough-pw"}).status_code == 200
    main.auth.accounts.pop("nurse.k", None)


def test_sos_from_outside_the_test_area_says_so(c):
    me = patient(c, "+91-98480-00031")
    r = c.post("/api/sos", json={"lat": 28.6139, "lng": 77.2090}, headers=me)  # New Delhi
    assert r.status_code == 422 and "outside the test area" in r.json()["detail"]
    assert c.post("/api/sos", json={}, headers=me).status_code == 400  # no place at all


def test_cors_wildcard_matches_one_host_label_only():
    import re

    from app.main import _cors_regex
    r = _cors_regex(["https://*.vercel.app", "https://exact.example"])
    assert re.match(r, "https://server-mu-two-90.vercel.app")
    assert not re.match(r, "https://x.vercel.app.evil.com")
    assert not re.match(r, "https://evil.com/.vercel.app")
    assert _cors_regex(["*"]) is None and _cors_regex(["https://a.com"]) is None
