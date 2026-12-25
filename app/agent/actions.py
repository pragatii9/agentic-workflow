"""Things the agent does to the outside world (always reversible or draft-only): save drafts, hold calendar time, undo."""
from __future__ import annotations

import logging

from ..connectors import MAIL_PROVIDERS, ConnectorError, get_connector
from ..models import Activity, Draft, Integration, Signal, Task, User
from ..timeutil import parse_iso, utcnow
from .common import log_activity, skill_mode

log = logging.getLogger("pilot.actions")

PROVIDER_LABEL = {"gmail": "Gmail drafts", "outlook": "Outlook drafts"}


def sync_draft_status(db, task: Task) -> None:
    pending = db.query(Draft).filter_by(task_id=task.id, status="pending").count()
    if task.status == "active" and pending:
        task.status = "drafted"
    elif task.status == "drafted" and not pending:
        task.status = "active"


def _mail_integration(db, user: User, thread_id: str) -> Integration | None:
    integs = db.query(Integration).filter(Integration.user_id == user.id, Integration.provider.in_(MAIL_PROVIDERS),
                                          Integration.enc_tokens.isnot(None)).all()
    if not integs:
        return None
    if thread_id:
        sig = db.query(Signal).filter_by(user_id=user.id, thread_id=thread_id).order_by(Signal.received_at.desc()).first()
        if sig:
            for i in integs:
                if i.provider == sig.source:
                    return i
    return integs[0]


def save_draft(db, user: User, draft: Draft, actor: str = "user") -> str:
    """Push a draft into the user's mailbox drafts folder. Pilot never sends mail."""
    integ = _mail_integration(db, user, draft.thread_id)
    if integ:
        conn = get_connector(db, integ)
        draft.external_id = conn.create_draft(draft.thread_id, draft.to_addr, draft.subject, draft.body)
        where = PROVIDER_LABEL.get(integ.provider, "your drafts folder")
    else:
        draft.external_id = "local"
        where = "Pilot (connect a mailbox to push drafts into your drafts folder)"
    draft.status = "saved"
    task = db.get(Task, draft.task_id) if draft.task_id else None
    if task:
        sync_draft_status(db, task)
    log_activity(db, user, "draft_saved", f"Saved draft “{draft.subject}” to {where}", "Review and send it yourself when ready.",
                 task, actor=actor, undo=None)
    return where


def ensure_hold(db, user: User, task: Task, moved: bool) -> None:
    """Calendar hold for an important deliverable, in the slot the planner chose. Only in 'auto' mode."""
    if skill_mode(db, user, "create_calendar_block") != "auto" or task.kind != "deliverable" or not task.plan_blocks:
        return
    start, end = parse_iso(task.plan_blocks[0][0]), parse_iso(task.plan_blocks[0][1])
    if not (start and end):
        return
    integ = db.query(Integration).filter(Integration.user_id == user.id, Integration.provider == "gcal",
                                         Integration.enc_tokens.isnot(None)).first()
    conn = get_connector(db, integ) if integ else None
    try:
        if task.hold_event_id and moved:
            if conn and not task.hold_event_id.startswith("demo-"):
                conn.move_event(task.hold_event_id, start, end)
            log_activity(db, user, "hold_moved", f"Moved calendar hold for “{task.title}”", "The plan changed, so the hold followed it.", task)
        elif not task.hold_event_id:
            task.hold_event_id = conn.create_event(f"Focus: {task.title}", start, end, "Created by Pilot") if conn else f"demo-hold-{task.id}"
            log_activity(db, user, "hold_created", f"Blocked time for “{task.title}”",
                         "Auto-hold from your Block focus time setting." + ("" if conn else " (demo: no calendar connected)"),
                         task, undo={"op": "remove_hold", "task_id": task.id})
    except ConnectorError as exc:
        log.warning("calendar hold failed: %s", exc)


def remove_hold(db, user: User, task: Task) -> None:
    if not task.hold_event_id:
        return
    if not task.hold_event_id.startswith("demo-"):
        integ = db.query(Integration).filter(Integration.user_id == user.id, Integration.provider == "gcal",
                                             Integration.enc_tokens.isnot(None)).first()
        conn = get_connector(db, integ) if integ else None
        if conn:
            try:
                conn.delete_event(task.hold_event_id)
            except ConnectorError as exc:
                log.warning("hold delete failed: %s", exc)
    task.hold_event_id = None


def undo_activity(db, user: User, act: Activity) -> str:
    u = act.undo or {}
    op = u.get("op")
    if act.undone or not op:
        raise ValueError("Nothing to undo")
    if op == "cancel_task":
        t = db.get(Task, u["task_id"])
        if t:
            t.status = "cancelled"
    elif op == "set_status":
        t = db.get(Task, u["task_id"])
        if t:
            t.status = u["status"]
            t.done_at = None
    elif op == "discard_draft":
        d = db.get(Draft, u["draft_id"])
        if d:
            d.status = "discarded"
            if d.task_id and (t := db.get(Task, d.task_id)):
                sync_draft_status(db, t)
    elif op == "remove_hold":
        t = db.get(Task, u["task_id"])
        if t:
            remove_hold(db, user, t)
    else:
        raise ValueError("Unknown undo operation")
    act.undone = True
    log_activity(db, user, "undo", f"Undid: {act.title}", "", actor="user")
    return act.title
