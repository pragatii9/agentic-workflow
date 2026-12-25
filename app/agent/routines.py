"""Routines: scheduled (briefs) and signal-triggered (your own if-this-then-that rules)."""
from __future__ import annotations

from datetime import datetime, timedelta

from ..models import Routine, Signal, Task, User
from ..notify import notify
from ..timeutil import to_local, utcnow
from .brief import build_brief
from .common import log_activity


def run_scheduled(db, user: User, now: datetime | None = None) -> int:
    now = now or utcnow()
    local = to_local(now, user.timezone)
    ran = 0
    for r in db.query(Routine).filter_by(user_id=user.id, enabled=True).all():
        trig = r.trigger or {}
        if trig.get("type") != "schedule":
            continue
        if local.weekday() not in trig.get("days", list(range(7))):
            continue
        try:
            hh, mm = (int(x) for x in trig.get("at", "08:00").split(":"))
        except ValueError:
            continue
        due_local = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if local < due_local or local - due_local > timedelta(hours=6):
            continue
        if r.last_run_at and to_local(r.last_run_at, user.timezone) >= due_local:
            continue
        if (r.action or {}).get("type") == "brief":
            b = build_brief(db, user, (r.action or {}).get("value", "morning"), now)
            notify(db, user, b["headline"], " · ".join(b["lines"][:3]), kind="brief")
            log_activity(db, user, "brief", r.name, b["headline"])
        r.last_run_at = now
        ran += 1
    if ran:
        db.commit()
    return ran


def matching_routines(db, user: User, sig: Signal) -> list[Routine]:
    out = []
    for r in db.query(Routine).filter_by(user_id=user.id, enabled=True).all():
        t = r.trigger or {}
        if t.get("type") != "signal":
            continue
        who = f"{sig.sender} {sig.sender_name}".lower()
        if t.get("from_contains") and t["from_contains"].lower() not in who:
            continue
        if t.get("subject_contains") and t["subject_contains"].lower() not in (sig.subject or "").lower():
            continue
        if t.get("source") and t["source"] != sig.source:
            continue
        if not any(t.get(k) for k in ("from_contains", "subject_contains", "source")):
            continue  # an empty rule would match everything
        out.append(r)
    return out


def apply_signal_routines(db, user: User, sig: Signal, task: Task) -> tuple[list[str], bool]:
    """Returns (names of routines applied, force_draft)."""
    applied, force_draft = [], False
    for r in matching_routines(db, user, sig):
        a = r.action or {}
        kind = a.get("type")
        if kind == "set_importance":
            task.importance_user = max(1, min(5, int(a.get("value", 5))))
        elif kind == "add_label":
            lab = str(a.get("value", "")).strip()
            if lab and lab not in (task.labels or []):
                task.labels = [*(task.labels or []), lab]
        elif kind == "draft_reply":
            force_draft = True
        elif kind == "notify":
            notify(db, user, a.get("value") or f"Rule “{r.name}” matched", task.title, kind="info", task_id=task.id)
        else:
            continue
        r.last_run_at = utcnow()
        applied.append(r.name)
        log_activity(db, user, "routine", f"Rule “{r.name}” applied to “{task.title}”", "", task)
    return applied, force_draft
