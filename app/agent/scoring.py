"""Deterministic prioritizer. The LLM supplies inputs (importance, deadlines); this code ranks them.

score = 100 * (w_u*urgency + w_i*importance + w_b*blocking + w_s*staleness + w_e*effort_fit) / sum(w)
Every task carries `chips` (short reasons) and a `breakdown` (points per factor) so the ranking is explainable.
"""
from __future__ import annotations

import math
from datetime import datetime

from ..models import Task
from ..timeutil import fmt_when, human_delta

FLOATING_CAP = 91.0  # imminent fixed-time events (92-99) always outrank floating work


def effective_importance(t: Task, prefs: dict) -> float:
    if t.importance_user:
        return float(t.importance_user)
    boost = prefs.get("sender_weight", {}).get((t.person_email or "").lower(), 0.0)
    return max(1.0, min(5.0, t.importance + boost))


def _chip(text: str, tone: str = "info") -> dict:
    return {"t": text, "tone": tone}


def score_task(t: Task, now: datetime, prefs: dict, tzname: str, next_gap_min: int | None = None) -> tuple[float, list[dict], list[dict]]:
    w = prefs["weights"]
    imp = effective_importance(t, prefs)
    chips: list[dict] = []

    ref = t.starts_at if (t.fixed_time and t.starts_at) else t.due_at
    in_progress = bool(t.fixed_time and t.starts_at and t.ends_at and t.starts_at <= now < t.ends_at)

    # urgency
    if ref is None:
        urgency = 0.12
    else:
        hours = (ref - now).total_seconds() / 3600
        urgency = 1.0 if (hours <= 0 or in_progress) else max(0.08, math.exp(-hours / 48))
        if in_progress:
            chips.append(_chip("Happening now", "danger"))
        elif t.fixed_time:
            tone = "danger" if hours < 1 else "warn" if hours < 3 else "info"
            chips.append(_chip(f"Starts in {human_delta(hours * 3600)}" if hours < 24 else f"Meeting {fmt_when(ref, tzname, now)}", tone))
        elif hours <= 0:
            chips.append(_chip(f"Overdue {human_delta(hours * 3600)}", "danger"))
        elif hours < 6:
            chips.append(_chip(f"Due in {human_delta(hours * 3600)}", "danger"))
        elif hours < 30:
            chips.append(_chip(f"Due {fmt_when(ref, tzname, now)}", "warn"))
        else:
            chips.append(_chip(f"Due {fmt_when(ref, tzname, now)}", "info" if hours < 24 * 4 else "muted"))

    imp_n = (imp - 1) / 4
    if imp >= 4 and not t.waiting_on_me:
        chips.append(_chip("High importance", "warn"))

    blocking = 1.0 if t.waiting_on_me else 0.0
    staleness = 0.0
    if t.waiting_on_me and t.last_inbound_at:
        waited = (now - t.last_inbound_at).total_seconds()
        staleness = min(1.0, waited / (48 * 3600))
        if waited > 6 * 3600:
            chips.append(_chip(f"{t.person or 'They'} waiting {human_delta(waited)}", "warn" if (waited > 24 * 3600 or imp >= 4) else "info"))
        else:
            chips.append(_chip(f"{t.person or 'Someone'} is waiting", "warn" if imp >= 4 else "info"))

    if t.fixed_time:
        effort_fit = 1.0
    elif t.effort_min <= 5:
        effort_fit = 1.0
        chips.append(_chip(f"Quick win · {t.effort_min} min", "ok"))
    elif next_gap_min is None:
        effort_fit = 0.5
    elif t.effort_min <= next_gap_min:
        effort_fit = 0.9
    else:
        effort_fit = 0.3

    parts = {
        "Urgency": (w["urgency"], urgency),
        "Importance": (w["importance"], imp_n),
        "Someone is waiting": (w["blocking"], blocking),
        "Waiting time": (w["staleness"], staleness),
        "Fits your next gap": (w["effort_fit"], effort_fit),
    }
    total_w = sum(v[0] for v in parts.values()) or 1.0
    breakdown = [
        {"name": name, "value": round(val, 2), "points": round(100 * wt * val / total_w, 1)}
        for name, (wt, val) in parts.items()
    ]
    score = round(sum(b["points"] for b in breakdown), 1)

    if t.fixed_time and ref is not None:
        hours = (ref - now).total_seconds() / 3600
        if in_progress:
            score = 99.0
        elif 0 < hours <= 3:
            score = round(92 + (3 - hours) / 3 * 7, 1)
        else:
            score = min(score, FLOATING_CAP - 1)
    else:
        score = min(score, FLOATING_CAP)

    return score, chips, breakdown


def explain(t: Task) -> str:
    """One plain-English sentence for the top card: why this, why now."""
    top = sorted(t.breakdown or [], key=lambda b: b["points"], reverse=True)[:2]
    names = [b["name"].lower() for b in top if b["points"] > 5]
    chips = [c["t"] for c in (t.score_reason or [])[:2]]
    bits = " and ".join(chips) if chips else "it is your best use of the next block"
    if names:
        return f"{bits}. Biggest drivers: {', '.join(names)}."
    return f"{bits}."
