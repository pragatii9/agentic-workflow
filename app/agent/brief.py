"""Morning / evening / weekly briefs."""
from __future__ import annotations

from datetime import datetime, timedelta

from ..models import Draft, Task, User
from ..timeutil import fmt_when, local_to_utc, to_local, utcnow
from .common import LIVE


def build_brief(db, user: User, kind: str = "morning", now: datetime | None = None) -> dict:
    now = now or utcnow()
    tz = user.timezone
    local = to_local(now, tz)
    day_start = local_to_utc(datetime.combine(local.date(), datetime.min.time()), tz)
    day_end = day_start + timedelta(days=1)

    live = db.query(Task).filter(Task.user_id == user.id, Task.status.in_(LIVE)).order_by(Task.score.desc()).all()
    meetings = [t for t in live if t.fixed_time and t.starts_at and now <= t.starts_at < day_end]
    overdue = [t for t in live if not t.fixed_time and t.due_at and t.due_at < now]
    owed = [t for t in live if t.waiting_on_me and not t.fixed_time]
    drafts = db.query(Draft).filter_by(user_id=user.id, status="pending").count()
    top = [t for t in live if not t.fixed_time][:3]

    lines: list[str] = []
    if kind == "evening":
        done_today = db.query(Task).filter(Task.user_id == user.id, Task.status == "done", Task.done_at >= day_start).count()
        headline = f"Today you finished {done_today} task{'s' if done_today != 1 else ''}. {len([t for t in live if not t.fixed_time])} still open."
        lines += [f"Tomorrow starts with: {top[0].title}" if top else "Nothing urgent for tomorrow."]
    elif kind == "weekly":
        week_ago = now - timedelta(days=7)
        done_week = db.query(Task).filter(Task.user_id == user.id, Task.status == "done", Task.done_at >= week_ago).count()
        due_next = [t for t in live if t.due_at and now <= t.due_at < now + timedelta(days=7) and not t.fixed_time]
        headline = f"This week: {done_week} done. Next week: {len(due_next)} deadlines."
        lines += [f"{t.title} ({fmt_when(t.due_at, tz, now)})" for t in due_next[:5]]
    else:
        headline = f"{len(meetings)} meeting{'s' if len(meetings) != 1 else ''} today, {len(owed)} {'person is' if len(owed) == 1 else 'people are'} waiting on you."
        if top:
            lines.append(f"Start with: {top[0].title}")
        lines += [f"{fmt_when(m.starts_at, tz, now)}: {m.title}" for m in meetings[:3]]
    if overdue:
        lines.append(f"{len(overdue)} overdue: " + ", ".join(t.title for t in overdue[:2]))
    if drafts:
        lines.append(f"{drafts} draft{'s' if drafts != 1 else ''} ready for your review")

    return {"kind": kind, "headline": headline, "lines": lines,
            "top": [{"id": t.id, "title": t.title, "score": t.score, "chips": t.score_reason} for t in top]}
