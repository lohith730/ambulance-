"""Live traffic from the map service (Google Routes API).

For each chosen road segment we ask for a traffic-aware drive from 10 % to 90 % along it and
turn the answer into a speed. Requests are billed, so the feed works to a budget: segments on
active ambulance routes first, then main roads in turn.

Turn it on with the environment variable GOOGLE_MAPS_API_KEY. Optional:
  TRAFFIC_MAX_PER_HOUR   request budget (default 600)
  TRAFFIC_INTERVAL_S     seconds between rounds (default 300)
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

from .network import RoadNetwork
from .traffic import TrafficModel

ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
FIELD_MASK = "routes.duration,routes.staticDuration,routes.distanceMeters"
MIN_SEGMENT_M = 60  # shorter roads give noisy speeds


def parse_duration(v: str | None) -> float | None:
    if not v or not v.endswith("s"):
        return None
    try:
        return float(v[:-1])
    except ValueError:
        return None


def http_post(url: str, body: dict, headers: dict, timeout: float = 15) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


@dataclass
class GoogleRoutesTraffic:
    net: RoadNetwork
    traffic: TrafficModel
    api_key: str
    max_per_hour: int = 600
    interval_s: float = 300
    post: Callable[[str, dict, dict], dict] = http_post
    now: Callable[[], float] = time.time
    sent: list[float] = field(default_factory=list)     # request times, for the budget
    errors: int = 0
    last_error: str = ""
    _cursor: int = 0

    def budget_left(self) -> int:
        t = self.now()
        self.sent = [x for x in self.sent if t - x < 3600]
        return max(0, self.max_per_hour - len(self.sent))

    def choose(self, priority: list[str]) -> list[str]:
        """Segments for this round: active routes first, then main roads round-robin."""
        per_round = max(1, int(self.max_per_hour * self.interval_s / 3600))
        n = min(per_round, self.budget_left())
        ok = lambda s: s in self.net.segments and self.net.segments[s].length_m >= MIN_SEGMENT_M  # noqa: E731
        picked = []
        for s in priority:
            if ok(s) and s not in picked:
                picked.append(s)
            if len(picked) >= n:
                return picked
        mains = [s for s, seg in self.net.segments.items() if seg.main and ok(s)]
        for _ in range(len(mains)):
            if len(picked) >= n:
                break
            s = mains[self._cursor % len(mains)]
            self._cursor += 1
            if s not in picked:
                picked.append(s)
        return picked

    def request_body(self, sid: str) -> dict:
        poly = self.net.seg_poly(sid)
        a, b = poly.point_at(poly.length * 0.1), poly.point_at(poly.length * 0.9)
        ll = lambda p: {"location": {"latLng": {"latitude": p[0], "longitude": p[1]}}}  # noqa: E731
        return {"origin": ll(a), "destination": ll(b), "travelMode": "DRIVE", "routingPreference": "TRAFFIC_AWARE"}

    def measure(self, sid: str) -> float | None:
        """Current speed on a segment in km/h, or None if Google's route left the road."""
        self.sent.append(self.now())
        data = self.post(ROUTES_URL, self.request_body(sid),
                         {"X-Goog-Api-Key": self.api_key, "X-Goog-FieldMask": FIELD_MASK})
        routes = data.get("routes") or []
        if not routes:
            return None
        r = routes[0]
        dist, dur = r.get("distanceMeters"), parse_duration(r.get("duration"))
        expected = self.net.segments[sid].length_m * 0.8
        if not dist or not dur or dur <= 0 or not (0.6 * expected <= dist <= 1.5 * expected):
            return None  # a detour (turn ban, one-way) does not describe this road
        return dist / dur * 3.6

    def poll(self, priority: list[str], t: float) -> int:
        """One round. Returns how many segments got a fresh speed."""
        done = 0
        for sid in self.choose(priority):
            try:
                v = self.measure(sid)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                self.errors += 1
                self.last_error = str(exc)[:200]
                if isinstance(exc, urllib.error.HTTPError) and exc.code in (400, 401, 403):
                    break  # bad key or API not enabled: stop this round
                continue
            if v is not None:
                self.traffic.set_map_speed(sid, v, t)
                done += 1
        return done

    def status(self) -> dict:
        return {"provider": "google_routes", "requests_last_hour": self.max_per_hour - self.budget_left(),
                "max_per_hour": self.max_per_hour, "errors": self.errors, "last_error": self.last_error}

    async def run(self, priority: Callable[[], list[str]], clock_now: Callable[[], float]) -> None:
        while True:
            try:
                await asyncio.to_thread(self.poll, priority(), clock_now())
            except Exception as exc:  # keep running; the dispatcher sees the error in /api/metrics
                self.errors += 1
                self.last_error = repr(exc)[:200]
            await asyncio.sleep(self.interval_s)


def from_env(net: RoadNetwork, traffic: TrafficModel) -> GoogleRoutesTraffic | None:
    key = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()
    if not key:
        return None
    return GoogleRoutesTraffic(net, traffic, key,
                               int(os.environ.get("TRAFFIC_MAX_PER_HOUR", "600")),
                               float(os.environ.get("TRAFFIC_INTERVAL_S", "300")))
