"""Road network: junctions joined by directed road segments of about 100-500 m."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .geo import LatLng, Polyline, bearing_deg, distance_m, heading_diff, offset

CELL_M = 150.0  # spatial index cell size for matching GPS points to roads


@dataclass
class Junction:
    id: str
    pos: LatLng
    police_post: bool = False
    name: str = ""


@dataclass
class Segment:
    id: str
    start: str  # junction id
    end: str
    length_m: float
    free_flow_kmph: float
    road: str = ""
    bearing: float = 0.0          # overall direction, start to end
    points: list[LatLng] = field(default_factory=list)  # full shape, start to end
    main: bool = False            # main road: the map service covers it


@dataclass
class RoadNetwork:
    junctions: dict[str, Junction] = field(default_factory=dict)
    segments: dict[str, Segment] = field(default_factory=dict)
    out: dict[str, list[str]] = field(default_factory=dict)  # junction -> segment ids
    name: str = ""
    _polys: dict[str, Polyline] = field(default_factory=dict, repr=False)
    _grid: dict[tuple[int, int], set[str]] | None = field(default=None, repr=False)

    def add_junction(self, j: Junction) -> None:
        self.junctions[j.id] = j
        self.out.setdefault(j.id, [])

    def add_segment(self, start: str, end: str, points: list[LatLng], free_flow_kmph: float,
                    road: str = "", main: bool = False) -> str:
        sid = f"{start}>{end}"
        n = 2
        while sid in self.segments:  # two different roads joining the same junctions
            sid = f"{start}>{end}#{n}"
            n += 1
        poly = Polyline(points)
        self.segments[sid] = Segment(sid, start, end, poly.length, free_flow_kmph, road,
                                     bearing_deg(points[0], points[-1]), list(points), main)
        self.out[start].append(sid)
        self._polys[sid] = poly
        self._grid = None
        return sid

    def add_road(self, a: str, b: str, free_flow_kmph: float, road: str = "", main: bool = False) -> None:
        """Add both directions of a straight road between junctions a and b."""
        pa, pb = self.junctions[a].pos, self.junctions[b].pos
        self.add_segment(a, b, [pa, pb], free_flow_kmph, road, main)
        self.add_segment(b, a, [pb, pa], free_flow_kmph, road, main)

    def seg_poly(self, sid: str) -> Polyline:
        p = self._polys.get(sid)
        if p is None:
            p = self._polys[sid] = Polyline(self.segments[sid].points)
        return p

    def seg_line(self, sid: str) -> tuple[LatLng, LatLng]:
        pts = self.segments[sid].points
        return pts[0], pts[-1]

    def nearest_junction(self, p: LatLng) -> str:
        return min(self.junctions, key=lambda j: distance_m(self.junctions[j].pos, p))

    def nearest_main_junction(self, p: LatLng, within_m: float) -> str:
        """The nearest junction on a main road, if one is within within_m; else the nearest one."""
        def crossroads(j: str) -> bool:
            # A real crossing (3+ roads meet), and not on a flyover, where nothing can stop.
            near = {self.segments[s].end for s in self.out[j]} | {sg.start for sg in self.segments.values() if sg.end == j}
            names = {self.segments[s].road.lower() for s in self.out[j]}
            return len(near) >= 3 and not any("flyover" in n or "bridge" in n for n in names)
        on_main = {sg.start for sg in self.segments.values() if sg.main} | {sg.end for sg in self.segments.values() if sg.main}
        best = min((j for j in on_main if crossroads(j)), key=lambda j: distance_m(self.junctions[j].pos, p), default=None)
        if best is not None and distance_m(self.junctions[best].pos, p) <= within_m:
            return best
        return self.nearest_junction(p)

    # ---- matching GPS points to roads ----------------------------------------
    def _cell(self, p: LatLng) -> tuple[int, int]:
        lat_m = p[0] * 111_320.0
        lng_m = p[1] * 111_320.0 * math.cos(math.radians(p[0]))
        return int(lat_m // CELL_M), int(lng_m // CELL_M)

    def _build_grid(self) -> None:
        grid: dict[tuple[int, int], set[str]] = {}
        for sid in self.segments:
            poly = self.seg_poly(sid)
            steps = max(1, int(poly.length // (CELL_M / 3)))
            for k in range(steps + 1):
                grid.setdefault(self._cell(poly.point_at(poly.length * k / steps)), set()).add(sid)
        self._grid = grid

    def candidates(self, p: LatLng) -> set[str]:
        if self._grid is None:
            self._build_grid()
        ci, cj = self._cell(p)
        out: set[str] = set()
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                out |= self._grid.get((ci + di, cj + dj), set())
        return out

    def match(self, p: LatLng, heading: float | None = None, max_off_m: float = 30.0) -> str | None:
        """Match a GPS point (and heading, if known) to the most likely segment."""
        best, best_score = None, float("inf")
        for sid in self.candidates(p):
            _, off, brg = self.seg_poly(sid).project(p)
            if off > max_off_m:
                continue
            score = off + (heading_diff(heading, brg) if heading is not None else 0.0)
            if score < best_score:
                best, best_score = sid, score
        return best


# Fallback city when no real map is loaded: a 6 x 6 grid in Hyderabad, junctions 400 m apart.
ORIGIN: LatLng = (17.4300, 78.4400)
GRID = 6
SPACING_M = 400.0
MAIN_ROADS = {0, 2, 5}  # rows/columns that are arterial roads
POLICE_POSTS = {"J2_2", "J2_4", "J4_2", "J3_5"}  # 3 to 5 pilot junctions


def build_pilot_network() -> RoadNetwork:
    net = RoadNetwork(name="Simulated grid")
    for r in range(GRID):
        for c in range(GRID):
            jid = f"J{r}_{c}"
            pos = offset(ORIGIN, c * SPACING_M, -r * SPACING_M)
            net.add_junction(Junction(jid, pos, jid in POLICE_POSTS, f"Junction {r}-{c}"))
    for r in range(GRID):
        for c in range(GRID):
            if c + 1 < GRID:
                main = r in MAIN_ROADS
                net.add_road(f"J{r}_{c}", f"J{r}_{c+1}", 50.0 if main else 30.0, f"Row {r} Road", main)
            if r + 1 < GRID:
                main = c in MAIN_ROADS
                net.add_road(f"J{r}_{c}", f"J{r+1}_{c}", 50.0 if main else 30.0, f"Column {c} Road", main)
    return net
