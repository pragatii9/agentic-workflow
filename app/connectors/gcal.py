"""Google Calendar: read events, create/move/delete focus-time holds."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..config import settings
from ..timeutil import parse_iso, utcnow
from .base import OAuthConnector

API = "https://www.googleapis.com/calendar/v3/calendars/primary"


def _z(dt: datetime) -> str:
    return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def parse_event(ev: dict, account: str) -> dict | None:
    start, end = ev.get("start", {}), ev.get("end", {})
    all_day = "date" in start and "dateTime" not in start
    starts = parse_iso(start.get("dateTime") or (start.get("date") + "T00:00:00Z" if start.get("date") else None))
    ends = parse_iso(end.get("dateTime") or (end.get("date") + "T00:00:00Z" if end.get("date") else None))
    if not starts:
        return None
    status = ev.get("status", "confirmed")
    me = next((a for a in ev.get("attendees", []) if a.get("self")), None)
    if me and me.get("responseStatus") == "declined":
        status = "cancelled"
    props = (ev.get("extendedProperties") or {}).get("private", {})
    if props.get("pilot") == "hold":
        return None  # our own focus blocks are not new work
    return {
        "source": "gcal", "account": account, "type": "event", "external_id": ev["id"],
        "thread_id": ev.get("recurringEventId") or ev["id"], "direction": "inbound",
        "sender": (ev.get("organizer") or {}).get("email", ""), "sender_name": (ev.get("organizer") or {}).get("displayName", ""),
        "subject": ev.get("summary", "(no title)"), "snippet": (ev.get("description") or ev.get("location") or "")[:1000],
        "labels": [], "meta": {"status": status, "all_day": all_day, "attendees": len(ev.get("attendees", []))},
        "received_at": parse_iso(ev.get("updated")) or utcnow(), "starts_at": starts, "ends_at": ends,
    }


class GCalConnector(OAuthConnector):
    provider = "gcal"
    source = "gcal"
    token_url = "https://oauth2.googleapis.com/token"

    def __init__(self, db, integration):
        super().__init__(db, integration)
        self.client_id, self.client_secret = settings.google_client_id, settings.google_client_secret

    def fetch(self, known: set[str], days_ahead: int = 14) -> list[dict]:
        now = utcnow()
        data = self.request("GET", f"{API}/events", params={
            "timeMin": _z(now - timedelta(days=1)), "timeMax": _z(now + timedelta(days=days_ahead)),
            "singleEvents": "true", "orderBy": "startTime", "maxResults": 250, "showDeleted": "true"})
        return [x for x in (parse_event(e, self.integ.account) for e in data.get("items", [])) if x]

    def create_event(self, summary: str, start: datetime, end: datetime, description: str = "") -> str:
        body = {"summary": summary, "description": description, "start": {"dateTime": _z(start)}, "end": {"dateTime": _z(end)},
                "extendedProperties": {"private": {"pilot": "hold"}}, "transparency": "opaque"}
        return self.request("POST", f"{API}/events", json=body)["id"]

    def move_event(self, event_id: str, start: datetime, end: datetime) -> None:
        self.request("PATCH", f"{API}/events/{event_id}", json={"start": {"dateTime": _z(start)}, "end": {"dateTime": _z(end)}})

    def delete_event(self, event_id: str) -> None:
        self.request("DELETE", f"{API}/events/{event_id}")
