"""
triage.py — classify each email HANDLE / ESCALATE / IGNORE with Claude.

Two layers, safety-first:

  1. A deterministic **always-escalate override** (money / legal / a dog's
     wellbeing). If a trigger term hits, we return ESCALATE without ever asking
     the model. This is a hard safety net that no prompt can talk its way past.

  2. Otherwise, Claude (Haiku 4.5 by default) classifies against the user-owned
     `triage_policy.md`, returning strict JSON {category, reason}.

The policy file is read fresh each call, so editing it changes behaviour on the
next poll — and an unchanged file keeps the prompt-cache prefix byte-stable.

If anything goes wrong (API error, unparseable output, unknown category) we fail
**closed** to ESCALATE — never silently HANDLE an email we couldn't classify.
"""

from __future__ import annotations

import json
import logging
import re

from anthropic import AsyncAnthropic

from unipile_client import Email

log = logging.getLogger("triage")

VALID = {"HANDLE", "ESCALATE", "IGNORE"}

# Deterministic safety net. If any of these appear in the subject/body, force
# ESCALATE regardless of the model. Tune freely — kept deliberately broad.
ESCALATE_TERMS = [
    "invoice", "payment", "pay ", "paid", "refund", "chargeback", "deposit",
    "bank", "iban", "wire transfer", "price", "pricing", "quote", "billing",
    "contract", "agreement", "legal", "lawyer", "liability", "insurance",
    "dispute", "claim", "lawsuit",
    "emergency", "urgent", "injured", "injury", "hurt", "sick", "vet ",
    "bleeding", "lost", "ran away", "escaped", "accident", "bitten", "bite",
    "complaint",
]

# Static instruction wrapped around the user's policy. Lives in the cached
# system block; the email itself goes in the (uncached) user turn.
_SYSTEM_TEMPLATE = """You are an email-triage assistant for a small business owner.

Classify each email into exactly one category:
- HANDLE   — routine messages the owner can reply to in their own voice
- ESCALATE — needs the owner's personal attention; must NOT be auto-replied
- IGNORE   — no reply needed (newsletters, receipts, notifications, spam)

Apply the owner's policy below as the source of truth. When uncertain, choose
ESCALATE. Respond with the classification only.

<triage_policy>
{policy}
</triage_policy>"""

# Strict-JSON schema for the classification (structured outputs).
_SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": ["HANDLE", "ESCALATE", "IGNORE"]},
        "reason": {"type": "string"},
    },
    "required": ["category", "reason"],
    "additionalProperties": False,
}


def _extract_json(text: str) -> dict:
    """Best-effort JSON parse: try the whole string, else the first {...} block."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            return json.loads(match.group(0))
        raise


class Triage:
    def __init__(
        self,
        client: AsyncAnthropic,
        model: str,
        policy_path: str = "triage_policy.md",
    ) -> None:
        self.client = client
        self.model = model
        self.policy_path = policy_path

    def _load_policy(self) -> str:
        try:
            with open(self.policy_path, encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            log.warning("%s not found; classifying without a policy.", self.policy_path)
            return "(no policy provided)"

    def _override(self, email: Email) -> str | None:
        """Return a reason string if the hard override forces ESCALATE, else None."""
        haystack = f"{email.subject}\n{email.body_plain}".lower()
        for term in ESCALATE_TERMS:
            if term in haystack:
                return f"Auto-escalated: matched trigger term '{term.strip()}'."
        return None

    async def classify(self, email: Email) -> tuple[str, str]:
        """Return (category, reason). Fails closed to ESCALATE on any error."""
        # 1. Deterministic safety net first.
        forced = self._override(email)
        if forced:
            return "ESCALATE", forced

        # 2. Ask Claude against the policy.
        system = [
            {
                "type": "text",
                "text": _SYSTEM_TEMPLATE.format(policy=self._load_policy()),
                "cache_control": {"type": "ephemeral"},
            }
        ]
        user = (
            f"From: {email.sender}\n"
            f"Subject: {email.subject}\n\n"
            f"Body:\n{email.body_plain[:4000]}"
        )

        try:
            resp = await self._create(system, user)
            text = next((b.text for b in resp.content if b.type == "text"), "")
            data = _extract_json(text)
            category = data.get("category", "").upper()
            reason = data.get("reason", "").strip()
            if category not in VALID:
                log.warning("Model returned unknown category %r; escalating.", category)
                return "ESCALATE", "Unrecognized classification — escalated for safety."
            return category, reason or "(no reason given)"
        except Exception:
            log.exception("Triage call failed for %r; escalating.", email.subject)
            return "ESCALATE", "Triage error — escalated for safety."

    async def _create(self, system, user):
        """messages.create with structured outputs, falling back gracefully if the
        installed SDK doesn't accept output_config."""
        kwargs = dict(
            model=self.model,
            max_tokens=512,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        try:
            return await self.client.messages.create(
                **kwargs,
                output_config={"format": {"type": "json_schema", "schema": _SCHEMA}},
            )
        except TypeError:
            # Older SDK without output_config — the system prompt still asks for
            # JSON-only, and _extract_json handles the rest.
            return await self.client.messages.create(**kwargs)
