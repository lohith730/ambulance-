"""Fastest routes using predicted speed for the time the ambulance reaches each segment.

Search is time-dependent A*. It needs an estimate of the time left from a junction to the
destination that never overstates it; then A* returns exactly the route Dijkstra would, while
looking at far fewer junctions, because it heads towards the destination instead of spreading
out in all directions. The estimate is the larger of two lower bounds:

* Straight line: the distance at the highest speed the router ever plans with.
* Landmarks (the "ALT" method): every road gets a lower-bound time (its length at
  MAX_SPEED_FACTOR x free flow). A few landmark junctions far apart are chosen, and the
  lower-bound time from and to every junction is worked out once. By the triangle inequality,
  time(u -> dst) >= lb(L -> dst) - lb(L -> u) and >= lb(u -> L) - lb(dst -> L).
  These follow the real road layout, so they are much tighter than the straight line.

Real road times are never below the lower-bound times (jams and blocks only add time), so both
bounds hold whatever the traffic.
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field

from .geo import LatLng, Polyline, distance_m
from .network import RoadNetwork
from .traffic import TrafficModel, travel_time_s

REROUTE_MIN_SAVING_S = 60
REROUTE_MIN_SAVING_FRAC = 0.10
REROUTE_HOLD_S = 120
MIN_TURN_NOTICE_M = 200
# The router never plans a road faster than this many times its free-flow speed, however fast
# phones report traffic. This keeps plans realistic and gives A* a safe speed limit to aim with.
MAX_SPEED_FACTOR = 1.2
# Map lengths and straight-line distances come from slightly different formulas; this margin keeps
# the A* estimate below the true time even with that rounding.
HEURISTIC_MARGIN = 0.98
LANDMARKS = 8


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
    last_expanded: int = 0         # junctions the last search looked at (for tests and tuning)
    _top: tuple[float, int] = field(default=(0.0, -1), repr=False)
    _lm: tuple[dict[str, list[tuple[dict, dict]]], int] = field(default=({}, -1), repr=False)

    def seg_time(self, sid: str, now: float, seconds_ahead: float) -> float:
        seg = self.net.segments[sid]
        v = min(self.traffic.predicted_speed(sid, now, seconds_ahead),
                seg.free_flow_kmph * MAX_SPEED_FACTOR)
        return travel_time_s(seg.length_m, v) * self.ambulance_factor

    def top_speed_mps(self) -> float:
        """Highest speed any road can be planned at (metres per second)."""
        n = self.net.version
        if self._top[1] != n:  # recompute if roads were added
            ff = max((s.free_flow_kmph for s in self.net.segments.values()), default=1.0)
            self._top = (ff * MAX_SPEED_FACTOR / 3.6, n)
        return self._top[0]

    def min_seg_time(self, sid: str) -> float:
        """The least time a road can ever be planned at (before ambulance_factor)."""
        seg = self.net.segments[sid]
        return travel_time_s(seg.length_m, seg.free_flow_kmph * MAX_SPEED_FACTOR)

    def _min_times(self, src: str, reverse: bool) -> dict[str, float]:
        """Lower-bound times from src to every junction (or to src from every one, if reverse)."""
        edges: dict[str, list[tuple[str, float]]] = {}
        for sid, seg in self.net.segments.items():
            a, b = (seg.end, seg.start) if reverse else (seg.start, seg.end)
            edges.setdefault(a, []).append((b, self.min_seg_time(sid)))
        best = {src: 0.0}
        heap = [(0.0, src)]
        while heap:
            t, j = heapq.heappop(heap)
            if t > best[j]:
                continue
            for nxt, dt in edges.get(j, ()):
                if t + dt < best.get(nxt, float("inf")):
                    best[nxt] = t + dt
                    heapq.heappush(heap, (t + dt, nxt))
        return best

    def landmarks(self, area: str = "") -> list[tuple[dict, dict]]:
        """(times from L, times to L) for each landmark L of one area; rebuilt when roads change.
        Areas are separate road maps, so each gets its own landmarks."""
        v = self.net.version
        if self._lm[1] != v:
            self._lm = ({}, v)
        cache = self._lm[0]
        if area in cache:
            return cache[area]
        js = [j for j in self.net.junctions if self.net.area(j) == area]
        chosen: list[str] = []
        if js:
            pos = self.net.junctions
            lat = sum(pos[j].pos[0] for j in js) / len(js)
            lng = sum(pos[j].pos[1] for j in js) / len(js)
            # Far-apart junctions near the edge of the map make the best landmarks.
            near = {j: distance_m(pos[j].pos, (lat, lng)) * 1e-6 for j in js}
            nxt = max(js, key=lambda j: near[j])
            near = {j: float("inf") for j in js}
            for _ in range(min(LANDMARKS, len(js))):
                chosen.append(nxt)
                for j in js:
                    near[j] = min(near[j], distance_m(pos[j].pos, pos[nxt].pos))
                nxt = max(js, key=lambda j: near[j])
        cache[area] = [(self._min_times(L, False), self._min_times(L, True)) for L in chosen]
        return cache[area]

    def time_left_estimate(self, j: str, dst: str) -> float:
        """A lower bound on the time from junction j to dst (the A* heuristic)."""
        d = distance_m(self.net.junctions[j].pos, self.net.junctions[dst].pos)
        best = d / self.top_speed_mps()
        for frm, to in self.landmarks(self.net.area(dst)):
            if j in frm and dst in frm:
                best = max(best, frm[dst] - frm[j])
            if j in to and dst in to:
                best = max(best, to[j] - to[dst])
        return best * HEURISTIC_MARGIN * self.ambulance_factor

    def fastest(self, src: str, dst: str, now: float, start_offset_s: float = 0.0,
                penalty: dict[str, float] | None = None, astar: bool = True) -> Route | None:
        """Time-dependent A* (or Dijkstra with astar=False). start_offset_s: time already needed
        to reach src. penalty multiplies a road's time and must be >= 1 (used for alternatives)."""
        penalty = penalty or {}
        if self.net.area(src) != self.net.area(dst):
            return None  # separate road maps: no road joins them
        memo: dict[str, float] = {}

        def h(j: str) -> float:
            if not astar:
                return 0.0
            v = memo.get(j)
            if v is None:
                v = memo[j] = self.time_left_estimate(j, dst)
            return v

        best = {src: start_offset_s}
        prev: dict[str, tuple[str, str]] = {}
        done: set[str] = set()
        heap = [(start_offset_s + h(src), start_offset_s, src)]
        expanded = 0
        while heap:
            _, t, j = heapq.heappop(heap)
            if j in done or t > best.get(j, float("inf")):
                continue
            done.add(j)
            expanded += 1
            if j == dst:
                break
            for sid in self.net.out[j]:
                if sid in self.traffic.blocked:
                    continue
                nxt = self.net.segments[sid].end
                if nxt in done:
                    continue
                nt = t + self.seg_time(sid, now, t) * penalty.get(sid, 1.0)
                if nt < best.get(nxt, float("inf")):
                    best[nxt] = nt
                    prev[nxt] = (j, sid)
                    heapq.heappush(heap, (nt + h(nxt), nt, nxt))
        self.last_expanded = expanded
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
