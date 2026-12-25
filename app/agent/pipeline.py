"""The agent loop: ingest signals -> extract -> merge into tasks -> score -> plan -> act -> notify.

Everything that changes your list goes through here, so one new signal (an email, a calendar change, a pasted
WhatsApp message) re-ranks and re-plans the whole day.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..events import broker
from ..models import Draft, Signal, Task, TaskSignal, User, get_prefs
from ..notify import notify
from ..timeutil import fmt_when, iso, parse_iso, to_local, utcnow
from . import actions, drafter, extractor, planner, scoring
from .common import LIVE, OPEN, log_activity, skill_mode
from .extractor import Extraction
from .routines import apply_signal_routines

log = logging.getLogger("pilot.pipeline")

SIGNAL_FIELDS = ("source", "account", "type", "external_id", "thread_id", "direction", "sender", "sender_name",
                 "subject", "snippet", "labels", "meta", "received_at", "starts_at", "ends_at")


# --------------------------------------------------------------------------- ingest

def ingest(db, user: User, items: list[dict]) -> list[Signal]:
    """Store new signals. Calendar events that changed (moved, retitled, cancelled) are updated and re-processed."""
    out: list[Signal] = []
    for it in items:
        data = {k: it.get(k) for k in SIGNAL_FIELDS if k in it}
        data.setdefault("labels", [])
        data.setdefault("meta", {})
        data["received_at"] = data.get("received_at") or utcnow()
        existing = db.query(Signal).filter_by(user_id=user.id, source=data["source"], external_id=data["external_id"]).first()
        if existing:
            if data["type"] == "event":
                changed = (existing.starts_at != data.get("starts_at") or existing.ends_at != data.get("ends_at")
                           or existing.subject != data.get("subject")
                           or (existing.meta or {}).get("status") != (data.get("meta") or {}).get("status"))
                if changed:
                    for k, v in data.items():
                        setattr(existing, k, v)
                    existing.processed = False
                    out.append(existing)
            continue
        sig = Signal(user_id=user.id, created_at=utcnow(), **data)
        db.add(sig)
        out.append(sig)
    db.flush()
    if out:
        broker.publish(user.id, "signals", {"count": len(out)})
    return out


# --------------------------------------------------------------------------- per-signal processing

@dataclass
class Batch:
    created: list[tuple[Task, Signal, Extraction]] = field(default_factory=list)
    updated: list[tuple[Task, Signal]] = field(default_factory=list)
    ignored: int = 0
    resolved: int = 0
    moves: list[dict] = field(default_factory=list)


def _link(db, task: Task, sig: Signal) -> None:
    if not db.get(TaskSignal, (task.id, sig.id)):
        db.add(TaskSignal(task_id=task.id, signal_id=sig.id))


def _thread_context(db, user: User, sig: Signal) -> list[str]:
    if not sig.thread_id:
        return []
    rows = db.query(Task).filter(Task.user_id == user.id, Task.thread_id == sig.thread_id, Task.status.in_(OPEN)).all()
    return [f"task {t.id}: {t.title} ({t.kind})" for t in rows]


def _find_mergeable(db, user: User, sig: Signal, ext: Extraction) -> Task | None:
    if not sig.thread_id or ext.kind == "meeting":
        return None
    comms = {"reply", "deliverable", "followup"}
    for t in db.query(Task).filter(Task.user_id == user.id, Task.thread_id == sig.thread_id,
                                   Task.status.in_(OPEN)).order_by(Task.id.desc()):
        if t.kind == "meeting":
            continue
        if t.kind == ext.kind or ({t.kind, ext.kind} <= comms):
            return t
    return None


def _resolve_replies(db, user: User, sig: Signal) -> int:
    """You answered a thread yourself, so the 'reply to X' tasks on it are finished."""
    n = 0
    if not sig.thread_id:
        return 0
    for t in db.query(Task).filter(Task.user_id == user.id, Task.thread_id == sig.thread_id,
                                   Task.kind == "reply", Task.status.in_(OPEN)):
        prev = t.status
        t.status, t.done_at = "done", utcnow()
        for d in db.query(Draft).filter_by(task_id=t.id, status="pending"):
            d.status = "superseded"
        log_activity(db, user, "auto_done", f"Marked “{t.title}” done", "You replied on this thread.", t,
                     undo={"op": "set_status", "task_id": t.id, "status": prev})
        n += 1
    return n


def _wake_on_reply(db, user: User, sig: Signal) -> None:
    if sig.direction == "outbound":
        return
    who = f"{sig.sender} {sig.sender_name}".lower()
    for t in db.query(Task).filter_by(user_id=user.id, status="snoozed").all():
        trig = t.snooze_trigger or {}
        if trig.get("type") == "reply_from" and trig.get("person", "").lower() in who and trig.get("person"):
            t.status, t.snoozed_until, t.snooze_trigger = "active", None, None
            log_activity(db, user, "unsnoozed", f"Woke “{t.title}”", f"{sig.sender_name or sig.sender} replied.", t)
            notify(db, user, f"{sig.sender_name or sig.sender} replied", t.title, kind="info", task_id=t.id)


def _apply_ext(task: Task, ext: Extraction, sig: Signal, merging: bool) -> None:
    if merging:
        if ext.due_at and (task.due_at is None or ext.due_at < task.due_at):
            task.due_at = ext.due_at
        task.importance = max(task.importance, ext.importance)
        task.labels = list(dict.fromkeys([*(task.labels or []), *ext.labels]))[:5]
        task.summary = ext.summary or task.summary
        task.waiting_on_me = task.waiting_on_me or ext.waiting_on_me
        if task.kind == "followup" or (task.kind == "reply" and ext.kind == "deliverable"):
            task.kind, task.title = ext.kind, ext.title or task.title
            task.effort_min = max(task.effort_min, ext.effort_min)
        if task.status == "waiting":
            task.status = "active"
    else:
        task.title, task.summary, task.kind = ext.title, ext.summary, ext.kind
        task.due_at, task.effort_min, task.importance = ext.due_at, ext.effort_min, ext.importance
        task.labels, task.waiting_on_me = ext.labels, ext.waiting_on_me
    if ext.fixed_time:
        task.fixed_time, task.starts_at, task.ends_at = True, ext.starts_at, ext.ends_at
        task.due_at = ext.starts_at
        task.effort_min = max(15, int((ext.ends_at - ext.starts_at).total_seconds() // 60)) if ext.ends_at and ext.starts_at else task.effort_min
    if sig.direction != "outbound" and sig.type != "event":
        task.last_inbound_at = sig.received_at
    if ext.person and not task.person:
        task.person = ext.person
    if sig.sender and not task.person_email and sig.direction != "self":
        task.person_email = sig.sender.lower()


def process_signal(db, user: User, sig: Signal, batch: Batch, now: datetime) -> None:
    meta = sig.meta or {}
    _wake_on_reply(db, user, sig)

    if sig.direction == "outbound":
        n = _resolve_replies(db, user, sig)
        sig.processed, sig.outcome = True, ("resolved" if n else "ignored")
        sig.outcome_reason = "You replied, so the open reply task was closed." if n else "Sent by you."
        batch.resolved += n
        return

    if sig.type == "event" and meta.get("status") == "cancelled":
        t = db.query(Task).filter_by(user_id=user.id, source=sig.source, external_id=sig.external_id).first()
        sig.processed = True
        if t and t.status in OPEN:
            t.status = "cancelled"
            sig.outcome, sig.outcome_task_id, sig.outcome_reason = "task_updated", t.id, "Meeting cancelled."
            log_activity(db, user, "cancelled", f"“{t.title}” was cancelled", "I freed that time and re-planned around it.", t)
            batch.updated.append((t, sig))
        else:
            sig.outcome, sig.outcome_reason = "ignored", "Cancelled event with nothing scheduled."
        return

    ext = extractor.extract(sig, user, _thread_context(db, user, sig), now)
    sig.processed = True
    sig.outcome_reason = ext.reason

    if ext.action != "task":
        sig.outcome = "ignored"
        batch.ignored += 1
        return
    if ext.kind == "meeting" and ext.ends_at and ext.ends_at < now:
        sig.outcome, sig.outcome_reason = "ignored", "That meeting is already over."
        batch.ignored += 1
        return

    task = None
    if sig.type == "event":
        task = db.query(Task).filter_by(user_id=user.id, source=sig.source, external_id=sig.external_id).first()
        merging = False
    else:
        task = _find_mergeable(db, user, sig, ext)
        merging = task is not None

    if task is None:
        task = Task(user_id=user.id, source=sig.source, thread_id=sig.thread_id, status="active", created_by="agent",
                    external_id=sig.external_id if sig.type == "event" else "", created_at=utcnow())
        db.add(task)
        _apply_ext(task, ext, sig, merging=False)
        db.flush()
        _link(db, task, sig)
        sig.outcome, sig.outcome_task_id = "task_created", task.id
        log_activity(db, user, "task_created", f"Added “{task.title}”", ext.reason, task,
                     undo={"op": "cancel_task", "task_id": task.id})
        batch.created.append((task, sig, ext))
    else:
        was_fixed = (task.starts_at, task.ends_at)
        _apply_ext(task, ext, sig, merging=merging)
        if sig.type == "event" and task.status in ("done", "cancelled"):
            task.status = "active"  # event came back
        _link(db, task, sig)
        sig.outcome, sig.outcome_task_id = "task_updated", task.id
        what = "rescheduled" if (task.fixed_time and was_fixed != (task.starts_at, task.ends_at)) else "updated"
        log_activity(db, user, "task_updated", f"{what.capitalize()} “{task.title}”", ext.reason, task)
        batch.updated.append((task, sig))

    applied, force_draft = apply_signal_routines(db, user, sig, task)
    maybe_auto_draft(db, user, task, now, force=force_draft)


def maybe_auto_draft(db, user: User, task: Task, now: datetime, force: bool = False) -> Draft | None:
    """Prepare the first response automatically when it matters: deadline soon, high importance, or a deliverable."""
    mode = skill_mode(db, user, "draft_reply")
    if mode not in ("draft", "auto") or task.kind not in ("reply", "deliverable") or not task.waiting_on_me:
        return None
    if db.query(Draft).filter_by(task_id=task.id, status="pending").first():
        return None
    prefs = get_prefs(user)
    important = scoring.effective_importance(task, prefs) >= 4
    soon = task.due_at is not None and task.due_at - now < timedelta(hours=72)
    if not (force or important or soon or task.kind == "deliverable"):
        return None
    sigs = _task_signals(db, task)
    d = drafter.create_draft(db, user, task, sigs)
    if task.status == "active":
        task.status = "drafted"
    log_activity(db, user, "draft_created", f"Drafted a {'first draft' if task.kind == 'deliverable' else 'reply'} for “{task.title}”",
                 f"{'Deliverable with a deadline' if task.kind == 'deliverable' else 'Important or time-sensitive'}; saved as a draft, not sent.",
                 task, undo={"op": "discard_draft", "draft_id": d.id})
    if mode == "auto":
        try:
            actions.save_draft(db, user, d, actor="agent")
        except Exception as exc:
            log.warning("auto-save draft failed: %s", exc)
    return d


def _task_signals(db, task: Task) -> list[Signal]:
    ids = [r.signal_id for r in db.query(TaskSignal).filter_by(task_id=task.id)]
    sigs = db.query(Signal).filter(Signal.id.in_(ids)).all() if ids else []
    if task.thread_id:  # include your own sent messages on the thread for context
        extra = db.query(Signal).filter_by(user_id=task.user_id, thread_id=task.thread_id).all()
        sigs = list({s.id: s for s in [*sigs, *extra]}.values())
    return sorted(sigs, key=lambda s: s.received_at or utcnow())


# --------------------------------------------------------------------------- batch processing and refresh

def process_pending(db, user: User, now: datetime | None = None) -> dict:
    now = now or utcnow()
    pending = db.query(Signal).filter_by(user_id=user.id, processed=False).order_by(Signal.received_at.asc()).all()
    if not pending:
        return {"processed": 0, "created": 0, "updated": 0, "ignored": 0}
    batch = Batch()
    for sig in pending:
        try:
            process_signal(db, user, sig, batch, now)
        except Exception as exc:  # one bad message must never stall the queue
            log.exception("signal %s failed", sig.id)
            sig.processed, sig.outcome, sig.outcome_reason = True, "error", str(exc)[:300]
    db.flush()
    result = refresh(db, user, reason="new signals", announce=True, now=now)
    batch.moves = result["moves"]
    announce_batch(db, user, batch, now)
    db.commit()
    broker.publish(user.id, "task_changed", {"reason": "signals"})
    return {"processed": len(pending), "created": len(batch.created), "updated": len(batch.updated),
            "ignored": batch.ignored, "resolved": batch.resolved}


def announce_batch(db, user: User, batch: Batch, now: datetime) -> None:
    prefs = get_prefs(user)
    if len(batch.created) > 5:
        notify(db, user, f"Pilot sorted {len(batch.created) + len(batch.updated) + batch.ignored} new items",
               f"{len(batch.created)} new tasks, {batch.ignored} ignored. Top priority is on your Now screen.", kind="info")
        return
    for task, sig, ext in batch.created:
        draft = db.query(Draft).filter_by(task_id=task.id, status="pending").first()
        soon_h = ((task.starts_at or task.due_at) - now).total_seconds() / 3600 if (task.starts_at or task.due_at) else 999
        if task.fixed_time:
            if sig.type == "event" and soon_h > 1:
                continue
            moved = [m for m in batch.moves if m.get("cause_id") == task.id]
            body = f"{fmt_when(task.starts_at, user.timezone, now)}."
            if moved:
                body += f" I re-planned {len(moved)} task{'s' if len(moved) != 1 else ''} around it."
            notify(db, user, f"Meeting added: {task.title.replace('Meeting: ', '')}", body, kind="meeting", task_id=task.id, urgent=soon_h < 2)
        elif scoring.effective_importance(task, prefs) >= 4 or soon_h < 24 or task.kind == "deliverable":
            body = ext.reason + (". Draft is ready." if draft else "")
            notify(db, user, f"New: {task.title}", body, kind="draft" if draft else "info", task_id=task.id,
                   urgent=scoring.effective_importance(task, prefs) >= 5 and soon_h < 8)


def auto_close_meetings(db, user: User, now: datetime) -> None:
    for t in db.query(Task).filter(Task.user_id == user.id, Task.fixed_time.is_(True), Task.status.in_(OPEN),
                                   Task.ends_at < now):
        t.status, t.done_at = "done", t.ends_at


def wake_snoozed(db, user: User, now: datetime) -> None:
    for t in db.query(Task).filter(Task.user_id == user.id, Task.status == "snoozed", Task.snoozed_until.isnot(None),
                                   Task.snoozed_until <= now):
        t.status, t.snoozed_until = "active", None
        log_activity(db, user, "unsnoozed", f"“{t.title}” is back", "Your snooze ended.", t)
        notify(db, user, f"Back on your list: {t.title}", "Your snooze ended.", kind="info", task_id=t.id)


def refresh(db, user: User, reason: str = "", announce: bool = False, now: datetime | None = None) -> dict:
    """Re-score every live task, rebuild the plan, and report what moved."""
    now = now or utcnow()
    prefs = get_prefs(user)
    auto_close_meetings(db, user, now)
    wake_snoozed(db, user, now)
    db.flush()

    live = db.query(Task).filter(Task.user_id == user.id, Task.status.in_(LIVE)).all()
    fixed = [t for t in live if t.fixed_time and t.ends_at and t.ends_at > now]
    floating = [t for t in live if not t.fixed_time]

    gaps = planner.build_gaps(user, now, fixed)
    next_gap = int((gaps[0][1] - gaps[0][0]).total_seconds() // 60) if gaps and gaps[0][0] <= now + timedelta(minutes=30) else None
    for t in live:
        t.score, t.score_reason, t.breakdown = scoring.score_task(t, now, prefs, user.timezone, next_gap)

    old_blocks = {t.id: list(t.plan_blocks or []) for t in floating}
    plan_on = skill_mode(db, user, "replan") is not None
    res = planner.plan(user, now, floating, fixed) if plan_on else planner.PlanResult()
    moved = planner.apply_plan(floating, res) if plan_on else []
    for t in fixed:
        t.plan_blocks = [[iso(t.starts_at), iso(t.ends_at)]]

    conflict_ids = {i for pair in res.conflicts for i in pair}
    for t in live:
        extra = []
        if t.at_risk:
            extra.append({"t": "At risk of missing deadline", "tone": "danger"})
        if t.id in conflict_ids:
            extra.append({"t": "Overlaps another meeting", "tone": "danger"})
        if extra:
            t.score_reason = [*t.score_reason, *extra]

    moves: list[dict] = []
    by_id = {t.id: t for t in live}
    for t, old, new in moved:
        if old is None:  # first placement is not a "move"
            continue
        if new is not None and abs((new - old).total_seconds()) < 15 * 60:
            continue
        old_end = parse_iso(old_blocks[t.id][0][1]) if old_blocks.get(t.id) else old
        cause = next((f for f in fixed if f.starts_at < old_end and f.ends_at > old), None)
        moves.append({"task_id": t.id, "title": t.title, "old": old, "new": new, "cause_id": cause.id if cause else None})
        if announce and len(moves) <= 4:
            if new is None:
                log_activity(db, user, "rescheduled", f"No room this week for “{t.title}”", "Free time is full. Consider deferring it.", t)
            else:
                why = (f"“{cause.title}” now occupies {to_local(cause.starts_at, user.timezone).strftime('%H:%M')}–"
                       f"{to_local(cause.ends_at, user.timezone).strftime('%H:%M')}." if cause
                       else ("Time freed up, so I pulled work earlier." if "cancel" in reason or not fixed else "Priorities changed."))
                log_activity(db, user, "rescheduled", f"Moved “{t.title}” to {fmt_when(new, user.timezone, now)}", why, t)

    for t in floating:
        if t.kind == "deliverable":
            actions.ensure_hold(db, user, t, moved=any(m["task_id"] == t.id for m in moves))

    db.flush()
    broker.publish(user.id, "plan_changed", {"reason": reason})
    return {"moves": moves, "deferred": [t.id for t in res.deferred], "free_min": res.free_min, "work_min": res.work_min}


def complete_task(db, user: User, task: Task, actor: str = "user") -> None:
    prev = task.status
    task.status, task.done_at = "done", utcnow()
    for d in db.query(Draft).filter_by(task_id=task.id, status="pending"):
        d.status = "superseded"
    actions.remove_hold(db, user, task)
    log_activity(db, user, "done", f"Completed “{task.title}”", "", task, actor=actor,
                 undo={"op": "set_status", "task_id": task.id, "status": prev})
