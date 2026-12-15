"""Who should hear about an ambulance: drivers ahead on the route and police at junctions."""
from __future__ import annotations

from .geo import LatLng, Polyline, heading_diff

AHEAD_M = 500
NEAR_LINE_M = 25
MAX_HEADING_DIFF = 45
POLICE_LEAD_S = 90


def driver_should_alert(route: Polyline, ambulance_along_m: float, driver_pos: LatLng,
                        driver_heading: float, already_alerted: bool) -> bool:
    if already_alerted:
        return False
    along, off, line_bearing = route.project(driver_pos)
    ahead = along - ambulance_along_m
    return (
        0 < ahead <= AHEAD_M
        and off <= NEAR_LINE_M
        and heading_diff(driver_heading, line_bearing) < MAX_HEADING_DIFF
    )


def junction_etas(route_junctions: list[str], segment_s: list[float], first_segment_left_s: float) -> dict[str, float]:
    """Seconds until the ambulance reaches each upcoming junction of its route.

    route_junctions[0] is the junction the ambulance is driving towards and
    first_segment_left_s the time left to reach it.
    """
    etas, t = {}, first_segment_left_s
    for i, j in enumerate(route_junctions):
        if j not in etas:
            etas[j] = t
        if i < len(segment_s):
            t += segment_s[i]
    return etas


def police_to_notify(etas: dict[str, float], police_posts: set[str], notified: set[str]) -> list[str]:
    return [j for j, eta in etas.items() if j in police_posts and j not in notified and eta <= POLICE_LEAD_S]
