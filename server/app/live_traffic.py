"""Live traffic from a map service: TomTom (free plan) or Google Routes API.

Each round asks about a few road segments and turns the answers into speeds. Requests are
counted against a budget: segments on active ambulance routes first, then main roads in turn.

Turn it on with one environment variable:
  TOMTOM_API_KEY       TomTom Traffic Flow Segment Data. The free plan has 20,000 requests a
                       month, so the default budget is 25 an hour (18,600 in a 31-day month).
  GOOGLE_MAPS_API_KEY  Google Routes API computeRoutes (billed; default budget 600 an hour).
Optional:
  TRAFFIC_MAX_PER_HOUR   request budget
  TRAFFIC_INTERVAL_S     seconds between rounds (default 300)
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

from .geo import Polyline, distance_m, heading_diff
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


def http_get(url: str, timeout: float = 15) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=timeout) as r:
        return json.load(r)


def http_post(url: str, body: dict, headers: dict, timeout: float = 15) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


@dataclass
class LiveTraffic:
    """Budget, choice of roads and the polling loop; providers only say how to measure a road."""
    net: RoadNetwork
    traffic: TrafficModel
    api_key: str
    max_per_hour: int = 600
    interval_s: float = 300
    now: Callable[[], float] = time.time
    sent: list[float] = field(default_factory=list)     # request times, for the budget
    errors: int = 0
    last_error: str = ""
    _cursor: int = 0
    provider = "?"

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

    def poll(self, priority: list[str], t: float) -> int:
        """One round. Returns how many segments got a fresh speed."""
        done = 0
        for sid in self.choose(priority):
            try:
                got = self.measure_roads(sid)
            except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as exc:
                self.errors += 1
                self.last_error = str(exc)[:200]
                if isinstance(exc, urllib.error.HTTPError) and exc.code in (400, 401, 403, 429):
                    break  # bad key, API not enabled or over the limit: stop this round
                continue
            for road, v in got:
                self.traffic.set_map_speed(road, v, t)
                done += 1
        return done

    def measure_roads(self, sid: str) -> list[tuple[str, float]]:
        """(segment, km/h) pairs learned from one request about sid."""
        v = self.measure(sid)
        return [] if v is None else [(sid, v)]

    def measure(self, sid: str) -> float | None:
        raise NotImplementedError

    def status(self) -> dict:
        return {"provider": self.provider, "requests_last_hour": self.max_per_hour - self.budget_left(),
                "max_per_hour": self.max_per_hour, "errors": self.errors, "last_error": self.last_error}

    async def run(self, priority: Callable[[], list[str]], clock_now: Callable[[], float]) -> None:
        while True:
            try:
                await asyncio.to_thread(self.poll, priority(), clock_now())
            except Exception as exc:  # keep running; the dispatcher sees the error in /api/metrics
                self.errors += 1
                self.last_error = repr(exc)[:200]
            await asyncio.sleep(self.interval_s)


@dataclass
class GoogleRoutesTraffic(LiveTraffic):
    """Asks for a traffic-aware drive from 10 % to 90 % along the road."""
    post: Callable[[str, dict, dict], dict] = http_post
    provider = "google_routes"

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


TOMTOM_URL = "https://api.tomtom.com/traffic/services/4/flowSegmentData/absolute/{zoom}/json"
TOMTOM_ZOOM = 18           # high zoom: small roads included, coordinates close to the road
TOMTOM_MAX_OFF_M = 40      # TomTom's road must pass this close to ours...
TOMTOM_MAX_TURN_DEG = 50   # ...in the same direction (else it is the opposite carriageway)
TOMTOM_MIN_CONFIDENCE = 0.4
CLOSED_KMPH = 2.0


@dataclass
class TomTomTraffic(LiveTraffic):
    """TomTom Traffic Flow Segment Data: the speed on the road nearest to a point, in one direction."""
    get: Callable[[str], dict] = http_get
    provider = "tomtom"

    def url(self, sid: str) -> str:
        poly = self.net.seg_poly(sid)
        lat, lng = poly.point_at(poly.length / 2)
        return (TOMTOM_URL.format(zoom=TOMTOM_ZOOM) + "?" +
                urllib.parse.urlencode({"key": self.api_key, "point": f"{lat:.6f},{lng:.6f}", "unit": "kmph"}))

    def measure_roads(self, sid: str) -> list[tuple[str, float]]:
        self.sent.append(self.now())
        fsd = self.get(self.url(sid)).get("flowSegmentData") or {}
        pts = [(c["latitude"], c["longitude"]) for c in (fsd.get("coordinates") or {}).get("coordinate", [])]
        if len(pts) < 2:
            return []
        if fsd.get("roadClosure"):
            v = CLOSED_KMPH
        else:
            v = fsd.get("currentSpeed")
            if v is None or float(fsd.get("confidence", 0)) < TOMTOM_MIN_CONFIDENCE:
                return []
            v = float(v)
        # Which of our roads is this? Match place and direction at the point we asked about.
        poly = self.net.seg_poly(sid)
        mid = poly.point_at(poly.length / 2)
        theirs = Polyline(pts)
        along, off, their_bearing = theirs.project(mid)
        if off > TOMTOM_MAX_OFF_M:
            return []  # it answered about another road (a service lane, a flyover)
        our_bearing = poly.project(mid)[2]
        seg = self.net.segments[sid]
        if heading_diff(their_bearing, our_bearing) <= TOMTOM_MAX_TURN_DEG:
            return [(sid, v)]
        # The opposite direction: it describes the reverse segment, if the road is two-way.
        for rev in self.net.out.get(seg.end, []):
            r = self.net.segments[rev]
            if r.end == seg.start and distance_m(self.net.seg_poly(rev).point_at(r.length_m / 2), mid) < TOMTOM_MAX_OFF_M:
                return [(rev, v)]
        return []


def from_env(net: RoadNetwork, traffic: TrafficModel) -> LiveTraffic | None:
    interval = float(os.environ.get("TRAFFIC_INTERVAL_S", "300"))
    key = os.environ.get("TOMTOM_API_KEY", "").strip()
    if key:
        return TomTomTraffic(net, traffic, key, int(os.environ.get("TRAFFIC_MAX_PER_HOUR", "25")), interval)
    key = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()
    if key:
        return GoogleRoutesTraffic(net, traffic, key, int(os.environ.get("TRAFFIC_MAX_PER_HOUR", "600")), interval)
    return None
