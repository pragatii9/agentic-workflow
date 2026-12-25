"""Calendar-aware planner.

Fixed-time events are locked first. Floating tasks are then placed into the remaining working-hour gaps in
score order, split into blocks of at most 2 hours. A task whose last block ends after its deadline is flagged at risk.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from ..models import Task, get_prefs
from ..timeutil import iso, local_to_utc, parse_iso, round_up, to_local

MIN_GAP = timedelta(minutes=15)
MAX_BLOCK = 120  # minutes


@dataclass
class PlanResult:
    blocks: dict[int, list[tuple[datetime, datetime]]] = field(default_factory=dict)
    at_risk: set[int] = field(default_factory=set)
    deferred: list[Task] = field(default_factory=list)
    free_min: int = 0
    work_min: int = 0
    gaps: list[tuple[datetime, datetime]] = field(default_factory=list)  # gaps before placing tasks
    conflicts: list[tuple[int, int]] = field(default_factory=list)


def _clock(hours: float) -> time:
    return time(int(hours), int(round((hours % 1) * 60)) % 60)


def build_gaps(user, now: datetime, fixed: list[Task], days: int = 7) -> list[tuple[datetime, datetime]]:
    prefs = get_prefs(user)
    tzname = user.timezone
    local_now = to_local(now, tzname)
    gaps: list[list[datetime]] = []
    for d in range(days):
        day = local_now.date() + timedelta(days=d)
        if prefs.get("skip_weekends") and day.weekday() >= 5:
            continue
        s = local_to_utc(datetime.combine(day, _clock(prefs["work_start"])), tzname)
        e = local_to_utc(datetime.combine(day, _clock(prefs["work_end"])), tzname)
        s = max(s, round_up(now, 5))
        if e - s >= MIN_GAP:
            gaps.append([s, e])

    for ev in sorted((f for f in fixed if f.starts_at and f.ends_at), key=lambda f: f.starts_at):
        out: list[list[datetime]] = []
        for g in gaps:
            if ev.ends_at <= g[0] or ev.starts_at >= g[1]:
                out.append(g)
                continue
            if ev.starts_at > g[0]:
                out.append([g[0], ev.starts_at])
            if ev.ends_at < g[1]:
                out.append([ev.ends_at, g[1]])
        gaps = out
    return [(a, b) for a, b in gaps if b - a >= MIN_GAP]


def find_conflicts(fixed: list[Task]) -> list[tuple[int, int]]:
    ev = sorted((f for f in fixed if f.starts_at and f.ends_at), key=lambda f: f.starts_at)
    out = []
    for i, a in enumerate(ev):
        for b in ev[i + 1:]:
            if b.starts_at >= a.ends_at:
                break
            out.append((a.id, b.id))
    return out


def plan(user, now: datetime, floating: list[Task], fixed: list[Task], days: int = 7) -> PlanResult:
    res = PlanResult()
    res.gaps = build_gaps(user, now, fixed, days)
    res.free_min = int(sum((b - a).total_seconds() for a, b in res.gaps) // 60)
    res.work_min = sum(t.effort_min for t in floating)
    res.conflicts = find_conflicts(fixed)

    remaining = [list(g) for g in res.gaps]
    for t in sorted(floating, key=lambda x: x.score, reverse=True):
        need = max(5, t.effort_min)
        blocks: list[tuple[datetime, datetime]] = []
        guard = 0
        while need > 0 and guard < 12:
            guard += 1
            want = min(need, MAX_BLOCK)
            # earliest gap that holds the block; for the last small remainder accept any gap >= 15 min
            gap = next((g for g in remaining if (g[1] - g[0]) >= timedelta(minutes=min(want, 30)) and (g[1] - g[0]) >= MIN_GAP), None)
            if gap is None:
                break
            take = min(want, int((gap[1] - gap[0]).total_seconds() // 60))
            start, end = gap[0], gap[0] + timedelta(minutes=take)
            blocks.append((start, end))
            gap[0] = end
            need -= take
            remaining = [g for g in remaining if g[1] - g[0] >= MIN_GAP]
        if need > 0 or not blocks:
            res.deferred.append(t)
        if blocks:
            res.blocks[t.id] = blocks
            if t.due_at and blocks[-1][1] > t.due_at:
                res.at_risk.add(t.id)
        elif t.due_at:
            res.at_risk.add(t.id)
    return res


def apply_plan(floating: list[Task], res: PlanResult) -> list[tuple[Task, datetime | None, datetime | None]]:
    """Write blocks onto tasks. Returns [(task, old_first_start, new_first_start)] for tasks whose slot changed."""
    moves = []
    for t in floating:
        old = parse_iso((t.plan_blocks or [[None]])[0][0]) if t.plan_blocks else None
        blocks = res.blocks.get(t.id, [])
        t.plan_blocks = [[iso(a), iso(b)] for a, b in blocks]
        t.at_risk = t.id in res.at_risk
        new = blocks[0][0] if blocks else None
        if old != new:
            moves.append((t, old, new))
    return moves
