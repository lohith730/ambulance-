"""Keeps the record on disk, so a server restart loses nothing.

What is kept: medical profiles, every emergency with its events, triage, vitals and times,
alerts (driver ids are anonymous), road reports, hospital beds, ambulance positions and status,
the learned usual speed of each road by weekday and 15-minute slot, and the ambulance time factor.
What is not kept: raw positions of driver-app phones (privacy) and simulated cars.

DATABASE_URL picks the database:
  sqlite:///data/ambulance.db        (default for real use; a file next to the server)
  postgresql://user:pass@host/db     (needs:  pip install "psycopg[binary]")
                                     Supabase works the same way: use its "Session pooler"
                                     connection string (Project > Connect).

Both use the same tables and SQL. Writes are small and happen when something changes.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS profiles (
        id TEXT PRIMARY KEY,
        phone_key TEXT NOT NULL,
        contact_key TEXT NOT NULL,
        data TEXT NOT NULL,
        updated DOUBLE PRECISION NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS profiles_phone ON profiles (phone_key)",
    """CREATE TABLE IF NOT EXISTS emergencies (
        id TEXT PRIMARY KEY,
        num INTEGER NOT NULL,
        status TEXT NOT NULL,
        created DOUBLE PRECISION NOT NULL,
        data TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS emergencies_status ON emergencies (status)",
    """CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY,
        emergency TEXT NOT NULL,
        receiver TEXT NOT NULL,
        kind TEXT NOT NULL,
        sent DOUBLE PRECISION NOT NULL,
        received DOUBLE PRECISION,
        message TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS reports (
        seq INTEGER PRIMARY KEY,
        segment TEXT NOT NULL,
        kind TEXT NOT NULL,
        by_whom TEXT NOT NULL,
        t DOUBLE PRECISION NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS reports_segment ON reports (segment, seq)",
    """CREATE TABLE IF NOT EXISTS hospitals (
        id TEXT PRIMARY KEY,
        free_beds INTEGER NOT NULL,
        waiting_s DOUBLE PRECISION NOT NULL,
        beds_updated DOUBLE PRECISION NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS ambulances (
        id TEXT PRIMARY KEY,
        lat DOUBLE PRECISION NOT NULL,
        lng DOUBLE PRECISION NOT NULL,
        heading DOUBLE PRECISION NOT NULL,
        status TEXT NOT NULL,
        last_update DOUBLE PRECISION NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS usual_speeds (
        segment TEXT NOT NULL,
        weekday INTEGER NOT NULL,
        slot INTEGER NOT NULL,
        kmph DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (segment, weekday, slot))""",
    """CREATE TABLE IF NOT EXISTS accounts (
        username TEXT PRIMARY KEY,
        role TEXT NOT NULL,
        scope TEXT NOT NULL,
        name TEXT NOT NULL,
        hash TEXT NOT NULL,
        created DOUBLE PRECISION NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS areas (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        data TEXT NOT NULL,
        created DOUBLE PRECISION NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS meta (
        k TEXT PRIMARY KEY,
        v TEXT NOT NULL)""",
]


class Store:
    def __init__(self, url: str):
        self.url = url
        self.lock = threading.Lock()  # API requests run on several threads
        if url.startswith("sqlite:///"):
            import sqlite3
            path = url[len("sqlite:///"):]
            if path != ":memory:":
                p = Path(path)
                if not p.is_absolute():
                    p = SERVER_DIR / p
                p.parent.mkdir(parents=True, exist_ok=True)
                path = str(p)
            self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.pg = False
        elif url.startswith(("postgresql://", "postgres://")):
            try:
                import psycopg
            except ImportError as exc:
                raise RuntimeError('PostgreSQL needs psycopg: pip install "psycopg[binary]"') from exc
            self._psycopg = psycopg
            self.pg = True
            self.conn = self._pg_connect()
        else:
            raise ValueError("DATABASE_URL must start with sqlite:/// or postgresql://")
        for stmt in SCHEMA:
            self._exec(stmt)
        if self.pg:
            self._lock_tables()
        self._report_seq = int(self._all("SELECT MAX(seq) FROM reports")[0][0] or 0)

    @property
    def kind(self) -> str:
        """What the record is kept in, for the status screen (never the address or password)."""
        if not self.pg:
            return "sqlite"
        return "supabase" if "supabase." in self.url else "postgresql"

    # ---- PostgreSQL / Supabase ---------------------------------------------------------
    def _pg_connect(self):
        url = fix_password(self.url)
        if "supabase." in url and "sslmode=" not in url:
            url += ("&" if "?" in url else "?") + "sslmode=require"
        # prepare_threshold=None: Supabase's transaction pooler (port 6543) cannot keep prepared
        # statements. Keepalives stop an idle connection being dropped silently.
        return self._psycopg.connect(url, autocommit=True, prepare_threshold=None, connect_timeout=15,
                                     keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=3)

    def _run(self, fn):
        """Run fn(conn). If a PostgreSQL connection was lost (the database restarted, a pooler or
        the network closed it), connect again and retry once. Every write here can be repeated."""
        with self.lock:
            if not self.pg:
                return fn(self.conn)
            try:
                return fn(self.conn)
            except (self._psycopg.OperationalError, self._psycopg.InterfaceError):
                try:
                    self.conn.close()
                except Exception:
                    pass
                self.conn = self._pg_connect()
                return fn(self.conn)

    def _lock_tables(self) -> None:
        """Supabase publishes tables in the public schema through its web API, where its public
        key could read them. Row level security with no rules closes that door; this server
        connects as the tables' owner, which is not affected."""
        for stmt in SCHEMA:
            if stmt.startswith("CREATE TABLE"):
                table = stmt.split("EXISTS", 1)[1].split("(", 1)[0].strip()
                try:
                    self._exec(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
                except Exception as exc:  # not the owner: say so, but keep working
                    print(f"store: could not turn on row level security for {table}: {exc}")

    # ---- low level -------------------------------------------------------------
    def _sql(self, q: str) -> str:
        return q.replace("?", "%s") if self.pg else q

    def _exec(self, q: str, args: tuple = ()) -> None:
        self._run(lambda c: c.execute(self._sql(q), args))

    def _many(self, q: str, rows: list[tuple]) -> None:
        if not rows:
            return
        if self.pg:
            def go(c):
                with c.cursor() as cur:
                    cur.executemany(self._sql(q), rows)
            self._run(go)
            return
        with self.lock:
            self.conn.execute("BEGIN")
            try:
                self.conn.executemany(q, rows)
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    def _all(self, q: str, args: tuple = ()) -> list[tuple]:
        return self._run(lambda c: list(c.execute(self._sql(q), args).fetchall()))

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    # ---- profiles ------------------------------------------------------------------
    def save_profile(self, p: dict, phone_key: str, contact_key: str, t: float) -> None:
        self._exec("INSERT INTO profiles (id, phone_key, contact_key, data, updated) VALUES (?, ?, ?, ?, ?) "
                   "ON CONFLICT (id) DO UPDATE SET phone_key = excluded.phone_key, contact_key = excluded.contact_key, "
                   "data = excluded.data, updated = excluded.updated",
                   (p["id"], phone_key, contact_key, json.dumps(p), t))

    def delete_profile(self, pid: str) -> None:
        self._exec("DELETE FROM profiles WHERE id = ?", (pid,))

    def profiles(self) -> list[dict]:
        return [json.loads(r[0]) for r in self._all("SELECT data FROM profiles ORDER BY id")]

    # ---- emergencies -----------------------------------------------------------------
    def save_emergency(self, rec: dict) -> None:
        num = int("".join(c for c in rec["id"] if c.isdigit()) or 0)
        self._exec("INSERT INTO emergencies (id, num, status, created, data) VALUES (?, ?, ?, ?, ?) "
                   "ON CONFLICT (id) DO UPDATE SET status = excluded.status, data = excluded.data",
                   (rec["id"], num, rec["status"], rec["created"], json.dumps(rec)))

    def emergencies(self, open_only: bool = False) -> list[dict]:
        """open_only: trips not yet closed by the dispatcher (they still show on the screens)."""
        q = "SELECT data FROM emergencies"
        if open_only:
            q += " WHERE status <> 'closed'"
        return [json.loads(r[0]) for r in self._all(q + " ORDER BY num")]

    def last_emergency_number(self) -> int:
        r = self._all("SELECT MAX(num) FROM emergencies")
        return int(r[0][0] or 0)

    # ---- alerts ----------------------------------------------------------------------
    def save_alert(self, a) -> None:
        self._exec("INSERT INTO alerts (id, emergency, receiver, kind, sent, received, message) VALUES (?, ?, ?, ?, ?, ?, ?) "
                   "ON CONFLICT (id) DO UPDATE SET received = excluded.received",
                   (a.id, a.emergency, a.receiver, a.kind, a.sent, a.received, a.message))

    def alerts(self) -> list[tuple]:
        return self._all("SELECT id, emergency, receiver, kind, sent, received, message FROM alerts ORDER BY id")

    # ---- roads -----------------------------------------------------------------------
    def save_report(self, sid: str, kind: str, by: str, t: float) -> None:
        # One server writes reports, so a counter orders them, even two in the same second.
        with self.lock:
            self._report_seq += 1
            seq = self._report_seq
        self._exec("INSERT INTO reports (seq, segment, kind, by_whom, t) VALUES (?, ?, ?, ?, ?) "
                   "ON CONFLICT (seq) DO NOTHING", (seq, sid, kind, by, t))

    def blocked_segments(self) -> set[str]:
        """Roads whose latest report is a blockage (not yet cleared)."""
        rows = self._all("SELECT r.segment, r.kind FROM reports r JOIN "
                         "(SELECT segment, MAX(seq) AS seq FROM reports GROUP BY segment) last "
                         "ON r.seq = last.seq")
        return {sid for sid, kind in rows if kind != "clear"}

    def save_usual(self, rows: list[tuple[str, int, int, float]]) -> None:
        self._many("INSERT INTO usual_speeds (segment, weekday, slot, kmph) VALUES (?, ?, ?, ?) "
                   "ON CONFLICT (segment, weekday, slot) DO UPDATE SET kmph = excluded.kmph", rows)

    def usual(self) -> list[tuple[str, int, int, float]]:
        return self._all("SELECT segment, weekday, slot, kmph FROM usual_speeds")

    # ---- fleet -----------------------------------------------------------------------
    def save_hospital(self, h) -> None:
        self._exec("INSERT INTO hospitals (id, free_beds, waiting_s, beds_updated) VALUES (?, ?, ?, ?) "
                   "ON CONFLICT (id) DO UPDATE SET free_beds = excluded.free_beds, waiting_s = excluded.waiting_s, "
                   "beds_updated = excluded.beds_updated", (h.id, h.free_beds, h.waiting_s, h.beds_updated))

    def hospitals(self) -> dict[str, tuple[int, float, float]]:
        return {r[0]: (int(r[1]), float(r[2]), float(r[3]))
                for r in self._all("SELECT id, free_beds, waiting_s, beds_updated FROM hospitals")}

    def save_ambulances(self, ambs) -> None:
        self._many("INSERT INTO ambulances (id, lat, lng, heading, status, last_update) VALUES (?, ?, ?, ?, ?, ?) "
                   "ON CONFLICT (id) DO UPDATE SET lat = excluded.lat, lng = excluded.lng, heading = excluded.heading, "
                   "status = excluded.status, last_update = excluded.last_update",
                   [(a.id, a.pos[0], a.pos[1], a.heading, a.status, a.last_update) for a in ambs])

    def ambulances(self) -> dict[str, tuple]:
        return {r[0]: r[1:] for r in self._all("SELECT id, lat, lng, heading, status, last_update FROM ambulances")}

    # ---- staff accounts (password hashes only) -------------------------------------------
    def save_account(self, user: str, acc: dict, t: float) -> None:
        self._exec("INSERT INTO accounts (username, role, scope, name, hash, created) VALUES (?, ?, ?, ?, ?, ?) "
                   "ON CONFLICT (username) DO UPDATE SET role = excluded.role, scope = excluded.scope, "
                   "name = excluded.name, hash = excluded.hash",
                   (user, acc["role"], acc["scope"], acc["name"], acc["hash"], t))

    def delete_account(self, user: str) -> None:
        self._exec("DELETE FROM accounts WHERE username = ?", (user,))

    def accounts(self) -> dict[str, dict]:
        return {r[0]: {"role": r[1], "scope": r[2], "name": r[3], "hash": r[4], "demo": False}
                for r in self._all("SELECT username, role, scope, name, hash FROM accounts")}

    # ---- road maps loaded on demand (compressed OpenStreetMap data) ------------------------
    def save_area(self, aid: str, name: str, data: str, t: float) -> None:
        self._exec("INSERT INTO areas (id, name, data, created) VALUES (?, ?, ?, ?) "
                   "ON CONFLICT (id) DO UPDATE SET name = excluded.name, data = excluded.data", (aid, name, data, t))

    def delete_area(self, aid: str) -> None:
        self._exec("DELETE FROM areas WHERE id = ?", (aid,))

    def areas(self) -> list[tuple[str, str, str, float]]:
        return self._all("SELECT id, name, data, created FROM areas ORDER BY created")

    # ---- small values -------------------------------------------------------------------
    def set_meta(self, k: str, v) -> None:
        self._exec("INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT (k) DO UPDATE SET v = excluded.v", (k, json.dumps(v)))

    def meta(self, k: str, default=None):
        r = self._all("SELECT v FROM meta WHERE k = ?", (k,))
        return json.loads(r[0][0]) if r else default


def fix_password(url: str) -> str:
    """Let a password contain symbols such as @ : / # %. In a URL they must be percent-encoded;
    people paste them as they are. The host comes after the LAST @, so split there and encode the
    user name and password. An already-encoded password stays the same."""
    from urllib.parse import quote, unquote
    scheme, sep, rest = url.partition("://")
    if not sep or "@" not in rest:
        return url
    userinfo, _, hostpart = rest.rpartition("@")
    user, colon, password = userinfo.partition(":")
    enc = lambda x: quote(unquote(x), safe="")
    return f"{scheme}://{enc(user)}{colon}{enc(password)}@{hostpart}"


def hide_password(text: str, url: str) -> str:
    """An error message with the password, or any piece of it, replaced by ***."""
    from urllib.parse import unquote
    userinfo = url.partition("://")[2].rpartition("@")[0]
    password = userinfo.partition(":")[2]
    for secret in {password, unquote(password)}:
        if secret:
            text = text.replace(secret, "***")
            for piece in secret.split("@"):  # a host misread from inside the password
                if len(piece) >= 3:
                    text = text.replace(piece, "***")
    return text


def from_env(simulate: bool) -> Store | None:
    """Real use keeps a database by default. The simulated demo starts fresh each time unless
    DATABASE_URL is set."""
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        if simulate:
            return None
        url = "sqlite:///data/ambulance.db"
    try:
        return Store(url)
    except Exception as exc:
        # Say what is wrong without printing the password into the server log.
        raise SystemExit(f"DATABASE_URL could not be used: {hide_password(str(exc), url)}. "
                         "Check the address and password (Supabase: use the Session pooler string).") from None


def schema_sql() -> str:
    """The tables as one SQL script, for pasting into Supabase's SQL editor. The server also makes
    them by itself on first start, so this is only needed to look at or set up the tables by hand."""
    out = ["-- Smart Ambulance: the tables the server uses (made by app/store.py).",
           "-- Generated by:  python -m app.store sql > db/supabase.sql",
           "-- Safe to run more than once. Paste into Supabase > SQL Editor > Run.", ""]
    for stmt in SCHEMA:
        out.append(" ".join(stmt.split()) + ";")
    out += ["", "-- No rules: Supabase's public API key cannot read these tables; the server owns them."]
    for stmt in SCHEMA:
        if stmt.startswith("CREATE TABLE"):
            table = stmt.split("EXISTS", 1)[1].split("(", 1)[0].strip()
            out.append(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["sql"]:
        print(schema_sql(), end="")
    else:
        print("usage: python -m app.store sql")
