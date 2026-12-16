"""Sign-in helpers for API tests (the simulated city has demo accounts, password "demo")."""


def staff(c, user: str) -> dict:
    r = c.post("/api/auth/login", json={"user": user, "password": "demo"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def patient(c, phone: str) -> dict:
    code = c.post("/api/auth/otp", json={"phone": phone}).json()["demo_code"]
    r = c.post("/api/auth/otp/verify", json={"phone": phone, "code": code})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def driver(c) -> tuple[str, dict]:
    r = c.post("/api/auth/driver").json()
    return r["scope"], {"Authorization": f"Bearer {r['token']}"}
