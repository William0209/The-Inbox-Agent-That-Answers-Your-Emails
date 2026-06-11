"""
gate.py — the Telegram approval gate.

This is the spine of the whole agent. The product rule:

    There is exactly ONE function that performs the irreversible action of
    sending an email — `deliver()` — and it is only ever reached after the
    human taps "Send" in Telegram.

Right now (Step 1) `deliver()` is a stub: it logs the email it WOULD send.
In Step 5 we replace only the *inside* of `deliver()` with the real Unipile
send and change nothing else about the gate. Triage, drafting, the poller —
none of them get their own send path. Everything funnels through here.

A `SAFE_MODE` flag (default true) makes even a live build only log instead of
send, so the full pipeline can be exercised against a real inbox with zero risk.

Run it:  python gate.py
Smoke test:  DM the bot /test  →  tap Send / Edit / Skip.
"""

from __future__ import annotations

import logging
import os
import sys
import uuid
from dataclasses import dataclass, field

# Make stdout UTF-8 so em-dashes / emoji in logs render instead of mojibake on
# the Windows console (cp1252 by default). Display-only; no effect on Telegram.
try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

# Use the OS (Windows) certificate store for TLS verification instead of the
# bundled certifi store. Needed when antivirus/firewall HTTPS inspection (or a
# corporate proxy) re-signs traffic with a private root CA that certifi doesn't
# know about but the Windows trust store does. Must run before any TLS call.
import truststore

truststore.inject_into_ssl()

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import db
from unipile_client import Email, UnipileClient
from triage import Triage
from draft import Drafter

# --------------------------------------------------------------------------- #
# Config & logging
# --------------------------------------------------------------------------- #

load_dotenv()  # pull secrets from .env into the environment

logging.basicConfig(
    format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
    level=logging.INFO,
)
# python-telegram-bot is chatty at INFO on the network layer; quiet it down.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("gate")


def _env_bool(name: str, default: bool) -> bool:
    """Parse a boolean env var ('true'/'1'/'yes' → True), defaulting safely."""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"true", "1", "yes", "on"}


# SAFE_MODE defaults to True. We NEVER default to live sending. The only way
# mail actually leaves is an explicit SAFE_MODE=false in .env.
SAFE_MODE = _env_bool("SAFE_MODE", True)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "60"))
DB_PATH = os.getenv("DB_PATH", db.DEFAULT_DB_PATH)
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
MODEL_TRIAGE = os.getenv("MODEL_TRIAGE", "claude-haiku-4-5-20251001")
MODEL_DRAFT = os.getenv("MODEL_DRAFT", "claude-haiku-4-5-20251001")

# Shared singletons: one Unipile client (reads creds from env) and one SQLite
# connection for the whole single-process app.
UNIPILE = UnipileClient()
DB_CONN = db.connect(DB_PATH)

# Triage + drafting are enabled only once an Anthropic key is present. Built
# lazily in main() so importing the module never requires the key.
TRIAGE: Triage | None = None
DRAFTER: Drafter | None = None


# --------------------------------------------------------------------------- #
# Draft model & in-memory pending store
# --------------------------------------------------------------------------- #


@dataclass
class Draft:
    """A reply waiting for the human's decision at the gate.

    `source_message_id` lets Step 5 mark the originating email as replied
    (idempotency). `reply_to` is the email's provider_id so the reply threads.
    """

    to: str
    subject: str
    body: str
    source_message_id: str | None = None
    to_name: str | None = None
    reply_to: str | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)


# Drafts awaiting a decision, keyed by draft id. In-memory for now; Step 2/5
# persist this to SQLite so a restart loses nothing.
PENDING: dict[str, Draft] = {}

# Chats currently in "send me the revised text" mode, mapping chat_id -> draft id.
AWAITING_EDIT: dict[int, str] = {}


# --------------------------------------------------------------------------- #
# THE CHOKEPOINT — the one and only send path
# --------------------------------------------------------------------------- #


async def deliver(draft: Draft) -> None:
    """Perform the irreversible action: send the email.

    >>> THIS IS THE ONLY FUNCTION ALLOWED TO SEND MAIL. <<<
    It is reached exclusively from the Send button's callback, i.e. only after
    the human explicitly tapped Send. Do not add any other send path anywhere.

    When SAFE_MODE is on it MUST never do anything irreversible — it only logs
    the email it WOULD send. Only with SAFE_MODE=false does a real email leave,
    via Unipile. This is the entire safety contract of the product.
    """
    if SAFE_MODE:
        log.info(
            "[OUTBOX] (SAFE_MODE — not actually sent)\n"
            "         To:      %s\n"
            "         Subject: %s\n"
            "         Body:\n%s",
            draft.to,
            draft.subject,
            _indent(draft.body),
        )
        return

    # SAFE_MODE is off — the one place a real email is sent. Everything upstream
    # (poll, triage, draft, the gate) exists to get a human's tap to this line.
    await UNIPILE.send_email(
        to_email=draft.to,
        to_name=draft.to_name,
        subject=draft.subject,
        body=draft.body,
        reply_to=draft.reply_to,
    )
    log.info("[OUTBOX] Sent via Unipile — To: %s | Subject: %s", draft.to, draft.subject)


def _indent(text: str, prefix: str = "             ") -> str:
    return "\n".join(prefix + line for line in text.splitlines())


# --------------------------------------------------------------------------- #
# Gate UI
# --------------------------------------------------------------------------- #


def _gate_keyboard(draft_id: str) -> InlineKeyboardMarkup:
    """Send / Edit / Skip buttons. callback_data is 'action:draft_id'
    (well under Telegram's 64-byte limit)."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Send", callback_data=f"send:{draft_id}"),
                InlineKeyboardButton("✏️ Edit", callback_data=f"edit:{draft_id}"),
                InlineKeyboardButton("🚫 Skip", callback_data=f"skip:{draft_id}"),
            ]
        ]
    )


def _render_draft(draft: Draft) -> str:
    """Plain-text rendering of a draft for the gate message.

    Sent as plain text (no Markdown/HTML parse mode) so arbitrary email content
    can never break Telegram parsing and silently fail to render. Step 4
    revisits this when real email bodies flow through.
    """
    return (
        "📬 Draft reply — your call:\n\n"
        f"To: {draft.to}\n"
        f"Subject: {draft.subject}\n"
        "—\n"
        f"{draft.body}"
    )


async def show_gate(chat_id: int, draft: Draft, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Store the draft as pending (in memory AND SQLite, so a restart keeps the
    buttons working) and present it with Send / Edit / Skip."""
    PENDING[draft.id] = draft
    db.save_pending(
        DB_CONN,
        draft_id=draft.id,
        source_message_id=draft.source_message_id,
        to_email=draft.to,
        to_name=draft.to_name,
        subject=draft.subject,
        body=draft.body,
        reply_to=draft.reply_to,
    )
    await context.bot.send_message(
        chat_id=chat_id,
        text=_render_draft(draft),
        reply_markup=_gate_keyboard(draft.id),
    )


# --------------------------------------------------------------------------- #
# Handlers
# --------------------------------------------------------------------------- #


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Reply with the chat id so it can be put in .env as TELEGRAM_CHAT_ID,
    which lets the poller (Step 2) ping unprompted."""
    chat_id = update.effective_chat.id
    await update.message.reply_text(
        "👋 This is your inbox agent's approval gate.\n\n"
        f"Your chat id is: {chat_id}\n\n"
        "Put it in .env as TELEGRAM_CHAT_ID and restart, so I can ping you "
        "unprompted once the poller is wired up.\n\n"
        "Try /test to see the Send / Edit / Skip gate."
    )


async def cmd_test(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Push a fake draft into the gate — exercises the full approval flow with
    no inbox or LLM involved."""
    draft = Draft(
        to="someone@example.com",
        subject="Re: Can you do Tuesday 2pm?",
        body=(
            "Hi Sam,\n\n"
            "Tuesday at 2pm works great — I'll see you then.\n\n"
            "Best,\nWilliam"
        ),
    )
    await show_gate(update.effective_chat.id, draft, context)


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle a Send / Edit / Skip tap."""
    query = update.callback_query
    await query.answer()  # stop Telegram's loading spinner

    action, _, draft_id = query.data.partition(":")
    draft = PENDING.get(draft_id)

    if draft is None:
        # Already actioned, or lost on a restart (in-memory store for now).
        await query.edit_message_text("⌛ This draft is no longer pending.")
        return

    if action == "send":
        # The ONLY route to deliver(). We are here strictly because the human
        # tapped Send on this specific draft.
        # Idempotency: never send twice for the same originating email.
        if draft.source_message_id and db.has_replied(DB_CONN, draft.source_message_id):
            PENDING.pop(draft_id, None)
            db.delete_pending(DB_CONN, draft_id)
            await query.edit_message_text("✅ Already sent earlier — not sending again.")
            return
        try:
            await deliver(draft)
        except Exception:
            log.exception("deliver() failed for draft %s", draft_id)
            await query.edit_message_text(
                "⚠️ Send failed — nothing left the building. Check the logs."
            )
            return
        # Only record a real send. In SAFE_MODE nothing was sent, so we don't
        # mark the email replied (lets you re-test the same email later).
        if not SAFE_MODE and draft.source_message_id:
            db.mark_replied(DB_CONN, draft.source_message_id)
        PENDING.pop(draft_id, None)
        db.delete_pending(DB_CONN, draft_id)
        note = " (SAFE_MODE — logged, not actually sent)" if SAFE_MODE else ""
        await query.edit_message_text(f"✅ Sent{note}.\n\nSubject: {draft.subject}")

    elif action == "skip":
        PENDING.pop(draft_id, None)
        db.delete_pending(DB_CONN, draft_id)
        await query.edit_message_text(f"🚫 Skipped.\n\nSubject: {draft.subject}")

    elif action == "edit":
        # Keep the draft pending; wait for the next plain-text message from this
        # chat and treat it as the revised body.
        AWAITING_EDIT[update.effective_chat.id] = draft_id
        await query.edit_message_text(
            "✏️ Send me the revised reply text and I'll re-draw the gate.\n\n"
            f"Subject: {draft.subject}"
        )


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Catch the revised body after an Edit tap; ignore stray chatter otherwise."""
    chat_id = update.effective_chat.id
    draft_id = AWAITING_EDIT.get(chat_id)
    if draft_id is None:
        return  # not in edit mode — nothing to do

    draft = PENDING.get(draft_id)
    AWAITING_EDIT.pop(chat_id, None)
    if draft is None:
        await update.message.reply_text("⌛ That draft is no longer pending.")
        return

    draft.body = update.message.text
    await update.message.reply_text("Updated. Here it is again:")
    await show_gate(chat_id, draft, context)


# --------------------------------------------------------------------------- #
# Inbox poller
# --------------------------------------------------------------------------- #


async def process_inbox(context: ContextTypes.DEFAULT_TYPE) -> list[Email]:
    """Fetch unread inbox emails, log each NEW one, and record it so it is never
    processed twice. Shared by the scheduled poll AND /check — one code path, no
    duplicated logic. Returns the list of newly-seen emails.

    Triage (Step 3) and drafting (Step 4) will hook in where we currently just
    log + record. Nothing here can send mail.
    """
    if not UNIPILE.is_configured:
        log.warning(
            "Unipile not configured (need UNIPILE_DSN, UNIPILE_API_KEY, "
            "UNIPILE_ACCOUNT_ID). Skipping poll."
        )
        return []

    try:
        emails = await UNIPILE.list_inbox(limit=20, unread_only=True)
    except Exception:
        # A network/API hiccup must never crash the loop or trigger a send.
        log.exception("Inbox fetch failed; will retry next poll.")
        return []

    new: list[Email] = []
    for email in emails:
        if not email.id or db.is_processed(DB_CONN, email.id):
            continue

        # Triage (Step 3). If triage isn't configured yet, leave category unset.
        if TRIAGE is not None:
            email.category, email.reason = await TRIAGE.classify(email)
        log.info(
            "NEW unread  | %-8s | from: %s | subject: %s | reason: %s",
            email.category or "(no triage)",
            email.sender,
            email.subject,
            email.reason or "-",
        )

        # Route by category (Step 5). HANDLE → draft + push to the gate (Send /
        # Edit / Skip). ESCALATE → heads-up with NO Send button. IGNORE → silent.
        # Nothing is sent here; HANDLE only *queues* a draft for the human.
        try:
            if email.category == "HANDLE":
                if DRAFTER is not None:
                    email.draft = await DRAFTER.draft(email)
                await _ping_handle(context, email)
            elif email.category == "ESCALATE":
                await _ping_escalate(context, email)
        except Exception:
            # A ping failure must not crash the loop or block recording.
            log.exception("Ping failed for %r; recording anyway.", email.subject)

        new.append(email)
        db.mark_processed(
            DB_CONN,
            email.id,
            subject=email.subject,
            sender=email.sender,
            category=email.category,
        )

    if not new:
        log.info("Poll: no new unread emails.")
    return new


def _reply_subject(subject: str) -> str:
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


async def _ping_handle(context: ContextTypes.DEFAULT_TYPE, email: Email) -> None:
    """Queue a HANDLE draft into the gate and ping the owner."""
    if not TELEGRAM_CHAT_ID:
        log.warning("TELEGRAM_CHAT_ID not set — can't ping. DM /start and set it in .env.")
        return
    if not email.draft:
        # Drafting failed — don't drop it silently; escalate for a human.
        await _ping_escalate(context, email, header="Couldn't draft a reply — your call")
        return
    draft = Draft(
        to=email.from_email,
        to_name=email.from_name,
        subject=_reply_subject(email.subject),
        body=email.draft,
        source_message_id=email.id,
        reply_to=email.provider_id,
    )
    await show_gate(int(TELEGRAM_CHAT_ID), draft, context)


async def _ping_escalate(
    context: ContextTypes.DEFAULT_TYPE,
    email: Email,
    header: str = "Needs your eyes (ESCALATE)",
) -> None:
    """Heads-up for an ESCALATE email — summary + preview, NO Send button."""
    if not TELEGRAM_CHAT_ID:
        log.warning("TELEGRAM_CHAT_ID not set — can't send escalation ping.")
        return
    preview = (email.body_plain or "").strip()[:500]
    text = (
        f"🔔 {header}\n\n"
        f"From: {email.sender}\n"
        f"Subject: {email.subject}\n"
        f"Why: {email.reason or '-'}\n"
        "—\n"
        f"{preview}"
    )
    await context.bot.send_message(chat_id=int(TELEGRAM_CHAT_ID), text=text)


async def poll_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """JobQueue callback — runs every POLL_INTERVAL_SECONDS."""
    await process_inbox(context)


async def cmd_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Force an immediate scan instead of waiting for the next tick — same path
    as the scheduled job. Reports the subjects it newly found."""
    await update.message.reply_text("🔍 Scanning your inbox…")
    new = await process_inbox(context)
    if new:
        counts: dict[str, int] = {}
        for e in new:
            counts[e.category or "?"] = counts.get(e.category or "?", 0) + 1
        summary = ", ".join(f"{n} {cat}" for cat, n in counts.items())
        # HANDLE drafts and ESCALATE heads-ups were just sent as their own
        # messages by process_inbox; this is only the tally.
        await update.message.reply_text(f"Done — {len(new)} new ({summary}). See above ↑")
    else:
        await update.message.reply_text(
            "Done — nothing new (anything already seen is deduped, and the "
            "60s auto-poller may have grabbed it first)."
        )


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main() -> None:
    if not TELEGRAM_BOT_TOKEN:
        raise SystemExit(
            "TELEGRAM_BOT_TOKEN is not set. Create a bot with @BotFather, then "
            "put the token in .env as TELEGRAM_BOT_TOKEN."
        )

    # Build triage + drafting now that the loop is about to start. Without a key,
    # the poller still runs and just logs emails without a category or draft.
    global TRIAGE, DRAFTER
    if ANTHROPIC_API_KEY:
        from anthropic import AsyncAnthropic

        client = AsyncAnthropic()  # one shared client for triage + drafting
        TRIAGE = Triage(client, model=MODEL_TRIAGE)
        DRAFTER = Drafter(client, model=MODEL_DRAFT)
    else:
        log.warning("ANTHROPIC_API_KEY not set — triage + drafting disabled (logged only).")

    # Reload any drafts that were awaiting a decision before the last shutdown,
    # so the inline Send/Edit/Skip buttons on old messages keep working.
    restored = 0
    for row in db.load_pending(DB_CONN):
        PENDING[row["draft_id"]] = Draft(
            to=row["to_email"],
            subject=row["subject"],
            body=row["body"],
            source_message_id=row["source_message_id"],
            to_name=row["to_name"],
            reply_to=row["reply_to"],
            id=row["draft_id"],
        )
        restored += 1
    if restored:
        log.info("Restored %d pending draft(s) from a previous run.", restored)

    log.info(
        "Starting gate. SAFE_MODE=%s | poll=%ss | unipile=%s | triage=%s | draft=%s",
        SAFE_MODE,
        POLL_INTERVAL_SECONDS,
        UNIPILE.is_configured,
        TRIAGE is not None,
        DRAFTER is not None,
    )

    app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("test", cmd_test))
    app.add_handler(CommandHandler("check", cmd_check))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    # The JobQueue IS our scheduler: one process polls the inbox AND listens for
    # taps. First run after 5s, then every POLL_INTERVAL_SECONDS.
    if UNIPILE.is_configured:
        app.job_queue.run_repeating(poll_job, interval=POLL_INTERVAL_SECONDS, first=5)
    else:
        log.warning("Poller disabled until Unipile creds are set in .env.")

    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
