"""Writes reply drafts and first drafts of deliverables. Drafts are never sent automatically."""
from __future__ import annotations

import logging
from datetime import datetime

from ..config import settings
from ..models import Draft, Signal, Task, User
from ..timeutil import fmt_when, utcnow
from .extractor import clean_subject

log = logging.getLogger("pilot.drafter")


def _first_name(name: str) -> str:
    return (name or "there").split(" ")[0]


def _thread_text(signals: list[Signal], limit: int = 6000) -> str:
    parts = []
    for s in sorted(signals, key=lambda x: x.received_at or utcnow()):
        who = "Me" if s.direction == "outbound" else (s.sender_name or s.sender)
        parts.append(f"[{who} · {s.source}] {s.subject}\n{s.snippet}")
    return ("\n\n".join(parts))[-limit:]


def template_draft(task: Task, signals: list[Signal], user: User) -> tuple[str, str]:
    """Rules-based fallback. Honest placeholders instead of invented facts."""
    me = (user.name or "").split(" ")[0] or "Me"
    who = _first_name(task.person)
    due = fmt_when(task.due_at, user.timezone) if task.due_at else None
    subject = clean_subject((signals[-1].subject if signals else task.title) or task.title)

    if task.kind == "deliverable":
        body = (
            f"Hi {who},\n\n"
            f"Thanks for the note. I'll get you {('the ' + task.title.lower()) if task.title else 'this'} by {due or '[date]'}.\n\n"
            f"Here is the first-draft outline I'm working from:\n"
            f"  1. [Main point / headline]\n  2. [Key numbers or evidence]\n  3. [Open questions for you]\n  4. [Next steps]\n\n"
            f"I'll send the full version as soon as it's ready. Shout if the scope has changed.\n\nBest,\n{me}"
        )
        return f"Re: {subject}", body

    if task.kind == "followup":
        body = (
            f"Hi {who},\n\nJust following up on my earlier note ({subject}). "
            f"Do you have an update, or is there anything you need from me to move this forward?\n\nThanks,\n{me}"
        )
        return f"Re: {subject}", body

    ack = f"Thanks for reaching out. I'll get back to you {('by ' + due) if due else 'shortly'}."
    body = f"Hi {who},\n\n{ack}\n\n[Add your answer here]\n\nBest,\n{me}"
    return f"Re: {subject}", body


def llm_draft(task: Task, signals: list[Signal], user: User) -> tuple[str, str]:
    import anthropic

    client = anthropic.Anthropic(api_key=settings.anthropic_api_key, timeout=45.0)
    if task.kind == "deliverable":
        instruction = (
            "Write a useful FIRST DRAFT of the deliverable requested in this thread (for example the deck outline, report "
            "skeleton or document the sender asked for), followed by a two-line cover note to the sender. "
            "Use [BRACKETS] wherever a fact, number or decision is needed from the user. Never invent figures or commitments."
        )
    elif task.kind == "followup":
        instruction = "Write a short, friendly follow-up email nudging the recipient for a reply. Two to four sentences."
    else:
        instruction = (
            "Write a concise reply in the user's voice. Answer what was asked using only facts present in the thread; "
            "where information is missing, leave a [BRACKETED] placeholder. Do not make commitments the user has not made."
        )
    due = fmt_when(task.due_at, user.timezone) if task.due_at else "no stated deadline"
    msg = (
        f"{instruction}\n\nUser: {user.name or user.email}\nTask: {task.title}\nDeadline: {due}\n"
        f"Output only the email body (no subject line, no preface).\n\n--- Thread ---\n{_thread_text(signals)}"
    )
    resp = client.messages.create(
        model=settings.draft_model, max_tokens=1200,
        system="You draft emails for a busy professional. Plain text, no markdown, warm but efficient.",
        messages=[{"role": "user", "content": msg}],
    )
    body = "".join(b.text for b in resp.content if b.type == "text").strip()
    subject = clean_subject(signals[-1].subject if signals else task.title)
    return f"Re: {subject}", body


def create_draft(db, user: User, task: Task, signals: list[Signal]) -> Draft:
    """Create (or replace) the pending draft for a task."""
    inbound = [s for s in signals if s.direction != "outbound"]
    engine = "template"
    try:
        if settings.llm_enabled:
            subject, body = llm_draft(task, signals, user)
            engine = "llm"
        else:
            raise RuntimeError("no key")
    except Exception as exc:
        if settings.llm_enabled:
            log.warning("LLM draft failed, using template: %s", exc)
        subject, body = template_draft(task, signals, user)

    for old in db.query(Draft).filter_by(task_id=task.id, status="pending").all():
        old.status = "superseded"
    to_addr = task.person_email or (inbound[-1].sender if inbound else "")
    d = Draft(user_id=user.id, task_id=task.id, kind=task.kind if task.kind in ("deliverable", "followup") else "reply",
              thread_id=task.thread_id, to_addr=to_addr, subject=subject, body=body, engine=engine,
              created_at=utcnow(), updated_at=utcnow())
    db.add(d)
    db.flush()
    return d
