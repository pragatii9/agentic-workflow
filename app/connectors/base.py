"""Shared OAuth plumbing for connectors. A connector's job is small: fetch -> list of normalized signal dicts."""
from __future__ import annotations

import logging
import time

import httpx

from ..crypto import decrypt_json, encrypt_json
from ..models import Integration

log = logging.getLogger("pilot.connectors")


class ConnectorError(Exception):
    pass


class OAuthConnector:
    provider = ""
    source = ""
    token_url = ""
    client_id = ""
    client_secret = ""
    extra_refresh: dict = {}

    def __init__(self, db, integration: Integration):
        self.db = db
        self.integ = integration
        self.tokens: dict = decrypt_json(integration.enc_tokens)

    # -- tokens
    def _refresh(self) -> None:
        rt = self.tokens.get("refresh_token")
        if not rt:
            raise ConnectorError("No refresh token stored. Reconnect the account.")
        data = {"grant_type": "refresh_token", "refresh_token": rt, "client_id": self.client_id,
                "client_secret": self.client_secret, **self.extra_refresh}
        r = httpx.post(self.token_url, data=data, timeout=20)
        if r.status_code >= 400:
            raise ConnectorError(f"Token refresh failed ({r.status_code}). Reconnect the account.")
        j = r.json()
        self.tokens["access_token"] = j["access_token"]
        self.tokens["expires_at"] = time.time() + int(j.get("expires_in", 3600))
        if j.get("refresh_token"):
            self.tokens["refresh_token"] = j["refresh_token"]
        self.integ.enc_tokens = encrypt_json(self.tokens)
        self.db.commit()

    def access_token(self) -> str:
        if self.tokens.get("expires_at", 0) - 60 < time.time():
            self._refresh()
        return self.tokens["access_token"]

    def request(self, method: str, url: str, **kw) -> dict:
        for attempt in (1, 2):
            headers = {"Authorization": f"Bearer {self.access_token()}", **kw.pop("headers", {})}
            r = httpx.request(method, url, headers=headers, timeout=25, **kw)
            if r.status_code == 401 and attempt == 1:
                self.tokens["expires_at"] = 0  # force a refresh and retry once
                continue
            if r.status_code >= 400:
                raise ConnectorError(f"{self.provider} API {r.status_code}: {r.text[:300]}")
            return r.json() if r.content else {}
        raise ConnectorError("unreachable")

    # -- interface
    def fetch(self, known: set[str]) -> list[dict]:
        raise NotImplementedError

    def create_draft(self, thread_id: str, to: str, subject: str, body: str) -> str:
        raise ConnectorError(f"{self.provider} cannot create drafts")
