"""
draft.py — write a reply to a HANDLE email in the owner's voice.

Mirrors triage.py: a thin wrapper over Claude that injects the user-owned
`voice.md` (read fresh each call, so edits apply next run) and the incoming
email, and returns a plain-text reply body ready for the gate.

It only ever produces *text*. It cannot send anything — the single send path is
deliver() in gate.py, reached only after a human taps Send (Step 5).
"""

from __future__ import annotations

import logging

from anthropic import AsyncAnthropic

from unipile_client import Email

log = logging.getLogger("draft")

_SYSTEM_TEMPLATE = """You are drafting an email reply on behalf of the account owner.
Write the reply in the owner's own voice, following their voice guide below — its tone,
greeting, sign-off, and do's and don'ts.

Rules:
- Output ONLY the reply body text. No subject line, no "Here is your reply", no commentary,
  no quoting of the original email.
- Write in the first person as the owner. Address the sender naturally.
- Use the incoming email for context (names, dates, the specific request).
- Do not invent facts you don't have (exact prices, availability you're unsure of). When a
  detail is unknown, ask or offer rather than fabricate.
- Keep it concise and natural. Plain text only.

<voice_guide>
{voice}
</voice_guide>"""


class Drafter:
    def __init__(
        self,
        client: AsyncAnthropic,
        model: str,
        voice_path: str = "voice.md",
    ) -> None:
        self.client = client
        self.model = model
        self.voice_path = voice_path

    def _load_voice(self) -> str:
        try:
            with open(self.voice_path, encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            log.warning("%s not found; drafting without a voice guide.", self.voice_path)
            return "(no voice guide provided)"

    async def draft(self, email: Email) -> str | None:
        """Return a plain-text reply body, or None if drafting failed."""
        system = [
            {
                "type": "text",
                "text": _SYSTEM_TEMPLATE.format(voice=self._load_voice()),
                "cache_control": {"type": "ephemeral"},
            }
        ]
        user = (
            f"Reply to this email:\n\n"
            f"From: {email.sender}\n"
            f"Subject: {email.subject}\n\n"
            f"{email.body_plain[:4000]}"
        )
        try:
            resp = await self.client.messages.create(
                model=self.model,
                max_tokens=1024,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
            text = next((b.text for b in resp.content if b.type == "text"), "")
            return text.strip() or None
        except Exception:
            log.exception("Draft failed for %r.", email.subject)
            return None
