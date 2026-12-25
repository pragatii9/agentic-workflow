"""Small helpers shared by the pipeline, actions and nudger."""
from __future__ import annotations

from ..defaults import DEFAULT_AUTONOMY
from ..events import broker
from ..models import Activity, Skill, Task, User
from ..timeutil import utcnow

OPEN = ("active", "drafted", "waiting")  # not finished, not snoozed
LIVE = ("active", "drafted")  # ranked and scheduled by the agent


def log_activity(db, user: User, action: str, title: str, reason: str = "", task: Task | None = None,
                 actor: str = "agent", undo: dict | None = None) -> Activity:
    a = Activity(user_id=user.id, actor=actor, action=action, title=title[:500], reason=reason,
                 task_id=task.id if task else None, undo=undo, created_at=utcnow())
    db.add(a)
    db.flush()
    broker.publish(user.id, "activity", {"id": a.id, "action": action, "title": a.title})
    return a


def skill_mode(db, user: User, key: str) -> str | None:
    """Returns 'suggest' | 'draft' | 'auto', or None when the user has switched the skill off."""
    s = db.query(Skill).filter_by(user_id=user.id, key=key).first()
    if s is None:
        return DEFAULT_AUTONOMY.get(key, "draft")
    return s.autonomy if s.enabled else None


def open_tasks(db, user: User, statuses=OPEN) -> list[Task]:
    return db.query(Task).filter(Task.user_id == user.id, Task.status.in_(statuses)).all()
