"""Gmail via the REST API (read mail, create drafts). Scopes: gmail.readonly + gmail.compose. Never sends."""
from __future__ import annotations

import base64
import html
import re
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import parseaddr

from ..config import settings
from .base import ConnectorError, OAuthConnector

API = "https://gmail.googleapis.com/gmail/v1/users/me"


def _b64(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def extract_body(payload: dict) -> str:
    """Prefer text/plain; fall back to stripped text/html."""
    plain, htm = [], []

    def walk(p: dict) -> None:
        mime = p.get("mimeType", "")
        data = (p.get("body") or {}).get("data")
        if data and mime == "text/plain":
            plain.append(_b64(data))
        elif data and mime == "text/html":
            htm.append(_b64(data))
        for sub in p.get("parts", []) or []:
            walk(sub)

    walk(payload)
    text = "\n".join(plain) if plain else re.sub(r"<[^>]+>", " ", html.unescape("\n".join(htm)))
    text = re.sub(r"\n>.*", "", text)  # drop quoted replies
    return re.sub(r"\s+", " ", text).strip()[:3000]


def parse_message(msg: dict, account: str) -> dict | None:
    labels = [l.lower() for l in msg.get("labelIds", [])]
    if {"draft", "spam", "trash"} & set(labels):
        return None
    headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
    name, addr = parseaddr(headers.get("from", ""))
    outbound = "sent" in labels or addr.lower() == account.lower()
    if "list-unsubscribe" in headers and "category_promotions" not in labels:
        labels.append("category_updates")  # bulk mail marker
    to_name, to_addr = parseaddr(headers.get("to", "").split(",")[0])
    received = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, timezone.utc).replace(tzinfo=None)
    body = extract_body(msg.get("payload", {})) or html.unescape(msg.get("snippet", ""))
    return {
        "source": "gmail", "account": account, "type": "email", "external_id": msg["id"], "thread_id": msg["threadId"],
        "direction": "outbound" if outbound else "inbound", "sender": addr, "sender_name": name,
        "subject": headers.get("subject", ""), "snippet": body, "labels": labels,
        "meta": {"to": to_addr, "to_name": to_name}, "received_at": received,
    }


class GmailConnector(OAuthConnector):
    provider = "gmail"
    source = "gmail"
    token_url = "https://oauth2.googleapis.com/token"

    def __init__(self, db, integration):
        super().__init__(db, integration)
        self.client_id, self.client_secret = settings.google_client_id, settings.google_client_secret

    def fetch(self, known: set[str], days: int = 7, limit: int = 40) -> list[dict]:
        cursor = float(self.integ.cursor) if self.integ.cursor else None
        q = f"after:{int(cursor) - 3600}" if cursor else f"newer_than:{days}d"
        listing = self.request("GET", f"{API}/messages", params={"q": q, "maxResults": limit})
        out = []
        for ref in listing.get("messages", []):
            if ref["id"] in known:
                continue
            msg = self.request("GET", f"{API}/messages/{ref['id']}", params={"format": "full"})
            item = parse_message(msg, self.integ.account)
            if item:
                out.append(item)
        return out

    def create_draft(self, thread_id: str, to: str, subject: str, body: str) -> str:
        em = EmailMessage()
        em["To"], em["Subject"] = to, subject
        em.set_content(body)
        raw = base64.urlsafe_b64encode(em.as_bytes()).decode()
        message = {"raw": raw}
        if thread_id:
            message["threadId"] = thread_id
        return self.request("POST", f"{API}/drafts", json={"message": message}).get("id", "")

    def watch(self) -> dict:
        """Ask Gmail to push changes to your Pub/Sub topic (renew every few days)."""
        if not settings.gmail_pubsub_topic:
            raise ConnectorError("GMAIL_PUBSUB_TOPIC is not set")
        return self.request("POST", f"{API}/watch", json={"topicName": settings.gmail_pubsub_topic, "labelIds": ["INBOX"]})
