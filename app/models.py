"""Database schema. All datetimes are naive UTC (see timeutil)."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .timeutil import utcnow

DEFAULT_PREFS: dict[str, Any] = {
    "work_start": 9.0,
    "work_end": 18.0,
    "skip_weekends": False,
    "nudge_after_hours": 24,
    "followup_after_hours": 72,
    "quiet_start": 22.0,
    "quiet_end": 7.0,
    "weights": {"urgency": 0.35, "importance": 0.25, "blocking": 0.20, "staleness": 0.12, "effort_fit": 0.08},
    "sender_weight": {},  # learned from your reorders: {"priya@x.vc": 1.0}
    "vip": [],
}


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    prefs: Mapped[dict] = mapped_column(JSON, default=dict)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


def get_prefs(user: User) -> dict[str, Any]:
    raw = user.prefs or {}
    merged = {**DEFAULT_PREFS, **raw}
    merged["weights"] = {**DEFAULT_PREFS["weights"], **raw.get("weights", {})}
    merged["sender_weight"] = dict(raw.get("sender_weight", {}))
    merged["vip"] = list(raw.get("vip", []))
    return merged


def update_prefs(user: User, patch: dict[str, Any]) -> None:
    user.prefs = {**(user.prefs or {}), **patch}  # reassign so SQLAlchemy sees the change


class Integration(Base):
    __tablename__ = "integrations"
    __table_args__ = (UniqueConstraint("user_id", "provider", name="uq_integration"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(32))  # gmail | gcal | outlook | outlook_cal | demo
    account: Mapped[str] = mapped_column(String(255), default="")
    enc_tokens: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    cursor: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="connected")  # connected | error | demo
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_sync_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Signal(Base):
    """One normalized event from any source: an email, a calendar event, a chat message."""

    __tablename__ = "signals"
    __table_args__ = (
        UniqueConstraint("user_id", "source", "external_id", name="uq_signal"),
        Index("ix_signal_thread", "user_id", "thread_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(32))  # gmail | gcal | outlook | whatsapp | manual | demo
    account: Mapped[str] = mapped_column(String(255), default="")
    type: Mapped[str] = mapped_column(String(16))  # email | event | message
    external_id: Mapped[str] = mapped_column(String(255))
    thread_id: Mapped[str] = mapped_column(String(255), default="")
    direction: Mapped[str] = mapped_column(String(10), default="inbound")  # inbound | outbound | self
    sender: Mapped[str] = mapped_column(String(255), default="")
    sender_name: Mapped[str] = mapped_column(String(255), default="")
    subject: Mapped[str] = mapped_column(String(500), default="")
    snippet: Mapped[str] = mapped_column(Text, default="")
    labels: Mapped[list] = mapped_column(JSON, default=list)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)  # status=cancelled, all_day, etc.
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    starts_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    ends_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    processed: Mapped[bool] = mapped_column(Boolean, default=False)
    outcome: Mapped[str] = mapped_column(String(32), default="")  # task_created | task_updated | ignored | resolved | ...
    outcome_task_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    outcome_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)  # ingest time (drives "What's new")


class Task(Base):
    __tablename__ = "tasks"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(500))
    summary: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(16), default="todo")  # reply | deliverable | meeting | todo | followup
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | drafted | waiting | snoozed | done | cancelled
    due_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    starts_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    ends_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    fixed_time: Mapped[bool] = mapped_column(Boolean, default=False)
    effort_min: Mapped[int] = mapped_column(Integer, default=30)
    importance: Mapped[int] = mapped_column(Integer, default=3)  # agent's estimate, 1-5
    importance_user: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # your override wins
    score: Mapped[float] = mapped_column(Float, default=0.0)
    score_reason: Mapped[list] = mapped_column(JSON, default=list)  # chips [{t, tone}]
    breakdown: Mapped[list] = mapped_column(JSON, default=list)  # [{name, value, points}]
    labels: Mapped[list] = mapped_column(JSON, default=list)
    person: Mapped[str] = mapped_column(String(255), default="")
    person_email: Mapped[str] = mapped_column(String(255), default="")
    project: Mapped[str] = mapped_column(String(255), default="")
    source: Mapped[str] = mapped_column(String(32), default="manual")
    thread_id: Mapped[str] = mapped_column(String(255), default="")
    external_id: Mapped[str] = mapped_column(String(255), default="")  # calendar event id
    waiting_on_me: Mapped[bool] = mapped_column(Boolean, default=False)
    last_inbound_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    snoozed_until: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    snooze_trigger: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)  # {"type": "reply_from", "person": "Rahul"}
    plan_blocks: Mapped[list] = mapped_column(JSON, default=list)  # [[startISO, endISO], ...]
    at_risk: Mapped[bool] = mapped_column(Boolean, default=False)
    hold_event_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # calendar hold we created
    created_by: Mapped[str] = mapped_column(String(8), default="agent")  # agent | user
    done_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class TaskSignal(Base):
    __tablename__ = "task_signals"
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    signal_id: Mapped[int] = mapped_column(ForeignKey("signals.id", ondelete="CASCADE"), primary_key=True)


class Draft(Base):
    __tablename__ = "drafts"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    task_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(16), default="reply")  # reply | deliverable | followup
    thread_id: Mapped[str] = mapped_column(String(255), default="")
    to_addr: Mapped[str] = mapped_column(String(255), default="")
    subject: Mapped[str] = mapped_column(String(500), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending | saved | discarded | superseded
    external_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # Gmail/Outlook draft id
    engine: Mapped[str] = mapped_column(String(16), default="template")  # llm | template
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Routine(Base):
    __tablename__ = "routines"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    key: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)  # set for built-ins
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    trigger: Mapped[dict] = mapped_column(JSON, default=dict)  # {"type":"schedule","at":"08:00","days":[0..6]} | {"type":"signal", ...}
    action: Mapped[dict] = mapped_column(JSON, default=dict)  # {"type":"brief"|"set_importance"|"add_label"|"draft_reply"|"notify", "value":..}
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class Skill(Base):
    __tablename__ = "skills"
    __table_args__ = (UniqueConstraint("user_id", "key", name="uq_skill"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    autonomy: Mapped[str] = mapped_column(String(8), default="draft")  # suggest | draft | auto


class Activity(Base):
    """Everything the agent (or you) did, and why. Powers History and Undo."""

    __tablename__ = "activity"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    actor: Mapped[str] = mapped_column(String(8), default="agent")
    action: Mapped[str] = mapped_column(String(48))
    title: Mapped[str] = mapped_column(String(500), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    task_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    undo: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    undone: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(16), default="info")  # info | nudge | meeting | draft | brief
    urgent: Mapped[bool] = mapped_column(Boolean, default=False)
    silent: Mapped[bool] = mapped_column(Boolean, default=False)  # created during quiet hours
    task_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(String(600), unique=True)
    keys: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
