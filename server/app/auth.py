"""Sign-in and access rules.

Who signs in, and how:

* Staff (dispatcher, hospital, police, ambulance crew) sign in with a user name and password.
  Each account has a role and a scope: the hospital, police junction or ambulance it belongs to.
  A crew account is tied to one ambulance, so only that ambulance's crew can send its position,
  change its trip status or add vitals: this is the "ambulance verification" of the design.
* Patients and family sign in with their phone number and a one-time code sent by SMS.
  They see and use only profiles whose own phone or emergency-contact phone is theirs.
* Driver-app users stay anonymous. The app gets a random driver id with a token, so nobody can
  send positions or read alerts under another driver's id, and nothing links it to a person.
* Live tracking needs no sign-in: the random link code is the key, and it stops working when the
  trip ends.

Tokens are signed with HMAC-SHA512 (AUTH_SECRET). Passwords are stored as PBKDF2-SHA512 hashes in
the accounts file (ACCOUNTS_FILE, default data/accounts.json), which is never committed.

Add a staff account:  python -m app.auth add USER --role crew --scope A1
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROLES = ("dispatcher", "hospital", "police", "crew", "patient", "driver", "gateway")
STAFF_ROLES = ("dispatcher", "hospital", "police", "crew")
TOKEN_HOURS = {"dispatcher": 12, "hospital": 12, "police": 12, "crew": 12,
               "patient": 24 * 30, "driver": 24 * 90}
PBKDF2_ROUNDS = 210_000
OTP_TTL_S = 300
OTP_MAX_TRIES = 5
OTP_PER_10_MIN = 3
LOGIN_FAILS_ALLOWED = 5     # per user name in LOCK_S
LOCK_S = 300
# Password of the demo accounts (simulated city only). Set DEMO_PASSWORD on a public test site.
DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD", "") or "demo"

# Self-service staff accounts. With SIGNUP_CODE set, new accounts need that code (give it to
# your staff). Without it, sign-up is open on the simulated demo city and off on a real one.
SIGNUP_CODE = os.environ.get("SIGNUP_CODE", "")
SIGNUP_TRIES_PER_HOUR = 10  # per address, right or wrong: the sign-up code cannot be guessed
USER_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")

DEFAULT_ACCOUNTS = Path(__file__).resolve().parents[1] / "data" / "accounts.json"


class AuthError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Session:
    role: str
    scope: str = ""        # hospital id, police junction, ambulance id, phone, or driver id
    name: str = ""

    def is_(self, role: str, scope: str | None = None) -> bool:
        return self.role == role and (scope is None or self.scope == scope)


def phone_key(phone: str) -> str:
    """Compare phone numbers by their last 10 digits (+91-98480-00001 == 9848000001)."""
    digits = re.sub(r"\D", "", phone or "")
    return digits[-10:]


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha512${PBKDF2_ROUNDS}${salt.hex()}${dk.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        algo, rounds, salt, want = stored.split("$")
    except ValueError:
        return False
    if algo != "pbkdf2_sha512":
        return False
    dk = hashlib.pbkdf2_hmac("sha512", password.encode(), bytes.fromhex(salt), int(rounds))
    return hmac.compare_digest(dk.hex(), want)


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


@dataclass
class Auth:
    secret: bytes
    accounts_file: Path | None = None
    demo: bool = False                    # simulated city: demo accounts, OTP shown on screen
    send_sms=None                         # callable(phone, text) for real OTP delivery
    accounts: dict[str, dict] = field(default_factory=dict)
    otps: dict[str, dict] = field(default_factory=dict)
    otp_sent: dict[str, list[float]] = field(default_factory=dict)
    fails: dict[str, list[float]] = field(default_factory=dict)
    signups: dict[str, list[float]] = field(default_factory=dict)
    store: object = None                  # database: accounts survive a restart of the server
    signup_code: str = ""
    now = staticmethod(time.time)

    # ---- tokens ---------------------------------------------------------------
    def issue(self, s: Session) -> str:
        body = {"r": s.role, "s": s.scope, "n": s.name,
                "e": int(self.now() + TOKEN_HOURS.get(s.role, 12) * 3600)}
        payload = _b64(json.dumps(body, separators=(",", ":")).encode())
        sig = _b64(hmac.new(self.secret, payload.encode(), hashlib.sha512).digest())
        return f"{payload}.{sig}"

    def verify(self, token: str) -> Session:
        try:
            payload, sig = token.split(".")
        except ValueError:
            raise AuthError(401, "not signed in")
        want = _b64(hmac.new(self.secret, payload.encode(), hashlib.sha512).digest())
        if not hmac.compare_digest(sig, want):
            raise AuthError(401, "not signed in")
        try:
            body = json.loads(_unb64(payload))
            expires = float(body["e"])
        except (ValueError, KeyError, TypeError):
            raise AuthError(401, "not signed in")
        if expires < self.now():
            raise AuthError(401, "sign-in expired, please sign in again")
        return Session(body["r"], body.get("s", ""), body.get("n", ""))

    # ---- staff accounts ---------------------------------------------------------
    def load(self) -> None:
        if self.accounts_file and self.accounts_file.exists():
            self.accounts = json.loads(self.accounts_file.read_text())
        if self.store is not None:
            self.accounts.update(self.store.accounts())

    def save(self) -> None:
        if not self.accounts_file:
            return
        self.accounts_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.accounts_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.accounts, indent=1))
        os.chmod(tmp, 0o600)
        tmp.replace(self.accounts_file)

    def add_account(self, user: str, password: str, role: str, scope: str = "", name: str = "",
                    persist: bool = True) -> None:
        if role not in STAFF_ROLES:
            raise ValueError(f"staff role must be one of {', '.join(STAFF_ROLES)}")
        if role != "dispatcher" and not scope:
            raise ValueError(f"a {role} account needs --scope (which {role} it belongs to)")
        self.accounts[user] = {"hash": hash_password(password), "role": role, "scope": scope,
                               "name": name or user, "demo": not persist}
        if persist:
            if self.store is not None:
                self.store.save_account(user, self.accounts[user], self.now())
            self.save()

    # ---- self-service sign-up ------------------------------------------------------------
    @property
    def signup_mode(self) -> str:
        """code: needs the sign-up code; open: anyone (demo city only); off."""
        if self.signup_code:
            return "code"
        return "open" if self.demo else "off"

    def register(self, user: str, password: str, role: str, scope: str, name: str,
                 code: str = "", source: str = "") -> tuple[str, Session]:
        mode = self.signup_mode
        if mode == "off":
            raise AuthError(403, "new accounts are made by the organiser on this server")
        now = self.now()
        if len(self.signups) > 10_000:
            self.signups = {k: v for k, v in self.signups.items() if v and now - v[-1] < 3600}
        recent = [t for t in self.signups.get(source, []) if now - t < 3600]
        if len(recent) >= SIGNUP_TRIES_PER_HOUR:
            raise AuthError(429, "too many tries from this network; try again in an hour")
        self.signups[source] = recent + [now]
        if mode == "code" and not hmac.compare_digest(code.strip().encode(), self.signup_code.encode()):
            raise AuthError(403, "the sign-up code is not right; ask the organiser for it")
        user = user.strip().lower()
        name = " ".join(name.split())
        if not USER_RE.match(user):
            raise AuthError(400, "user name: 3 to 32 letters, digits, dots, dashes or underscores")
        if user in self.accounts:
            raise AuthError(409, "that user name is taken; choose another")
        if role not in STAFF_ROLES:
            raise AuthError(400, "choose a role")
        if len(password) < 8 or len(password) > 128:
            raise AuthError(400, "the password needs at least 8 characters")
        if password.lower() == user or password.lower() in ("password", "12345678", "demo1234"):
            raise AuthError(400, "choose a password that is harder to guess")
        if not 2 <= len(name) <= 60:
            raise AuthError(400, "enter your name")
        self.add_account(user, password, role, scope, name)
        s = Session(role, scope, name)
        return self.issue(s), s

    def seed_demo(self, hospitals, ambulances, police_posts) -> list[str]:
        """Demo accounts for the simulated city, all with the password 'demo'. Never used with
        real data: the server only does this when SIMULATE=1."""
        made = []

        def add(user, role, scope, name):
            if user not in self.accounts:
                self.add_account(user, DEMO_PASSWORD, role, scope, name, persist=False)
                made.append(user)
        add("dispatcher", "dispatcher", "", "Dispatcher")
        for h in hospitals:
            add(f"hospital-{h.id}", "hospital", h.id, h.name)
        for a in ambulances:
            add(f"crew-{a.id}", "crew", a.id, f"Crew {a.vehicle_no}")
        for j in police_posts:
            add(f"police-{j}", "police", j, f"Police {j}")
        return made

    def login(self, user: str, password: str) -> tuple[str, Session]:
        now = self.now()
        if len(self.fails) > 10_000:  # forget old failures so the table cannot grow forever
            self.fails = {u: f for u, f in self.fails.items() if f and now - f[-1] < LOCK_S}
        recent = [t for t in self.fails.get(user, []) if now - t < LOCK_S]
        self.fails[user] = recent
        if len(recent) >= LOGIN_FAILS_ALLOWED:
            raise AuthError(429, "too many wrong passwords; try again in a few minutes")
        acc = self.accounts.get(user)
        # Hash even for unknown users, so the reply time does not reveal which names exist.
        ok = check_password(password, acc["hash"] if acc else hash_password("x", b"0" * 16))
        if not (acc and ok):
            recent.append(now)
            raise AuthError(401, "wrong user name or password")
        self.fails.pop(user, None)
        s = Session(acc["role"], acc["scope"], acc.get("name", user))
        return self.issue(s), s

    # ---- patients: phone and one-time code ----------------------------------------
    def request_otp(self, phone: str) -> str | None:
        """Send a code. Returns the code only in demo mode, so the screen can show it."""
        key = phone_key(phone)
        if len(key) != 10:
            raise AuthError(400, "enter a 10-digit mobile number")
        now = self.now()
        sent = [t for t in self.otp_sent.get(key, []) if now - t < 600]
        if len(sent) >= OTP_PER_10_MIN:
            raise AuthError(429, "too many codes asked for; wait 10 minutes")
        if not self.demo and self.send_sms is None:
            raise AuthError(503, "SMS sign-in is not set up on this server")
        code = f"{secrets.randbelow(1_000_000):06d}"
        self.otps[key] = {"hash": self._otp_hash(key, code), "until": now + OTP_TTL_S, "tries": 0}
        self.otp_sent[key] = sent + [now]
        if self.send_sms is not None:
            self.send_sms(phone, f"Smart Ambulance sign-in code: {code}. It works for 5 minutes.")
        return code if self.demo else None

    def verify_otp(self, phone: str, code: str) -> tuple[str, Session]:
        key = phone_key(phone)
        rec = self.otps.get(key)
        if not rec or rec["until"] < self.now():
            raise AuthError(401, "code expired; ask for a new one")
        rec["tries"] += 1
        if rec["tries"] > OTP_MAX_TRIES:
            self.otps.pop(key, None)
            raise AuthError(429, "too many wrong codes; ask for a new one")
        if not hmac.compare_digest(rec["hash"], self._otp_hash(key, code.strip())):
            raise AuthError(401, "wrong code")
        self.otps.pop(key, None)
        s = Session("patient", key, key)
        return self.issue(s), s

    def _otp_hash(self, key: str, code: str) -> str:
        return hmac.new(self.secret, f"otp:{key}:{code}".encode(), hashlib.sha512).hexdigest()

    # ---- anonymous drivers -----------------------------------------------------------
    def new_driver(self) -> tuple[str, Session]:
        s = Session("driver", "D" + secrets.token_hex(8))
        return self.issue(s), s


def from_env(demo: bool, store=None) -> tuple[Auth, list[str]]:
    """Build the server's Auth from the environment. Returns it with warnings to log."""
    warnings = []
    secret = os.environ.get("AUTH_SECRET", "")
    if len(secret) < 32:
        if not demo:
            raise RuntimeError("AUTH_SECRET must be set (32+ random characters) when SIMULATE=0")
        warnings.append("AUTH_SECRET not set: using a random one, so sign-ins end when the server restarts")
        secret = secrets.token_hex(32)
    path = Path(os.environ.get("ACCOUNTS_FILE", str(DEFAULT_ACCOUNTS)))
    a = Auth(secret.encode(), path, demo=demo, store=store, signup_code=SIGNUP_CODE)
    a.load()
    return a, warnings


# ---------------------------------------------------------------------------- CLI
def main(argv: list[str]) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="python -m app.auth", description="Manage staff accounts")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="add or replace a staff account (asks for the password)")
    a.add_argument("user")
    a.add_argument("--role", required=True, choices=STAFF_ROLES)
    a.add_argument("--scope", default="", help="hospital id, police junction or ambulance id")
    a.add_argument("--name", default="")
    r = sub.add_parser("remove", help="remove a staff account")
    r.add_argument("user")
    sub.add_parser("list", help="list staff accounts")
    p.add_argument("--file", default=os.environ.get("ACCOUNTS_FILE", str(DEFAULT_ACCOUNTS)))
    args = p.parse_args(argv)
    auth = Auth(b"-", Path(args.file))
    auth.load()
    if args.cmd == "add":
        pw = getpass.getpass("Password (12+ characters): ")
        if len(pw) < 12:
            print("Password too short.", file=sys.stderr)
            return 1
        if pw != getpass.getpass("Again: "):
            print("Passwords differ.", file=sys.stderr)
            return 1
        auth.add_account(args.user, pw, args.role, args.scope, args.name)
        print(f"Saved {args.user} ({args.role} {args.scope}) to {args.file}")
    elif args.cmd == "remove":
        if auth.accounts.pop(args.user, None) is None:
            print("No such account.", file=sys.stderr)
            return 1
        auth.save()
    else:
        for u, acc in sorted(auth.accounts.items()):
            print(f"{u}\t{acc['role']}\t{acc['scope']}\t{acc.get('name', '')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
