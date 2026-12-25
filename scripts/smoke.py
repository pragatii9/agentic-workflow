"""Seeds the demo inbox in a throwaway database and prints the ranked task list, drafts and notifications.

Run from the project root:  python scripts/smoke.py
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import demo  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.models import Draft, Notification, Task  # noqa: E402
from app.timeutil import to_local  # noqa: E402

init_db()
db = SessionLocal()
u = demo.get_or_create_demo_user(db)
print("seed:", demo.seed(db, u), "\n")
for t in db.query(Task).filter_by(user_id=u.id).order_by(Task.score.desc()):
    due = to_local(t.due_at, u.timezone).strftime("%a %H:%M") if t.due_at else "-"
    print(f"{t.score:5.1f} [{t.status:8}] {t.kind:11} due={due:10} {t.title[:58]}")
    print(f"        why: {', '.join(c['t'] for c in t.score_reason)}")
print("\ndrafts:", [(d.kind, d.subject) for d in db.query(Draft)])
print("notifications:", [n.title for n in db.query(Notification)])
