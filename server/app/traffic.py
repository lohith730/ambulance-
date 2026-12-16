"""Traffic estimation (now) and prediction (5 to 30 minutes ahead)."""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime

from .network import RoadNetwork

WINDOW_S = 180          # median over the last 3 minutes
MIN_VEHICLES = 3        # fewer than this -> use map service or past data
MOVING_KMPH = 8.0       # a device not faster than this for 10 minutes is parked or walking
MOVING_MEMORY_S = 600
JAM_RATIO = 0.40
CLEAR_RATIO = 0.70
JAM_HOLD_S = 120        # under 40 % for 2 minutes before calling it a jam
MIN_SPEED_KMPH = 3.0


def predict_speed(v_now: float, v_usual: float, minutes_ahead: float) -> float:
    """Blend current and usual speed; the further ahead, the more the usual speed counts."""
    w = math.exp(-minutes_ahead / 15)
    return w * v_now + (1 - w) * v_usual


def travel_time_s(length_m: float, speed_kmph: float) -> float:
    return length_m / (max(speed_kmph, MIN_SPEED_KMPH) / 3.6)


def slot_key(t: float) -> tuple[int, int]:
    """(weekday, 15-minute slot of the day) for the usual-speed table."""
    d = datetime.fromtimestamp(t)
    return d.weekday(), (d.hour * 60 + d.minute) // 15


def rush_factor(t: float) -> float:
    """Typical city pattern used before real history exists."""
    d = datetime.fromtimestamp(t)
    h = d.hour + d.minute / 60
    if d.weekday() < 5 and (8.5 <= h < 11 or 17.5 <= h < 20.5):
        return 0.55
    if 7 <= h < 22:
        return 0.8
    return 0.95


@dataclass
class Probe:
    t: float
    vehicle: str
    speed_kmph: float


@dataclass
class SegmentEstimate:
    segment: str
    speed_kmph: float
    source: str          # "probes", "map", "history"
    vehicles: int
    ratio: float
    status: str          # clear, slow, jammed, blocked


@dataclass
class TrafficModel:
    net: RoadNetwork
    probes: dict[str, list[Probe]] = field(default_factory=dict)
    map_speed: dict[str, tuple[float, float]] = field(default_factory=dict)  # seg -> (t, kmph)
    usual: dict[tuple[str, int, int], float] = field(default_factory=dict)
    blocked: set[str] = field(default_factory=set)
    low_since: dict[str, float] = field(default_factory=dict)
    last_fast: dict[str, float] = field(default_factory=dict)  # device -> last time at vehicle speed

    # ---- inputs -------------------------------------------------------------
    def add_probe(self, segment: str, vehicle: str, speed_kmph: float, t: float) -> None:
        self.probes.setdefault(segment, []).append(Probe(t, vehicle, speed_kmph))
        if speed_kmph >= MOVING_KMPH:
            self.last_fast[vehicle] = max(t, self.last_fast.get(vehicle, t))

    def set_map_speed(self, segment: str, speed_kmph: float, t: float) -> None:
        self.map_speed[segment] = (t, speed_kmph)

    def record_usual(self, segment: str, t: float, speed_kmph: float, alpha: float = 0.2) -> None:
        """Update the usual speed for this road, weekday and time slot."""
        key = (segment, *slot_key(t))
        old = self.usual.get(key)
        self.usual[key] = speed_kmph if old is None else (1 - alpha) * old + alpha * speed_kmph

    def block(self, segment: str) -> None:
        self.blocked.add(segment)

    def clear(self, segment: str) -> None:
        self.blocked.discard(segment)

    # ---- estimation ---------------------------------------------------------
    def usual_speed(self, segment: str, t: float) -> float:
        key = (segment, *slot_key(t))
        if key in self.usual:
            return self.usual[key]
        return self.net.segments[segment].free_flow_kmph * rush_factor(t)

    def probe_speed(self, segment: str, now: float) -> tuple[float | None, int]:
        recent = [p for p in self.probes.get(segment, []) if now - WINDOW_S <= p.t <= now]
        self.probes[segment] = [p for p in self.probes.get(segment, []) if p.t >= now - WINDOW_S]
        by_vehicle: dict[str, list[float]] = {}
        for p in recent:
            by_vehicle.setdefault(p.vehicle, []).append(p.speed_kmph)
        # Leave out parked phones and walkers: devices that have not moved at vehicle speed
        # recently. A car crawling in a jam still counts, because it was driving before.
        moving = [statistics.median(v) for dev, v in by_vehicle.items()
                  if now - self.last_fast.get(dev, -1e18) <= MOVING_MEMORY_S]
        if len(moving) < MIN_VEHICLES:
            return None, len(moving)
        return statistics.median(moving), len(moving)

    def current_speed(self, segment: str, now: float) -> tuple[float, str, int]:
        v, n = self.probe_speed(segment, now)
        if v is not None:
            return v, "probes", n
        m = self.map_speed.get(segment)
        if m and now - m[0] <= 600:
            return m[1], "map", n
        return self.usual_speed(segment, now), "history", n

    def estimate(self, segment: str, now: float) -> SegmentEstimate:
        v, src, n = self.current_speed(segment, now)
        ff = self.net.segments[segment].free_flow_kmph
        ratio = v / ff
        if segment in self.blocked:
            status = "blocked"
        elif ratio >= CLEAR_RATIO:
            status = "clear"
        else:
            status = "slow"
        if ratio < JAM_RATIO:
            since = self.low_since.setdefault(segment, now)
            if status != "blocked" and now - since >= JAM_HOLD_S:
                status = "jammed"
        else:
            self.low_since.pop(segment, None)
        return SegmentEstimate(segment, round(v, 1), src, n, round(ratio, 2), status)

    def estimate_all(self, now: float) -> dict[str, SegmentEstimate]:
        return {sid: self.estimate(sid, now) for sid in self.net.segments}

    # ---- prediction ---------------------------------------------------------
    def predicted_speed(self, segment: str, now: float, seconds_ahead: float) -> float:
        v_now, _, _ = self.current_speed(segment, now)
        v_usual = self.usual_speed(segment, now + seconds_ahead)
        return predict_speed(v_now, v_usual, seconds_ahead / 60)
