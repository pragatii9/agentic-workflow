"""Notifications: stored for the bell, streamed live over SSE, pushed to the phone/desktop if enabled."""
from __future__ import annotations

from .events import broker
from .models import Notification, User, get_prefs
from .push import send_push
from .timeutil import iso, to_local, utcnow


def in_quiet_hours(user: User, now=None) -> bool:
    prefs = get_prefs(user)
    h = to_local(now or utcnow(), user.timezone)
    hour = h.hour + h.minute / 60
    qs, qe = prefs["quiet_start"], prefs["quiet_end"]
    if qs == qe:
        return False
    return (hour >= qs or hour < qe) if qs > qe else (qs <= hour < qe)


def notify(db, user: User, title: str, body: str = "", kind: str = "info", task_id: int | None = None, urgent: bool = False) -> Notification:
    """Urgent notifications break through quiet hours. Everything else is stored silently at night."""
    silent = in_quiet_hours(user) and not urgent
    n = Notification(user_id=user.id, title=title[:300], body=body, kind=kind, urgent=urgent, silent=silent,
                     task_id=task_id, created_at=utcnow())
    db.add(n)
    db.flush()
    broker.publish(user.id, "notify", {
        "id": n.id, "title": n.title, "body": n.body, "kind": kind, "urgent": urgent, "silent": silent,
        "task_id": task_id, "created_at": iso(n.created_at)})
    if not silent:
        send_push(db, user.id, n.title, n.body, f"/#/task/{task_id}" if task_id else "/#/now")
    return n
