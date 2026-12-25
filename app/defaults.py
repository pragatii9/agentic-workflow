"""Default skills and routines every new account starts with."""
from .models import Routine, Skill, User

# key, name, description, default autonomy
SKILLS = [
    ("extract_tasks", "Extract tasks", "Turns emails, calendar events and messages into tasks with deadlines and effort.", "auto"),
    ("draft_reply", "Draft replies", "Writes the reply (or the first draft of what someone asked for) and keeps it ready. Never sends.", "draft"),
    ("summarize_thread", "Summarize threads", "Condenses long threads into one line on the task.", "auto"),
    ("nudge_unanswered", "Nudge unanswered", "Alerts you when you owe someone a reply, and prepares the draft.", "auto"),
    ("create_calendar_block", "Block focus time", "Adds calendar holds for important deliverables in the slots it planned.", "suggest"),
    ("replan", "Re-plan my day", "Moves tasks around automatically when your calendar or priorities change.", "auto"),
    ("daily_brief", "Daily brief", "Morning, evening and weekly summaries.", "auto"),
]

DEFAULT_AUTONOMY = {k: a for k, _, _, a in SKILLS}
ACTION_SKILLS = {"draft_reply", "create_calendar_block"}  # skills where the Suggest / Draft / Auto dial matters

ROUTINES = [
    dict(key="morning_brief", name="Morning brief", description="Your top priorities and meetings, every morning.",
         trigger={"type": "schedule", "at": "08:00", "days": [0, 1, 2, 3, 4, 5, 6]}, action={"type": "brief", "value": "morning"}),
    dict(key="eod_wrapup", name="End-of-day wrap-up", description="What got done, what is still open, what moves to tomorrow.",
         trigger={"type": "schedule", "at": "18:00", "days": [0, 1, 2, 3, 4, 5, 6]}, action={"type": "brief", "value": "evening"}),
    dict(key="weekly_review", name="Weekly review", description="Sunday look-back and plan for the week ahead.",
         trigger={"type": "schedule", "at": "18:30", "days": [6]}, action={"type": "brief", "value": "weekly"}),
    dict(key="nudge_unanswered", name="Nudge on unanswered threads", description="Alert and prepare a draft when a reply is overdue.",
         trigger={"type": "condition", "hours": 24}, action={"type": "nudge"}),
    dict(key="vip_boost", name="Always escalate VIP senders", description="Example custom rule: anything from a sender containing 'investor' becomes importance 5.",
         trigger={"type": "signal", "from_contains": "investor", "subject_contains": "", "source": ""},
         action={"type": "set_importance", "value": 5}, enabled=False),
]


def ensure_defaults(db, user: User) -> None:
    have = {s.key for s in db.query(Skill).filter_by(user_id=user.id)}
    for key, name, desc, auto in SKILLS:
        if key not in have:
            db.add(Skill(user_id=user.id, key=key, name=name, description=desc, autonomy=auto, enabled=True))
    have_r = {r.key for r in db.query(Routine).filter_by(user_id=user.id, builtin=True)}
    for r in ROUTINES:
        if r["key"] not in have_r:
            db.add(Routine(user_id=user.id, builtin=True, enabled=r.get("enabled", True),
                           **{k: v for k, v in r.items() if k != "enabled"}))
    db.commit()
