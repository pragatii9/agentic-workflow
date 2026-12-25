"""Optional Web Push (works with the browser closed once the PWA is installed). No-op without VAPID keys."""
import json
import logging

from .config import settings
from .models import PushSubscription

log = logging.getLogger("pilot.push")


def push_enabled() -> bool:
    return bool(settings.vapid_public_key and settings.vapid_private_key)


def send_push(db, user_id: int, title: str, body: str, url: str = "/#/now") -> int:
    if not push_enabled():
        return 0
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:
        return 0
    sent = 0
    for sub in db.query(PushSubscription).filter_by(user_id=user_id).all():
        try:
            webpush(
                subscription_info={"endpoint": sub.endpoint, "keys": sub.keys},
                data=json.dumps({"title": title, "body": body, "url": url}),
                vapid_private_key=settings.vapid_private_key,
                vapid_claims={"sub": settings.vapid_subject},
                timeout=8,
            )
            sent += 1
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):  # subscription expired
                db.delete(sub)
            else:
                log.warning("push failed: %s", exc)
        except Exception as exc:  # network etc.
            log.warning("push error: %s", exc)
    return sent
