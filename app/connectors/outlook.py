"""Outlook mail + calendar via Microsoft Graph. NOTE: written against the Graph docs; test with your own tenant before relying on it."""
from __future__ import annotations

from datetime import timedelta

from ..config import settings
from ..timeutil import parse_iso, utcnow
from .base import OAuthConnector

GRAPH = "https://graph.microsoft.com/v1.0"
TEXT = {"Prefer": 'outlook.body-content-type="text"'}
UTC_TZ = {"Prefer": 'outlook.timezone="UTC"'}


class _MS(OAuthConnector):
    def __init__(self, db, integration):
        super().__init__(db, integration)
        self.client_id, self.client_secret = settings.ms_client_id, settings.ms_client_secret
        self.token_url = f"https://login.microsoftonline.com/{settings.ms_tenant}/oauth2/v2.0/token"
        self.extra_refresh = {"scope": "offline_access Mail.ReadWrite Calendars.ReadWrite User.Read"}


class OutlookMailConnector(_MS):
    provider = "outlook"
    source = "outlook"

    def fetch(self, known: set[str], days: int = 7, limit: int = 40) -> list[dict]:
        since = (utcnow() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        out: list[dict] = []
        for folder, direction in (("inbox", "inbound"), ("sentitems", "outbound")):
            data = self.request("GET", f"{GRAPH}/me/mailFolders/{folder}/messages", headers=TEXT, params={
                "$top": limit, "$orderby": "receivedDateTime desc", "$filter": f"receivedDateTime ge {since}",
                "$select": "id,conversationId,subject,body,from,receivedDateTime,isDraft,categories"})
            for m in data.get("value", []):
                if m["id"] in known or m.get("isDraft"):
                    continue
                frm = (m.get("from") or {}).get("emailAddress", {})
                out.append({
                    "source": "outlook", "account": self.integ.account, "type": "email", "external_id": m["id"],
                    "thread_id": m.get("conversationId", m["id"]), "direction": direction,
                    "sender": frm.get("address", ""), "sender_name": frm.get("name", ""), "subject": m.get("subject", ""),
                    "snippet": " ".join((m.get("body") or {}).get("content", "").split())[:3000],
                    "labels": [c.lower() for c in m.get("categories", [])], "meta": {},
                    "received_at": parse_iso(m.get("receivedDateTime")) or utcnow()})
        return out

    def create_draft(self, thread_id: str, to: str, subject: str, body: str) -> str:
        msg = {"subject": subject, "body": {"contentType": "Text", "content": body},
               "toRecipients": [{"emailAddress": {"address": to}}] if to else []}
        return self.request("POST", f"{GRAPH}/me/messages", json=msg).get("id", "")


class OutlookCalendarConnector(_MS):
    provider = "outlook_cal"
    source = "outlook"

    def fetch(self, known: set[str], days_ahead: int = 14) -> list[dict]:
        now = utcnow()
        data = self.request("GET", f"{GRAPH}/me/calendarView", headers=UTC_TZ, params={
            "startDateTime": (now - timedelta(days=1)).isoformat() + "Z", "endDateTime": (now + timedelta(days=days_ahead)).isoformat() + "Z",
            "$top": 100, "$select": "id,subject,start,end,isCancelled,isAllDay,organizer,bodyPreview,lastModifiedDateTime"})
        out = []
        for e in data.get("value", []):
            org = (e.get("organizer") or {}).get("emailAddress", {})
            out.append({
                "source": "outlook", "account": self.integ.account, "type": "event", "external_id": "cal-" + e["id"],
                "thread_id": "cal-" + e["id"], "direction": "inbound", "sender": org.get("address", ""),
                "sender_name": org.get("name", ""), "subject": e.get("subject", "(no title)"),
                "snippet": e.get("bodyPreview", "")[:1000], "labels": [],
                "meta": {"status": "cancelled" if e.get("isCancelled") else "confirmed", "all_day": bool(e.get("isAllDay"))},
                "received_at": parse_iso(e.get("lastModifiedDateTime")) or utcnow(),
                "starts_at": parse_iso(e["start"]["dateTime"] + "Z"), "ends_at": parse_iso(e["end"]["dateTime"] + "Z")})
        return out
