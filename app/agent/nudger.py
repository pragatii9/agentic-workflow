"""Watches for dropped balls.

1. You owe a reply: an inbound message needs an answer and N hours have passed -> alert + draft ready.
2. They owe you a reply: you asked something, nothing came back for M hours -> follow-up task + draft ready.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from ..models import Activity, Draft, Routine, Signal, Task, User, get_prefs
from ..notify import notify
from ..timeutil import human_delta, iso, utcnow
from . import actions, drafter, scoring
from .common import LIVE, OPEN, log_activity, skill_mode
from .extractor import REQUEST_RE, clean_subject
from .pipeline import _task_signals

log = logging.getLogger("pilot.nudger")


def _recently_nudged(db, task: Task, now: datetime, hours: int = 12) -> bool:
    return db.query(Activity).filter(Activity.task_id == task.id, Activity.action == "nudge",
                                     Activity.created_at > now - timedelta(hours=hours)).first() is not None


def _ensure_draft(db, user: User, task: Task) -> Draft | None:
    mode = skill_mode(db, user, "draft_reply")
    if mode not in ("draft", "auto"):
        return None
    d = db.query(Draft).filter_by(task_id=task.id, status="pending").first()
    if d:
        return d
    d = drafter.create_draft(db, user, task, _task_signals(db, task))
    if task.status == "active":
        task.status = "drafted"
    log_activity(db, user, "draft_created", f"Drafted a {'follow-up' if task.kind == 'followup' else 'reply'} for “{task.title}”",
                 "Prepared by the nudger so it is ready when you are.", task, undo={"op": "discard_draft", "draft_id": d.id})
    if mode == "auto":
        try:
            actions.save_draft(db, user, d, actor="agent")
        except Exception as exc:
            log.warning("auto-save draft failed: %s", exc)
    return d


def run_nudger(db, user: User, now: datetime | None = None, hours: float | None = None) -> dict:
    now = now or utcnow()
    prefs = get_prefs(user)
    routine = db.query(Routine).filter_by(user_id=user.id, key="nudge_unanswered").first()
    if (routine is not None and not routine.enabled) or skill_mode(db, user, "nudge_unanswered") is None:
        return {"nudged": 0, "followups": 0}
    hrs = hours or ((routine.trigger or {}).get("hours") if routine else None) or prefs["nudge_after_hours"]
    cutoff = now - timedelta(hours=hrs)

    nudged = 0
    owed = db.query(Task).filter(Task.user_id == user.id, Task.status.in_(LIVE), Task.waiting_on_me.is_(True),
                                 Task.kind == "reply", Task.fixed_time.is_(False), Task.last_inbound_at <= cutoff).all()
    for t in owed:
        if _recently_nudged(db, t, now):
            continue
        waited = (now - t.last_inbound_at).total_seconds()
        draft = _ensure_draft(db, user, t)
        important = scoring.effective_importance(t, prefs) >= 4
        notify(db, user, f"You haven't replied to {t.person or 'someone'} ({human_delta(waited)})",
               t.title + (" · Draft is ready to review." if draft else ""), kind="nudge", task_id=t.id, urgent=important)
        log_activity(db, user, "nudge", f"Reminded you to reply to {t.person or 'sender'}",
                     f"Waiting {human_delta(waited)}, past your {hrs:g}h threshold.", t)
        nudged += 1

    followups = _followups(db, user, now, prefs)
    if nudged or followups:
        db.flush()
    return {"nudged": nudged, "followups": followups}


def _followups(db, user: User, now: datetime, prefs: dict) -> int:
    fu_h = prefs["followup_after_hours"]
    sent = db.query(Signal).filter(Signal.user_id == user.id, Signal.direction == "outbound", Signal.type == "email",
                                   Signal.received_at <= now - timedelta(hours=fu_h),
                                   Signal.received_at >= now - timedelta(days=30)).order_by(Signal.received_at.asc()).all()
    latest: dict[str, Signal] = {}
    for s in sent:
        if s.thread_id:
            latest[s.thread_id] = s
    made = 0
    for thread, s in latest.items():
        if db.query(Signal).filter(Signal.user_id == user.id, Signal.thread_id == thread, Signal.direction != "outbound",
                                   Signal.received_at > s.received_at).first():
            continue
        if not (REQUEST_RE.search(s.snippet or "") or "?" in (s.snippet or "")):
            continue
        if db.query(Task).filter(Task.user_id == user.id, Task.thread_id == thread).first():
            continue  # already tracked (open, done, or an earlier follow-up)
        meta = s.meta or {}
        person = meta.get("to_name") or (meta.get("to") or "").split("@")[0].replace(".", " ").title() or "them"
        waited = (now - s.received_at).total_seconds()
        t = Task(user_id=user.id, title=f"Follow up with {person}: {clean_subject(s.subject) or 'your message'}",
                 summary="You asked something and haven't heard back.", kind="followup", status="waiting",
                 effort_min=5, importance=3, person=person, person_email=(meta.get("to") or "").lower(),
                 source=s.source, thread_id=thread, waiting_on_me=False, created_by="agent",
                 score_reason=[{"t": f"No reply in {human_delta(waited)}", "tone": "warn"}], labels=["Follow-up"])
        db.add(t)
        db.flush()
        d = _ensure_draft(db, user, t)
        log_activity(db, user, "followup_created", f"Waiting on {person}: “{clean_subject(s.subject)}”",
                     f"No reply for {human_delta(waited)}. I'll keep it in Waiting and drafted a nudge.", t)
        notify(db, user, f"No reply from {person} in {human_delta(waited)}", "Follow-up draft is ready." if d else clean_subject(s.subject),
               kind="nudge", task_id=t.id)
        made += 1
    return made
