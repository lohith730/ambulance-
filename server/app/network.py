"""Road network: junctions joined by directed road segments of 100-500 m."""
from __future__ import annotations

from dataclasses import dataclass, field

from .geo import LatLng, Polyline, bearing_deg, distance_m, offset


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
    bearing: float = 0.0


@dataclass
class RoadNetwork:
    junctions: dict[str, Junction] = field(default_factory=dict)
    segments: dict[str, Segment] = field(default_factory=dict)
    out: dict[str, list[str]] = field(default_factory=dict)  # junction -> segment ids

    def add_junction(self, j: Junction) -> None:
        self.junctions[j.id] = j
        self.out.setdefault(j.id, [])

    def add_road(self, a: str, b: str, free_flow_kmph: float, road: str = "") -> None:
        """Add both directions of a road between junctions a and b."""
        pa, pb = self.junctions[a].pos, self.junctions[b].pos
        length = distance_m(pa, pb)
        for s, e, p, q in ((a, b, pa, pb), (b, a, pb, pa)):
            sid = f"{s}>{e}"
            self.segments[sid] = Segment(sid, s, e, length, free_flow_kmph, road, bearing_deg(p, q))
            self.out[s].append(sid)

    def seg_line(self, sid: str) -> tuple[LatLng, LatLng]:
        s = self.segments[sid]
        return self.junctions[s.start].pos, self.junctions[s.end].pos

    def nearest_junction(self, p: LatLng) -> str:
        return min(self.junctions, key=lambda j: distance_m(self.junctions[j].pos, p))

    def match(self, p: LatLng, heading: float | None = None, max_off_m: float = 30.0) -> str | None:
        """Match a GPS point (and heading, if known) to the most likely segment."""
        best, best_score = None, float("inf")
        for sid, seg in self.segments.items():
            a, b = self.seg_line(sid)
            _, off, _ = Polyline([a, b]).project(p)
            if off > max_off_m:
                continue
            score = off
            if heading is not None:
                d = abs(heading - seg.bearing) % 360
                d = 360 - d if d > 180 else d
                score += d  # wrong direction scores badly
            if score < best_score:
                best, best_score = sid, score
        return best


# Pilot city: a 6 x 6 grid around Hyderabad, junctions about 400 m apart.
ORIGIN: LatLng = (17.4300, 78.4400)
GRID = 6
SPACING_M = 400.0
MAIN_ROADS = {0, 2, 5}  # rows/columns that are arterial roads
POLICE_POSTS = {"J2_2", "J2_4", "J4_2", "J3_5"}  # 3 to 5 pilot junctions


def build_pilot_network() -> RoadNetwork:
    net = RoadNetwork()
    for r in range(GRID):
        for c in range(GRID):
            jid = f"J{r}_{c}"
            pos = offset(ORIGIN, c * SPACING_M, -r * SPACING_M)
            net.add_junction(Junction(jid, pos, jid in POLICE_POSTS, f"Junction {r}-{c}"))
    for r in range(GRID):
        for c in range(GRID):
            if c + 1 < GRID:
                ff = 50.0 if r in MAIN_ROADS else 30.0
                net.add_road(f"J{r}_{c}", f"J{r}_{c+1}", ff, f"Row {r} Road")
            if r + 1 < GRID:
                ff = 50.0 if c in MAIN_ROADS else 30.0
                net.add_road(f"J{r}_{c}", f"J{r+1}_{c}", ff, f"Column {c} Road")
    return net
