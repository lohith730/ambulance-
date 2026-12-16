"""The record survives a restart: open trips, vitals, beds, blocked roads and learned speeds."""
import os

import pytest

from app.dispatch import Triage
from app.store import Store
from app.system import Clock, ManualClock, Profile, System
from app.traffic import slot_key

T0 = 1_765_000_000.0


PG = os.environ.get("TEST_DATABASE_URL", "")  # e.g. postgresql://postgres@127.0.0.1:5433/amb


@pytest.fixture(params=["sqlite", "postgresql"])
def db(request, tmp_path):
    """Each test runs on SQLite, and on PostgreSQL too when TEST_DATABASE_URL is set."""
    if request.param == "sqlite":
        return f"sqlite:///{tmp_path / 'test.db'}"
    if not PG:
        pytest.skip("set TEST_DATABASE_URL to also test PostgreSQL")
    import psycopg
    with psycopg.connect(PG, autocommit=True) as c:
        for t in ("profiles", "emergencies", "alerts", "reports", "hospitals", "ambulances", "usual_speeds", "meta", "accounts", "areas"):
            c.execute(f"DROP TABLE IF EXISTS {t}")
    return PG


def restart(url, clock, simulate=False):
    return System(clock=clock, seed=5, simulate=simulate, store=Store(url))


def test_open_trip_survives_restart(db):
    clock = ManualClock(T0)
    s = restart(db, clock)
    e = s.sos(s.net.junctions["J4_4"].pos, "P1", "+91-98480-00001")
    s.triage_and_dispatch(e.id, Triage(answered=True, conscious=True, breathing=True, chest_pain=True))
    s.add_vitals(e.id, {"spo2": 93, "pulse": 112})
    s.set_beds("H3", 6, 240)
    s.report("J0_0>J0_1", "block", "police J2_2")
    s.report("J1_1>J1_2", "block", "police J2_2")
    s.report("J1_1>J1_2", "clear", "police J2_2")
    amb, code, hosp = e.ambulance, e.code, e.hospital
    clock.advance(30)
    s.ambulance_location(amb, s.net.seg_poly(e.route.segments[0]).point_at(50), 90)
    s.save_fleet()
    moved_to = s.ambulances[amb].pos
    s.store.close()

    clock.advance(20)
    s2 = restart(db, clock)
    e2 = s2.emergencies[e.id]
    assert e2.code == code  # the family's tracking link keeps working
    assert e2.status == "on_the_way" and e2.ambulance == amb and e2.hospital == hosp
    assert e2.profile.name == "Ravi Kumar" and e2.priority == "critical" and e2.specialty == "cardiology"
    assert [v["spo2"] for v in e2.vitals] == [93]
    assert "Server restarted: route planned again" in e2.events[-1]["text"]
    assert e2.route and e2.route.junctions[-1] == s2.net.nearest_junction(e2.pos)
    assert s2.ambulances[amb].status == "busy" and s2.ambulances[amb].pos == moved_to
    assert s2.hospitals["H3"].free_beds == 6 and s2.hospitals["H3"].waiting_s == 240
    assert "J0_0>J0_1" in s2.traffic.blocked and "J1_1>J1_2" not in s2.traffic.blocked
    # The trip carries on and finishes normally after the restart.
    s2.set_status(e.id, "to_hospital")
    s2.set_status(e.id, "reached")
    assert s2.ambulances[amb].status == "available"
    # New emergencies continue the numbering instead of reusing E1.
    assert s2.sos(s2.net.junctions["J1_1"].pos).id == "E2"


def test_closed_trips_stay_in_the_record_but_not_on_screen(db):
    clock = ManualClock(T0)
    s = restart(db, clock)
    e = s.sos(s.net.junctions["J2_3"].pos)
    s.triage_and_dispatch(e.id, Triage(answered=False))
    s.set_status(e.id, "closed")
    s.store.close()
    s2 = restart(db, clock)
    assert e.id not in s2.emergencies
    history = s2.store.emergencies()
    assert [h["id"] for h in history] == [e.id] and history[0]["status"] == "closed"
    assert any("Trip closed" in ev["text"] for ev in history[0]["events"])
    assert s2.sos(s2.net.junctions["J2_3"].pos).id == "E2"


def test_alerts_keep_their_ids_and_acks(db):
    clock = ManualClock(T0)
    s = restart(db, clock)
    e = s.sos(s.net.junctions["J3_3"].pos)
    s.triage_and_dispatch(e.id, Triage(answered=False))
    s._send_alert(e, "J2_2", "police", "Ambulance in 90 s")
    s._send_alert(e, "Dabc", "driver", "Ambulance behind you")
    s.ack_alert(1)
    s.store.close()
    s2 = restart(db, clock)
    assert [(a.id, a.receiver, a.received is not None) for a in s2.alerts] == [(1, "J2_2", True), (2, "Dabc", False)]
    s2._send_alert(s2.emergencies[e.id], "J4_2", "police", "x")
    assert s2.alerts[-1].id == 3


def test_real_mode_learns_usual_speeds_and_keeps_them(db):
    """Without the simulation, real phones still teach the server each road's usual speed."""
    clock = ManualClock(T0)
    s = restart(db, clock, simulate=False)
    sid = "J0_0>J0_1"
    for i in range(3):
        s.traffic.add_probe(sid, f"phone{i}", 21, clock.now())
    s.tick(1)
    key = (sid, *slot_key(clock.now()))
    assert s.traffic.usual[key] == pytest.approx(21)
    s.store.close()
    s2 = restart(db, clock, simulate=False)
    assert s2.traffic.usual[key] == pytest.approx(21)
    assert s2.traffic.usual_speed(sid, clock.now()) == pytest.approx(21)


def test_profiles_are_kept_and_can_be_erased(db):
    clock = ManualClock(T0)
    s = restart(db, clock)
    s.add_profile(Profile("Pabc", "Asha", "+91-90000-00001", allergies="Sulfa", home=(17.43, 78.44)))
    s.store.close()
    s2 = restart(db, clock)
    assert s2.profiles["Pabc"].allergies == "Sulfa" and s2.profiles["Pabc"].home == (17.43, 78.44)
    s2.delete_profile("Pabc")
    s2.store.close()
    s3 = restart(db, clock)
    assert "Pabc" not in s3.profiles


def test_simulated_time_never_goes_back(db):
    s = restart(db, Clock(speed=50), simulate=True)
    s.clock.sim0 += 3600  # an hour of simulated time has passed
    t = s.now()
    s.save_fleet()
    s.store.close()
    s2 = restart(db, Clock(speed=50), simulate=True)
    assert s2.now() >= t


def test_store_rejects_unknown_database():
    with pytest.raises(ValueError):
        Store("mysql://x")


def test_profile_api_uses_random_ids_and_erasure():
    from fastapi.testclient import TestClient
    from app import main
    from tests.helpers import patient, staff
    with TestClient(main.app) as c:
        me = patient(c, "+91-90000-12345")
        r = c.post("/api/profiles", json={"name": "Me", "phone": "+91-90000-12345", "consent": True}, headers=me)
        pid = r.json()["id"]
        assert pid.startswith("P") and len(pid) == 11
        other = patient(c, "+91-90000-99999")
        assert c.delete(f"/api/profiles/{pid}", headers=other).status_code == 403
        assert c.delete(f"/api/profiles/{pid}", headers=me).json() == {"deleted": pid}
        assert c.get(f"/api/profiles/{pid}", headers=staff(c, "dispatcher")).status_code == 404


def test_postgres_reconnects_after_the_connection_drops():
    """A pooler (Supabase) or a database restart can close the connection; the next write works."""
    if not PG:
        pytest.skip("set TEST_DATABASE_URL to also test PostgreSQL")
    st = Store(PG)
    st.set_meta("probe", 1)
    st.conn.close()  # what a dropped connection looks like to the server
    st.set_meta("probe", 2)
    assert st.meta("probe") == 2


def test_postgres_tables_have_row_level_security():
    """Supabase's public web API key must not be able to read the tables."""
    if not PG:
        pytest.skip("set TEST_DATABASE_URL to also test PostgreSQL")
    st = Store(PG)
    rows = st._all("SELECT relname, relrowsecurity FROM pg_class WHERE relname IN "
                   "('profiles', 'emergencies', 'alerts', 'reports', 'hospitals', 'ambulances', 'usual_speeds', 'meta')")
    assert len(rows) == 8 and all(on for _, on in rows)


def test_storage_kind_never_shows_the_address():
    st = Store("sqlite:///:memory:")
    assert st.kind == "sqlite"
    st.url = "postgresql://postgres.abc:secret@aws-0-ap-south-1.pooler.supabase.com:5432/postgres"
    st.pg = True
    assert st.kind == "supabase"


def test_password_with_symbols_is_encoded():
    from app.store import fix_password
    url = "postgresql://postgres.abc:my@pass:w/rd#1@aws-1-eu-west-1.pooler.supabase.com:5432/postgres"
    assert fix_password(url) == ("postgresql://postgres.abc:my%40pass%3Aw%2Frd%231"
                                 "@aws-1-eu-west-1.pooler.supabase.com:5432/postgres")
    assert fix_password(fix_password(url)) == fix_password(url)  # already encoded: unchanged
    plain = "postgresql://u:secret@host:5432/db"
    assert fix_password(plain) == plain


def test_connection_error_hides_the_password():
    from app.store import hide_password
    url = "postgresql://u:abc@1723@host/db"
    msg = "failed to resolve host '1723@host'; password abc@1723 rejected"
    out = hide_password(msg, url)
    assert "1723" not in out and "abc" not in out


def test_bad_database_url_stops_with_a_clear_message(monkeypatch):
    from app import store
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:pa55@nowhere.invalid:5432/db")
    with pytest.raises(SystemExit) as e:
        store.from_env(simulate=True)
    assert "DATABASE_URL could not be used" in str(e.value) and "pa55" not in str(e.value)


def test_supabase_sql_file_matches_the_server_tables():
    from pathlib import Path
    from app.store import schema_sql
    assert (Path(__file__).parents[1] / "db" / "supabase.sql").read_text() == schema_sql()


def test_supabase_sql_runs_on_postgres():
    if not PG:
        pytest.skip("set TEST_DATABASE_URL to also test PostgreSQL")
    import psycopg
    from app.store import schema_sql
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute(schema_sql())
        c.execute(schema_sql())  # twice: safe to rerun


def test_staff_accounts_survive_restart(db):
    from app.auth import Auth
    a = Auth(b"k" * 32, None, demo=True, store=Store(db))
    a.register("asha.r", "long-enough-pw", "crew", "A1", "Asha R")
    b = Auth(b"k" * 32, None, demo=True, store=Store(db))
    b.load()
    assert b.accounts["asha.r"]["scope"] == "A1"
    token, s = b.login("asha.r", "long-enough-pw")
    assert s.role == "crew" and s.name == "Asha R"


def test_loaded_areas_are_kept(db):
    from app import areas
    db = Store(db)
    blob = areas.pack({"center": [28.6, 77.2], "bbox": [1, 2, 3, 4], "osm": {"elements": []}})
    db.save_area("R1", "Testpur", blob, 1.0)
    db.save_area("R2", "Other", blob, 2.0)
    db.delete_area("R2")
    (row,) = db.areas()
    assert row[:2] == ("R1", "Testpur") and areas.unpack(row[2])["center"] == [28.6, 77.2]
