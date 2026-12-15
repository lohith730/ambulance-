"""Fastest routes using predicted speed for the time the ambulance reaches each segment."""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field

from .geo import LatLng, Polyline
from .network import RoadNetwork
from .traffic import TrafficModel, travel_time_s

REROUTE_MIN_SAVING_S = 60
REROUTE_MIN_SAVING_FRAC = 0.10
REROUTE_HOLD_S = 120
MIN_TURN_NOTICE_M = 200


@dataclass
class Route:
    segments: list[str]
    junctions: list[str]
    total_s: float
    segment_s: list[float] = field(default_factory=list)

    def points(self, net: RoadNetwork) -> list:
        """The road shape of the whole route, following each road's curves."""
        if not self.segments:
            return [net.junctions[self.junctions[0]].pos] if self.junctions else []
        pts = list(net.segments[self.segments[0]].points)
        for sid in self.segments[1:]:
            pts.extend(net.segments[sid].points[1:])
        return pts

    def polyline(self, net: RoadNetwork) -> Polyline:
        cached = getattr(self, "_poly", None)
        if cached is None:
            cached = Polyline(self.points(net))
            object.__setattr__(self, "_poly", cached)
        return cached

    def to_json(self, net: RoadNetwork) -> dict:
        return {
            "segments": self.segments,
            "junctions": self.junctions,
            "total_s": round(self.total_s, 1),
            "points": [[round(p[0], 6), round(p[1], 6)] for p in self.points(net)],
        }


@dataclass
class Router:
    net: RoadNetwork
    traffic: TrafficModel
    ambulance_factor: float = 1.0  # ambulance time / car time, tuned from recorded trips

    def seg_time(self, sid: str, now: float, seconds_ahead: float) -> float:
        seg = self.net.segments[sid]
        v = self.traffic.predicted_speed(sid, now, seconds_ahead)
        return travel_time_s(seg.length_m, v) * self.ambulance_factor

    def fastest(self, src: str, dst: str, now: float, start_offset_s: float = 0.0,
                penalty: dict[str, float] | None = None) -> Route | None:
        """Time-dependent Dijkstra. start_offset_s: time already needed to reach src."""
        penalty = penalty or {}
        best = {src: start_offset_s}
        prev: dict[str, tuple[str, str]] = {}
        heap = [(start_offset_s, src)]
        while heap:
            t, j = heapq.heappop(heap)
            if j == dst:
                break
            if t > best.get(j, float("inf")):
                continue
            for sid in self.net.out[j]:
                if sid in self.traffic.blocked:
                    continue
                nxt = self.net.segments[sid].end
                nt = t + self.seg_time(sid, now, t) * penalty.get(sid, 1.0)
                if nt < best.get(nxt, float("inf")):
                    best[nxt] = nt
                    prev[nxt] = (j, sid)
                    heapq.heappush(heap, (nt, nxt))
        if dst not in best:
            return None
        segs, juncs = [], [dst]
        while juncs[-1] != src:
            j, sid = prev[juncs[-1]]
            segs.append(sid)
            juncs.append(j)
        segs.reverse()
        juncs.reverse()
        return self.evaluate(segs, juncs, now, start_offset_s)

    def evaluate(self, segs: list[str], juncs: list[str], now: float, start_offset_s: float = 0.0) -> Route:
        t, times = start_offset_s, []
        for sid in segs:
            dt = self.seg_time(sid, now, t)
            times.append(dt)
            t += dt
        return Route(segs, juncs, t, times)

    def alternatives(self, src: str, dst: str, now: float, k: int = 4,
                     start_offset_s: float = 0.0) -> list[Route]:
        """Best route plus up to k-1 different ones (penalising roads already used)."""
        routes: list[Route] = []
        penalty: dict[str, float] = {}
        for _ in range(k * 2):
            r = self.fastest(src, dst, now, start_offset_s, penalty)
            if r is None:
                break
            if all(r.segments != o.segments for o in routes):
                routes.append(r)
            if len(routes) >= k:
                break
            for sid in r.segments:
                penalty[sid] = penalty.get(sid, 1.0) * 1.6
        routes.sort(key=lambda r: r.total_s)
        return routes


def should_reroute(current_s: float, best_s: float, blocked: bool, seconds_since_change: float) -> bool:
    if blocked:
        return True
    if seconds_since_change < REROUTE_HOLD_S:
        return False
    saving = current_s - best_s
    return saving >= REROUTE_MIN_SAVING_S and saving >= REROUTE_MIN_SAVING_FRAC * current_s


def divergence_distance_m(net: RoadNetwork, current: list[str], new: list[str], dist_to_next_junction: float) -> float:
    """Distance from the ambulance to the first junction where the new route leaves the old one."""
    d = dist_to_next_junction
    for i, sid in enumerate(new):
        if i >= len(current) or current[i] != sid:
            return d
        d += net.segments[sid].length_m
    return float("inf")


def position_on(route: Route, net: RoadNetwork, pos: LatLng) -> float:
    return route.polyline(net).project(pos)[0]
