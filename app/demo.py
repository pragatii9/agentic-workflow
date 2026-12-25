"""Demo mode: a realistic founder's inbox and calendar, plus scripted scenarios that show the agent re-planning live.

Everything here goes through the same pipeline as real Gmail/Calendar data. Nothing is mocked downstream.
"""
from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta

from .agent import pipeline
from .agent.nudger import run_nudger
from .defaults import ensure_defaults
from .models import Activity, Draft, Integration, Notification, Routine, Signal, Skill, Task, TaskSignal, User
from .timeutil import get_tz, local_to_utc, to_local, utcnow

DEMO_EMAIL = "demo@pilot.app"


def get_or_create_demo_user(db) -> User:
    user = db.query(User).filter_by(email=DEMO_EMAIL).first()
    if not user:
        user = User(email=DEMO_EMAIL, name="Maya Chen", timezone="Asia/Kolkata", is_demo=True)
        db.add(user)
        db.commit()
        ensure_defaults(db, user)
        for provider, account in (("gmail", DEMO_EMAIL), ("gcal", DEMO_EMAIL), ("outlook", "maya@pilotco.dev")):
            db.add(Integration(user_id=user.id, provider=provider, account=account, status="demo"))
        db.commit()
    return user


def _uid() -> str:
    return uuid.uuid4().hex[:10]


def _next_slot(user: User, hours_ahead: float) -> datetime:
    """A start time (naive UTC) roughly `hours_ahead` from now, pushed into working hours, on the hour."""
    now = utcnow()
    local = to_local(now + timedelta(hours=hours_ahead), user.timezone)
    local = local.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    if local.hour < 9:
        local = local.replace(hour=11)
    if local.hour >= 19:
        local = (local + timedelta(days=1)).replace(hour=11)
    return local_to_utc(local.replace(tzinfo=None), user.timezone)


def _email(sender: str, name: str, subject: str, body: str, hours_ago: float, thread: str | None = None,
           direction: str = "inbound", to: tuple[str, str] | None = None, labels: list | None = None) -> dict:
    tid = thread or f"demo-t-{_uid()}"
    return {
        "source": "gmail", "account": DEMO_EMAIL, "type": "email", "external_id": f"demo-m-{_uid()}", "thread_id": tid,
        "direction": direction, "sender": sender, "sender_name": name, "subject": subject, "snippet": body,
        "labels": labels or ["inbox"], "meta": ({"to": to[0], "to_name": to[1]} if to else {}),
        "received_at": utcnow() - timedelta(hours=hours_ago),
    }


def _event(user: User, title: str, start: datetime, minutes: int, who: str = "calendar@pilot.app", key: str | None = None) -> dict:
    return {
        "source": "gcal", "account": DEMO_EMAIL, "type": "event", "external_id": key or f"demo-e-{_uid()}",
        "thread_id": key or f"demo-e-{_uid()}", "direction": "inbound", "sender": who, "sender_name": "",
        "subject": title, "snippet": "", "labels": [], "meta": {"status": "confirmed"},
        "received_at": utcnow(), "starts_at": start, "ends_at": start + timedelta(minutes=minutes),
    }


def seed(db, user: User) -> dict:
    """A believable week for a startup founder. Idempotent per reset."""
    now = utcnow()
    invoice_due = (to_local(now, user.timezone) + timedelta(days=6)).strftime("%b %d")
    tmr_local = (to_local(now, user.timezone) + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0, tzinfo=None)
    tmr = local_to_utc(tmr_local, user.timezone)
    items = [
        _email("priya@northstar.vc", "Priya Nair", "Updated deck before Friday's partner meeting",
               "Hi Maya, could you send the updated deck with the Q4 numbers by Friday 5pm? "
               "Our partner meeting is Monday and I want the team to read it over the weekend. Thanks! Priya", 26),
        _email("daniel@acme.io", "Daniel Ortiz", "Export keeps failing - urgent",
               "Hi Maya, our CSV export has been failing since this morning. Can you take a look today? "
               "We have a board report tomorrow and need the numbers.", 5),
        _email("rahul@pilotco.dev", "Rahul Mehta", "Can you review PR #42?",
               "Hey, the billing refactor PR is ready. Can you review it when you get a chance? Blocking the release branch.", 52),
        _email("sara@talently.com", "Sara Lopez", "Interview availability?",
               "Hi Maya, could you share two slots next week for the senior engineer interview? Let me know what works.", 30),
        _email("noreply@substack.com", "Founder Weekly", "Weekly digest: 10 growth tactics", "Read this week's top stories. Unsubscribe any time.", 3,
               labels=["inbox", "category_promotions"]),
        _email("billing@booksco.in", "Books & Co Accounting", "Invoice INV-2291 due " + invoice_due,
               f"Your invoice INV-2291 for November bookkeeping is due {invoice_due}. Amount: INR 18,000.", 20),
        _email("maya@pilotco.dev", "Maya Chen", "Re: Vendor contract renewal",
               "Hi Anil, can you confirm the renewal price and the new term before we sign? Please let me know.", 100,
               thread="demo-t-vendor", direction="outbound", to=("anil@vendorhub.com", "Anil Kapoor")),
        _event(user, "Team standup", tmr, 30, key="demo-e-standup"),
        _event(user, "Product sync", _next_slot(user, 2), 60, key="demo-e-product-sync"),
        _event(user, "Customer call: Acme", _next_slot(user, 28), 45, key="demo-e-acme"),
    ]
    sigs = pipeline.ingest(db, user, items)
    db.commit()
    stats = pipeline.process_pending(db, user)
    run_nudger(db, user)  # the 52h-old PR review and the silent vendor thread get flagged straight away
    db.commit()
    return {"signals": len(sigs), **stats}


def reset(db, user: User) -> None:
    """Wipe tasks, signals, drafts and history; keep the account, skills and routines (reset to defaults)."""
    for model in (Activity, Notification, Draft):
        db.query(model).filter_by(user_id=user.id).delete()
    ids = [t.id for t in db.query(Task).filter_by(user_id=user.id)]
    if ids:
        db.query(TaskSignal).filter(TaskSignal.task_id.in_(ids)).delete(synchronize_session=False)
    db.query(Task).filter_by(user_id=user.id).delete()
    db.query(Signal).filter_by(user_id=user.id).delete()
    db.query(Skill).filter_by(user_id=user.id).delete()
    db.query(Routine).filter_by(user_id=user.id).delete()
    user.last_seen_at = utcnow()
    db.commit()
    ensure_defaults(db, user)


# --------------------------------------------------------------------------- scenarios (the live demo moments)

SCENARIOS = {
    "whatsapp_meeting": "A WhatsApp message announces a meeting. The list re-ranks and the day is re-planned.",
    "deadline_email": "An email arrives with a deadline. A first draft is prepared before you open it.",
    "forgotten_reply": "An important email sits unanswered for a day. You get nudged with a draft ready.",
    "cancel_meeting": "A meeting is cancelled. Time frees up and work moves earlier.",
}


def run_scenario(db, user: User, name: str) -> dict:
    now = utcnow()
    if name == "whatsapp_meeting":
        start = _next_slot(user, 1)
        local = to_local(start, user.timezone)
        hour12 = local.strftime("%-I%p").lower()
        item = {
            "source": "whatsapp", "account": "paste", "type": "message", "external_id": f"wa-{_uid()}", "thread_id": f"wa-{_uid()}",
            "direction": "inbound", "sender": "team-group", "sender_name": "Team group", "subject": "",
            "snippet": f"Hey all, quick sync at {hour12} today to align on the launch. Everyone please join!",
            "labels": [], "meta": {}, "received_at": now}
        msg = f"WhatsApp: quick sync at {hour12} today"
    elif name == "deadline_email":
        due = to_local(now, user.timezone) + timedelta(days=1)
        item = _email("legal@redwood-law.com", "Elena Brooks", "Contract needs your signature by tomorrow 3pm",
                      "Hi Maya, please review the attached redlines and send back the signed contract by tomorrow 3pm. "
                      "Let me know if you want to discuss clause 7.", 0.1)
        msg = "Email: contract redlines due tomorrow 3pm"
    elif name == "forgotten_reply":
        item = _email("maya.fund@seedfund.io", "Maya Rossi", "Intro to a potential customer?",
                      "Hi Maya, I'd love to introduce you to a potential enterprise customer. Are you free for a 20 minute call this week? Let me know.", 30)
        msg = "Email from an investor, 30 hours ago, unanswered"
    elif name == "cancel_meeting":
        sig = (db.query(Signal).filter(Signal.user_id == user.id, Signal.type == "event", Signal.starts_at > now)
               .order_by(Signal.starts_at.asc()).first())
        if not sig:
            raise ValueError("No upcoming meeting to cancel. Seed the demo first.")
        item = {k: getattr(sig, k) for k in ("source", "account", "type", "external_id", "thread_id", "direction", "sender",
                                             "sender_name", "subject", "snippet", "labels", "received_at", "starts_at", "ends_at")}
        item["meta"] = {"status": "cancelled"}
        msg = f"Calendar: “{sig.subject}” cancelled"
    else:
        raise ValueError(f"Unknown scenario: {name}")

    pipeline.ingest(db, user, [item])
    db.commit()
    stats = pipeline.process_pending(db, user)
    if name == "forgotten_reply":
        stats["nudges"] = run_nudger(db, user, hours=24)
    db.commit()
    return {"scenario": name, "injected": msg, **stats}
