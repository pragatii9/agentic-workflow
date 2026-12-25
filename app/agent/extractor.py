"""Turns a Signal into a structured decision: is there something for the user to do, and what?

Two engines with the same output:
  * LLM (Claude, tool-use with a forced schema) when ANTHROPIC_API_KEY is set
  * rules engine (regex + heuristics) otherwise, or if the LLM call fails

The LLM extracts meaning. Ranking and scheduling stay deterministic code (see scoring.py, planner.py).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from ..config import settings
from ..models import Signal, User, get_prefs
from ..timeutil import get_tz, parse_iso, to_local, to_utc_naive, utcnow
from .dates import parse_when

log = logging.getLogger("pilot.extractor")


@dataclass
class Extraction:
    action: str = "ignore"  # task | ignore
    kind: str = "todo"  # reply | deliverable | meeting | todo
    title: str = ""
    summary: str = ""
    due_at: datetime | None = None  # naive UTC
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    fixed_time: bool = False
    effort_min: int = 30
    importance: int = 3
    labels: list[str] = field(default_factory=list)
    person: str = ""
    waiting_on_me: bool = False
    reason: str = ""
    engine: str = "rules"


# --------------------------------------------------------------------------- rules engine

NOISE_SENDER = re.compile(r"(no-?reply|do-?not-?reply|newsletter|notifications?@|mailer-daemon|digest@|marketing|promo|news@|updates@|@.*substack|bounce)", re.I)
NOISE_LABELS = {"category_promotions", "category_social", "category_updates", "category_forums", "spam", "promotions", "junk"}
NOISE_TEXT = re.compile(r"(unsubscribe|% off|weekly digest|newsletter|view in browser|webinar|your receipt)", re.I)
REQUEST_RE = re.compile(
    r"\b(can you|could you|would you|will you|please|pls|need you|need to|let me know|get back|reply|respond|confirm|"
    r"are you (?:available|free)|thoughts\??|review|send (?:me|us|over)|share|submit|sign|approve|check|take a look|"
    r"look into|follow up|remind|share two|any update)\b", re.I)
DEADLINE_RE = re.compile(r"\b(due|deadline|no later than|asap|urgent|expires?|by (?:eod|cob|today|tomorrow|end of))\b", re.I)
DELIVERABLE_RE = re.compile(
    r"\b(draft|report|slides?|deck|document|doc|proposal|assignment|essay|presentation|spec|summary|write[- ]?up|"
    r"redlines?|contract|submission|submit|prepare|numbers|invoice|paper|review)\b", re.I)
MEETING_RE = re.compile(r"\b(meeting|sync|call|stand-?up|catch[- ]?up|interview|1:1|one-on-one|huddle|demo|zoom|google meet|join)\b", re.I)
URGENT_RE = re.compile(r"\b(urgent|asap|immediately|critical|emergency|blocking|failing|down|outage|today)\b", re.I)
VIP_RE = re.compile(
    r"\b(investor|vc|ventures?|capital|partners?|ceo|cto|founder|professor|prof\.?|dr\.?|recruiter|interview|"
    r"customer|client|board|legal|attorney|lawyer|hr)\b|\.vc\b|\.edu\b", re.I)

LABEL_RULES: list[tuple[str, re.Pattern]] = [
    ("Investors", re.compile(r"investor|\.vc\b|ventures|capital|fundrais|\bdeck\b|partner meeting", re.I)),
    ("Customers", re.compile(r"customer|client|support|export|outage|failing|bug report", re.I)),
    ("Engineering", re.compile(r"\bPR\b|pull request|merge|deploy|commit|repo\b|code review|staging", re.I)),
    ("Hiring", re.compile(r"recruit|interview|candidate|resume|offer letter|slots", re.I)),
    ("Finance", re.compile(r"invoice|payment|\bbill\b|receipt|\btax\b|payroll|accountant", re.I)),
    ("Academic", re.compile(r"professor|assignment|thesis|lecture|\.edu\b|semester|exam", re.I)),
    ("Legal", re.compile(r"contract|\bnda\b|legal|agreement|redline|signature", re.I)),
    ("Meetings", MEETING_RE),
]


def clean_subject(s: str) -> str:
    s = re.sub(r"^\s*((re|fwd?|fw)\s*:\s*)+", "", s or "", flags=re.I).strip()
    return s


def first_sentence(s: str, limit: int = 80) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    m = re.split(r"(?<=[.!?])\s", s, maxsplit=1)
    out = m[0] if m else s
    return out[:limit].rstrip(" .,;:") + ("…" if len(out) > limit else "")


def display_name(sig: Signal) -> str:
    if sig.sender_name:
        return sig.sender_name
    local = (sig.sender or "").split("@")[0]
    return re.sub(r"[._-]+", " ", local).title()


def guess_labels(text: str, extra: list[str] | None = None) -> list[str]:
    out = [name for name, rx in LABEL_RULES if rx.search(text)]
    for x in extra or []:
        if x and x not in out:
            out.append(x)
    return out[:4]


def is_noise(sig: Signal) -> bool:
    labels = {str(x).lower() for x in (sig.labels or [])}
    if labels & NOISE_LABELS:
        return True
    body = f"{sig.subject} {sig.snippet}"
    if NOISE_SENDER.search(sig.sender or "") and not (REQUEST_RE.search(body) and DEADLINE_RE.search(body)):
        # e.g. billing@ and invoices are handled below; only block clear bulk senders
        return bool(re.search(r"(no-?reply|newsletter|digest|marketing|promo|news@|substack|bounce|mailer-daemon)", sig.sender or "", re.I))
    return bool(NOISE_TEXT.search(body) and not REQUEST_RE.search(body))


def rules_extract(sig: Signal, user: User, now: datetime | None = None) -> Extraction:
    now = now or utcnow()
    tzname = user.timezone
    tz = get_tz(tzname)
    prefs = get_prefs(user)
    person = display_name(sig) if sig.direction != "self" else ""
    text = f"{sig.subject}. {sig.snippet}".strip(". ")
    ref_utc = sig.received_at or now
    ref = to_local(ref_utc, tzname)
    labels = guess_labels(f"{sig.sender} {text}", [])

    # --- calendar events
    if sig.type == "event":
        if (sig.meta or {}).get("all_day"):
            return Extraction(action="ignore", reason="All-day calendar entry, not scheduled work")
        dur = int(((sig.ends_at or sig.starts_at) - sig.starts_at).total_seconds() // 60) if sig.starts_at else 30
        return Extraction(
            action="task", kind="meeting", title=sig.subject or "Meeting", fixed_time=True,
            starts_at=sig.starts_at, ends_at=sig.ends_at or (sig.starts_at + timedelta(minutes=dur or 30)),
            effort_min=max(dur, 15), importance=4 if VIP_RE.search(text) else 3,
            labels=guess_labels(text, ["Meetings"]), person=person, reason="Calendar event",
            summary=first_sentence(sig.snippet or sig.subject))

    if sig.direction == "outbound":
        return Extraction(action="ignore", reason="Sent by you")

    note_to_self = sig.direction == "self"
    if not note_to_self and is_noise(sig):
        return Extraction(action="ignore", reason="Bulk or automated message, nothing to do")

    # --- date / time found in the text
    when = parse_when(text, ref, default_time=time(17, 0))
    due_local = when.when
    tail = tz  # for readability below

    has_meeting_words = bool(MEETING_RE.search(text))
    has_request = bool(REQUEST_RE.search(text)) or "?" in text
    has_deadline_words = bool(DEADLINE_RE.search(text))
    has_deliverable = bool(DELIVERABLE_RE.search(text))

    urgent = bool(URGENT_RE.search(text))
    vip_hit = bool(VIP_RE.search(f"{sig.sender_name} {sig.sender} {sig.subject} {sig.snippet[:200]}")) or (sig.sender or "").lower() in [v.lower() for v in prefs["vip"]]

    def importance(base: int) -> int:
        imp = base + (1 if urgent or has_deadline_words else 0) + (1 if vip_hit else 0)
        return max(1, min(5, imp))

    # --- "send X by Friday 5pm" is a deliverable even if the text also mentions a meeting
    explicit_deadline = bool(re.search(r"\b(by|before|due|deadline|no later than)\b", text, re.I))
    if (sig.type != "event" and not note_to_self and has_deliverable and explicit_deadline and when.when
            and (when.explicit_day or when.explicit_time) and (has_request or has_deadline_words)):
        due = _soften_due(to_utc_naive(due_local), when, now, ref)
        return Extraction(
            action="task", kind="deliverable", title=clean_subject(sig.subject) or first_sentence(sig.snippet, 80),
            summary=first_sentence(sig.snippet), due_at=due, effort_min=90, importance=importance(3),
            labels=labels, person=person, waiting_on_me=True,
            reason=f"{person} asked for something with a deadline ({when.text})")

    # --- a meeting someone proposes in a message ("sync at 12", "call tomorrow 4pm")
    if has_meeting_words and when.when and when.explicit_time and (has_request or re.search(r"\b(at|join|let'?s|everyone|invite)\b", text.lower()) or note_to_self):
        start = to_utc_naive(due_local)
        dur = 30 if re.search(r"\b(quick|stand-?up|check[- ]?in|call)\b", text, re.I) else 60
        return Extraction(
            action="task", kind="meeting", fixed_time=True, starts_at=start, ends_at=start + timedelta(minutes=dur),
            title="Meeting: " + (clean_subject(sig.subject) or first_sentence(re.sub(r"[\U0001F300-\U0001FAFF]", "", sig.snippet), 60)),
            effort_min=dur, importance=importance(3), labels=guess_labels(text, ["Meetings"]), person=person,
            summary=first_sentence(sig.snippet or sig.subject),
            reason=f"{person or 'You'} mentioned a meeting at {to_local(start, tzname).strftime('%H:%M')}")

    if note_to_self:
        due = to_utc_naive(due_local) if due_local else None
        return Extraction(
            action="task", kind="todo", title=first_sentence(re.sub(r"\b(remind me to|todo:?)\s*", "", sig.snippet, flags=re.I), 90),
            due_at=due, effort_min=30, importance=importance(2), labels=guess_labels(text), reason="Added by you")

    # --- a deliverable with a deadline
    if when.when and (when.explicit_day or when.explicit_time) and has_deliverable and (has_request or has_deadline_words):
        due = _soften_due(to_utc_naive(due_local), when, now, ref)
        return Extraction(
            action="task", kind="deliverable", title=clean_subject(sig.subject) or first_sentence(sig.snippet, 80),
            summary=first_sentence(sig.snippet), due_at=due, effort_min=90, importance=importance(3),
            labels=labels, person=person, waiting_on_me=True,
            reason=f"{person} asked for something with a deadline ({when.text})")

    # --- needs a reply
    if has_request:
        due = _soften_due(to_utc_naive(due_local), when, now, ref) if (due_local and when.explicit_day) else None
        short = len(sig.snippet or "") < 220
        return Extraction(
            action="task", kind="reply", title=f"Reply to {person.split(' ')[0] if person else 'sender'}: {clean_subject(sig.subject) or first_sentence(sig.snippet, 60)}",
            summary=first_sentence(sig.snippet), due_at=due, effort_min=5 if short else 15, importance=importance(3),
            labels=labels, person=person, waiting_on_me=True,
            reason=f"{person} is waiting on a response" + (f" ({when.text})" if due else ""))

    # --- bills, deadlines without an explicit ask
    if has_deadline_words and when.when:
        due = _soften_due(to_utc_naive(due_local), when, now, ref)
        return Extraction(
            action="task", kind="todo", title=clean_subject(sig.subject) or first_sentence(sig.snippet, 80),
            summary=first_sentence(sig.snippet), due_at=due, effort_min=20, importance=importance(2),
            labels=labels, person=person, reason=f"Deadline mentioned ({when.text})")

    return Extraction(action="ignore", reason="Informational, no action needed")


def _soften_due(due: datetime, when, now: datetime, ref) -> datetime:
    """'today' with no clock time whose end-of-day already passed means 'as soon as possible', not 'overdue'."""
    if not when.explicit_time and due < now and when.when and when.when.date() == ref.date():
        return now + timedelta(hours=3)
    return due


# --------------------------------------------------------------------------- LLM engine

EXTRACT_TOOL = {
    "name": "record_extraction",
    "description": "Record what, if anything, the user must do because of this incoming item.",
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["task", "ignore"]},
            "kind": {"type": "string", "enum": ["reply", "deliverable", "meeting", "todo"],
                     "description": "reply = user owes a response; deliverable = user must produce something; meeting = fixed-time event; todo = anything else"},
            "title": {"type": "string", "description": "Short imperative title, max 80 chars"},
            "summary": {"type": "string", "description": "One sentence: what is being asked"},
            "due_at": {"type": ["string", "null"], "description": "Deadline for the user's action, ISO 8601 with UTC offset"},
            "starts_at": {"type": ["string", "null"], "description": "Meeting start, ISO 8601 with offset"},
            "ends_at": {"type": ["string", "null"]},
            "effort_min": {"type": "integer", "description": "Realistic minutes of work"},
            "importance": {"type": "integer", "minimum": 1, "maximum": 5},
            "labels": {"type": "array", "items": {"type": "string"}, "description": "1-3 short labels such as Investors, Customers, Engineering, Hiring, Finance, Legal, Academic"},
            "person": {"type": "string"},
            "waiting_on_me": {"type": "boolean", "description": "True if another person is waiting for the user"},
            "reason": {"type": "string", "description": "Why this is (or is not) a task, in one short sentence"},
        },
        "required": ["action", "kind", "title", "reason"],
    },
}

SYSTEM_PROMPT = """You are the triage engine of a personal work assistant. For each incoming item (email, chat message, calendar event, note to self) decide whether the user has something to do.

Rules:
- Bulk mail, newsletters, receipts, automated notifications, FYI-only messages: action=ignore.
- Resolve relative dates ("Friday", "tomorrow", "at 12") against the item's received time and the user's timezone. Output ISO 8601 with offset.
- Meetings proposed in a message become kind=meeting with starts_at/ends_at (default 60 min).
- If another person is waiting on the user (a question, a request, a deliverable), set waiting_on_me=true.
- Importance 5 = revenue, investors, customers in trouble, hard deadlines within 24h. 1 = nice-to-have. Never invent facts that are not in the item.
- Keep titles short and imperative."""


def llm_extract(sig: Signal, user: User, open_context: list[str], now: datetime) -> Extraction:
    import anthropic

    client = anthropic.Anthropic(api_key=settings.anthropic_api_key, timeout=30.0)
    tzname = user.timezone
    local_now = to_local(now, tzname)
    received = to_local(sig.received_at or now, tzname)
    prefs = get_prefs(user)
    ctx = "\n".join(f"- {c}" for c in open_context) or "(none)"
    content = (
        f"User: {user.name or user.email}. Timezone: {tzname}. Now: {local_now.isoformat(timespec='minutes')}.\n"
        f"VIP senders: {', '.join(prefs['vip']) or 'none'}.\n"
        f"Open tasks on this thread:\n{ctx}\n\n"
        f"--- Incoming item ---\n"
        f"Source: {sig.source} ({sig.type}, {sig.direction})\n"
        f"From: {sig.sender_name} <{sig.sender}>\n"
        f"Received: {received.isoformat(timespec='minutes')}\n"
        f"Subject: {sig.subject}\n"
        f"Body: {sig.snippet[:3000]}\n"
        + (f"Event: {sig.starts_at} to {sig.ends_at} (UTC)\n" if sig.type == "event" else "")
    )
    resp = client.messages.create(
        model=settings.extractor_model, max_tokens=700, system=SYSTEM_PROMPT,
        tools=[EXTRACT_TOOL], tool_choice={"type": "tool", "name": "record_extraction"},
        messages=[{"role": "user", "content": content}],
    )
    block = next(b for b in resp.content if b.type == "tool_use")
    d = block.input
    ext = Extraction(
        action=d.get("action", "ignore"), kind=d.get("kind", "todo"), title=(d.get("title") or "")[:200],
        summary=d.get("summary", ""), due_at=parse_iso(d.get("due_at"), tzname),
        starts_at=parse_iso(d.get("starts_at"), tzname), ends_at=parse_iso(d.get("ends_at"), tzname),
        effort_min=int(d.get("effort_min") or 30), importance=max(1, min(5, int(d.get("importance") or 3))),
        labels=list(d.get("labels") or [])[:4], person=d.get("person") or "", waiting_on_me=bool(d.get("waiting_on_me")),
        reason=d.get("reason", ""), engine="llm")
    if ext.kind == "meeting" and ext.starts_at:
        ext.fixed_time = True
        ext.ends_at = ext.ends_at or ext.starts_at + timedelta(minutes=60)
    if ext.action == "task" and not ext.title:
        ext.action = "ignore"
    return ext


def extract(sig: Signal, user: User, open_context: list[str] | None = None, now: datetime | None = None) -> Extraction:
    now = now or utcnow()
    # Events and notes-to-self are already structured; no need to spend tokens.
    if settings.llm_enabled and sig.type != "event" and sig.direction not in ("outbound",):
        try:
            return llm_extract(sig, user, open_context or [], now)
        except Exception as exc:  # network, quota, schema... never block the pipeline on the LLM
            log.warning("LLM extraction failed, using rules engine: %s", exc)
    return rules_extract(sig, user, now)
