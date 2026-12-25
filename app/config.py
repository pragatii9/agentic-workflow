"""Runtime configuration. Everything comes from environment variables (see .env.example)."""
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _persisted_secret(env_name: str, filename: str, factory) -> str:
    """Use the env var if set, otherwise generate once and keep it on disk."""
    val = os.getenv(env_name)
    if val:
        return val
    path = DATA_DIR / filename
    if path.exists():
        return path.read_text().strip()
    val = factory()
    path.write_text(val)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return val


class Settings:
    def __init__(self) -> None:
        e = os.getenv
        self.database_url = e("DATABASE_URL", f"sqlite:///{DATA_DIR / 'pilot.db'}")
        self.base_url = e("BASE_URL", "http://localhost:8000").rstrip("/")

        # AI. Without a key the agent falls back to a built-in rules engine, so the app still runs.
        self.anthropic_api_key = e("ANTHROPIC_API_KEY", "")
        self.extractor_model = e("EXTRACTOR_MODEL", "claude-haiku-5-5")
        self.draft_model = e("DRAFT_MODEL", "claude-sonnet-5-5")

        # Google (Gmail + Calendar)
        self.google_client_id = e("GOOGLE_CLIENT_ID", "")
        self.google_client_secret = e("GOOGLE_CLIENT_SECRET", "")
        self.gmail_pubsub_topic = e("GMAIL_PUBSUB_TOPIC", "")  # projects/<id>/topics/<name>
        self.webhook_token = e("WEBHOOK_TOKEN", "change-me")

        # Microsoft (Outlook mail + calendar via Graph)
        self.ms_client_id = e("MS_CLIENT_ID", "")
        self.ms_client_secret = e("MS_CLIENT_SECRET", "")
        self.ms_tenant = e("MS_TENANT", "common")

        # Web push (optional). Generate keys with: python -m app.tools.vapid
        self.vapid_public_key = e("VAPID_PUBLIC_KEY", "")
        self.vapid_private_key = e("VAPID_PRIVATE_KEY", "")
        self.vapid_subject = e("VAPID_SUBJECT", "mailto:admin@example.com")

        has_oauth = bool(self.google_client_id or self.ms_client_id)
        demo = e("DEMO_MODE", "auto").lower()
        # demo_mode = auto-login as the demo user. Off as soon as real OAuth is configured.
        self.demo_mode = (not has_oauth) if demo == "auto" else demo in ("1", "true", "yes")
        self.allow_demo = e("ALLOW_DEMO", "true").lower() in ("1", "true", "yes")

        self.sync_interval_sec = int(e("SYNC_INTERVAL_SEC", "60"))
        self.tick_interval_sec = int(e("TICK_INTERVAL_SEC", "60"))
        self.nudge_interval_sec = int(e("NUDGE_INTERVAL_SEC", "300"))
        self.background_jobs = e("BACKGROUND_JOBS", "true").lower() in ("1", "true", "yes")

        self.fernet_key = _persisted_secret("FERNET_KEY", ".fernet_key", lambda: Fernet.generate_key().decode())
        self.session_secret = _persisted_secret("SESSION_SECRET", ".session_secret", lambda: secrets.token_urlsafe(48))
        self.https_only = self.base_url.startswith("https://")

    @property
    def llm_enabled(self) -> bool:
        return bool(self.anthropic_api_key)


settings = Settings()
