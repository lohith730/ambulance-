"""Small geometry helpers. Positions are (lat, lng) in degrees; distances in metres."""
from __future__ import annotations

import math

EARTH_R = 6_371_000.0

LatLng = tuple[float, float]


def distance_m(a: LatLng, b: LatLng) -> float:
    lat1, lng1 = map(math.radians, a)
    lat2, lng2 = map(math.radians, b)
    dlat, dlng = lat2 - lat1, lng2 - lng1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(h))


def bearing_deg(a: LatLng, b: LatLng) -> float:
    """Compass bearing from a to b, 0 = north, clockwise."""
    lat1, lng1 = map(math.radians, a)
    lat2, lng2 = map(math.radians, b)
    dlng = lng2 - lng1
    x = math.sin(dlng) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlng)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def heading_diff(a: float, b: float) -> float:
    """Smallest angle between two headings, 0..180."""
    d = abs(a - b) % 360
    return 360 - d if d > 180 else d


def to_xy(p: LatLng, origin: LatLng) -> tuple[float, float]:
    """Local flat projection in metres (fine for a city-sized area)."""
    x = math.radians(p[1] - origin[1]) * EARTH_R * math.cos(math.radians(origin[0]))
    y = math.radians(p[0] - origin[0]) * EARTH_R
    return x, y


def offset(p: LatLng, east_m: float, north_m: float) -> LatLng:
    lat = p[0] + math.degrees(north_m / EARTH_R)
    lng = p[1] + math.degrees(east_m / (EARTH_R * math.cos(math.radians(p[0]))))
    return lat, lng


def interpolate(a: LatLng, b: LatLng, f: float) -> LatLng:
    return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f


class Polyline:
    """A route line with cumulative distances, for projecting points onto it."""

    def __init__(self, points: list[LatLng]):
        if len(points) < 2:
            points = list(points) * 2 if points else [(0.0, 0.0), (0.0, 0.0)]
        self.points = points
        self.cum = [0.0]
        for a, b in zip(points, points[1:]):
            self.cum.append(self.cum[-1] + distance_m(a, b))

    @property
    def length(self) -> float:
        return self.cum[-1]

    def project(self, p: LatLng) -> tuple[float, float, float]:
        """Return (distance along line, distance from line, line bearing there)."""
        origin = self.points[0]
        px, py = to_xy(p, origin)
        best = (float("inf"), 0.0, 0.0)
        for i, (a, b) in enumerate(zip(self.points, self.points[1:])):
            ax, ay = to_xy(a, origin)
            bx, by = to_xy(b, origin)
            dx, dy = bx - ax, by - ay
            seg2 = dx * dx + dy * dy
            t = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
            cx, cy = ax + t * dx, ay + t * dy
            off = math.hypot(px - cx, py - cy)
            if off < best[0]:
                along = self.cum[i] + t * (self.cum[i + 1] - self.cum[i])
                best = (off, along, bearing_deg(a, b) if seg2 else 0.0)
        off, along, brg = best
        return along, off, brg

    def point_at(self, along: float) -> LatLng:
        along = max(0.0, min(self.length, along))
        for i in range(len(self.points) - 1):
            if self.cum[i + 1] >= along:
                span = self.cum[i + 1] - self.cum[i]
                f = 0.0 if span == 0 else (along - self.cum[i]) / span
                return interpolate(self.points[i], self.points[i + 1], f)
        return self.points[-1]
