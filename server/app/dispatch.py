"""Triage, ambulance assignment and hospital ranking."""
from __future__ import annotations

from dataclasses import dataclass, field

from .geo import LatLng


@dataclass
class Triage:
    answered: bool = True
    conscious: bool | None = None
    breathing: bool | None = None
    bleeding: bool | None = None
    chest_pain: bool | None = None


def assess(t: Triage) -> dict:
    """Map the dispatcher's call-back answers to priority, crew type and specialty.

    No answer or an unclear case is treated as an emergency. This is a routing aid,
    not a diagnosis: a doctor confirms the care needed.
    """
    unclear = not t.answered or None in (t.conscious, t.breathing)
    critical = unclear or t.conscious is False or t.breathing is False or bool(t.chest_pain)
    if t.chest_pain:
        specialty = "cardiology"
    elif t.bleeding:
        specialty = "trauma"
    elif unclear or t.conscious is False or t.breathing is False:
        specialty = "emergency"
    else:
        specialty = "general"
    return {
        "priority": "critical" if critical else ("urgent" if t.bleeding else "standard"),
        "needs": "ALS" if critical else "BLS",
        "specialty": specialty,
        "unclear": unclear,
    }


@dataclass
class Ambulance:
    id: str
    vehicle_no: str
    type: str          # "ALS" (advanced) or "BLS" (basic)
    pos: LatLng
    crew_phone: str
    status: str = "available"   # available, busy
    heading: float = 0.0
    last_update: float = 0.0
    live_gps: bool = False      # a real crew phone sends positions; the simulation leaves it alone


@dataclass
class Hospital:
    id: str
    name: str
    junction: str
    specialties: set[str]
    free_beds: int
    waiting_s: float = 300.0      # typical time from arrival to being seen
    beds_updated: float = 0.0
    phone: str = ""
    accepted: set[str] = field(default_factory=set)


def suitable(amb: Ambulance, needs: str) -> bool:
    return amb.status == "available" and (needs == "BLS" or amb.type == "ALS")


def rank_hospitals(hospitals: list[Hospital], specialty: str, travel_s: dict[str, float], now: float,
                   stale_after_s: float = 1800) -> list[dict]:
    """Rank by specialty, free bed and travel plus waiting time."""
    out = []
    for h in hospitals:
        if h.id not in travel_s:
            continue
        has_spec = specialty in h.specialties or specialty == "general"
        total = travel_s[h.id] + h.waiting_s
        out.append({
            "hospital": h.id,
            "name": h.name,
            "has_specialty": has_spec,
            "free_beds": h.free_beds,
            "travel_s": round(travel_s[h.id]),
            "waiting_s": round(h.waiting_s),
            "total_s": round(total),
            "beds_age_s": round(now - h.beds_updated),
            "beds_stale": now - h.beds_updated > stale_after_s,
        })
    # Suitable ones first (specialty and a free bed), then by total time.
    out.sort(key=lambda r: (not (r["has_specialty"] and r["free_beds"] > 0), not r["has_specialty"], r["total_s"]))
    return out
