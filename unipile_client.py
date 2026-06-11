"""
unipile_client.py — thin async wrapper over the Unipile email API.

Keeps all Unipile HTTP details out of gate.py. Verified against the live API:

  Auth:    header  X-API-KEY: <token>
  Base:    https://{DSN}/api/v1
  List:    GET  /emails?account_id=...&role=inbox&limit=...
           -> {"object","items":[Email...],"cursor"}
  Send:    POST /emails  (JSON: account_id, to:[{identifier,display_name}],
                          subject, body, [reply_to])  -- used in Step 5

Each Email item carries: id (our dedupe key), subject, from_attendee
{display_name, identifier}, date, read_date (null => unread), thread_id,
provider_id, body / body_plain, role.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

import httpx


@dataclass
class Email:
    """Normalized view of one Unipile email."""

    id: str
    subject: str
    from_name: str
    from_email: str
    date: str
    unread: bool
    thread_id: str | None
    provider_id: str | None
    body_plain: str
    body_html: str
    role: str | None
    raw: dict = field(default_factory=dict, repr=False)
    # Filled in by triage (Step 3) / drafting (Step 4); not part of the Unipile payload.
    category: str | None = None
    reason: str | None = None
    draft: str | None = None

    @property
    def sender(self) -> str:
        return f"{self.from_name} <{self.from_email}>" if self.from_name else self.from_email


def _parse_email(d: dict) -> Email:
    fa = d.get("from_attendee") or {}
    return Email(
        id=d.get("id", ""),
        subject=d.get("subject") or "(no subject)",
        from_name=fa.get("display_name") or "",
        from_email=fa.get("identifier") or "",
        date=d.get("date") or "",
        # Unipile sets read_date when the message has been read; absent => unread.
        unread=not d.get("read_date"),
        thread_id=d.get("thread_id"),
        provider_id=d.get("provider_id"),
        body_plain=d.get("body_plain") or "",
        body_html=d.get("body") or "",
        role=d.get("role"),
        raw=d,
    )


class UnipileClient:
    def __init__(
        self,
        dsn: str | None = None,
        api_key: str | None = None,
        account_id: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.dsn = (dsn or os.getenv("UNIPILE_DSN") or "").strip()
        self.api_key = (api_key or os.getenv("UNIPILE_API_KEY") or "").strip()
        self.account_id = (account_id or os.getenv("UNIPILE_ACCOUNT_ID") or "").strip()
        self.base_url = f"https://{self.dsn}/api/v1"
        self.timeout = timeout

    @property
    def is_configured(self) -> bool:
        return bool(self.dsn and self.api_key and self.account_id)

    @property
    def _headers(self) -> dict[str, str]:
        return {"X-API-KEY": self.api_key, "accept": "application/json"}

    async def list_inbox(self, limit: int = 20, unread_only: bool = True) -> list[Email]:
        """Most recent inbox emails (newest first). unread_only filters on the
        per-message read flag client-side, which is reliable regardless of any
        server-side filter quirks."""
        params = {"account_id": self.account_id, "limit": limit, "role": "inbox"}
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.get(
                f"{self.base_url}/emails", params=params, headers=self._headers
            )
            resp.raise_for_status()
            items = resp.json().get("items", [])
        emails = [_parse_email(d) for d in items]
        return [e for e in emails if e.unread] if unread_only else emails

    async def send_email(
        self,
        to_email: str,
        to_name: str | None,
        subject: str,
        body: str,
        reply_to: str | None = None,
    ) -> dict:
        """Send an email. Called ONLY from inside deliver() in Step 5.

        `reply_to` is the provider_id of the email being replied to, so the
        reply threads correctly.
        """
        payload: dict = {
            "account_id": self.account_id,
            "to": [{"identifier": to_email, "display_name": to_name or to_email}],
            "subject": subject,
            "body": body,
        }
        if reply_to:
            payload["reply_to"] = reply_to
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                f"{self.base_url}/emails", json=payload, headers=self._headers
            )
            resp.raise_for_status()
            return resp.json()
