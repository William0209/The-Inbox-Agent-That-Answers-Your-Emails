# Progress — Autonomous Inbox Agent

Tracking where we are and where to pick up. Build sequence and full spec live in
[build-prompt.md](build-prompt.md); the agreed plan is in
`~/.claude/plans/could-you-read-the-zazzy-flame.md`.

**Last updated:** 2026-06-11 — end of Step 4.

---

## ▶️ PICK UP HERE — Step 5 (Wire the gate to real send)

The pipeline now reads → triages → drafts. Step 5 connects it to the Telegram gate and the
real Unipile send. **This is the last build step.** Everything it needs already exists.

1. **HANDLE → push to the gate.** In `process_inbox`, for HANDLE emails with a draft, build a
   `Draft(to=email.from_email, subject="Re: "+email.subject, body=email.draft,
   source_message_id=email.id)` and call `show_gate(TELEGRAM_CHAT_ID, draft, ...)` so the
   owner gets the Send / Edit / Skip ping unprompted. (Poller jobs have `context.bot`.)
2. **ESCALATE → heads-up, NO Send button.** Send a plain message with the email summary +
   reason. No inline keyboard. IGNORE stays silent.
3. **Replace the inside of `deliver()`** with the real send — `await UNIPILE.send_email(
   to_email, to_name, subject, body, reply_to=email.provider_id)` — **respecting SAFE_MODE**
   (SAFE_MODE still just logs `[OUTBOX]`). Change nothing else about the gate.
4. **Idempotency:** carry `source_message_id` on the `Draft`; after a successful send call
   `db.mark_replied(DB_CONN, source_message_id)` and check `db.has_replied` before queueing,
   so a reply is never sent twice (even across restarts). `db.mark_replied`/`has_replied`
   already exist.
5. **Persist PENDING** (optional but in the brief): so a restart doesn't drop queued drafts.
   Can add a `pending` table to `db.py`. Minimum viable: keep in-memory + dedupe on replied.
6. **Write `TESTING.md`** — the end-to-end runbook from build-prompt.md.
7. **Acceptance:** with SAFE_MODE=true, tapping Send logs a fully-formed real email but sends
   nothing; flip SAFE_MODE=false → tapping Send delivers via Unipile exactly once; replied
   email never re-queues.

> Reuse, don't rebuild: `UNIPILE.send_email` (Step 2), `db.mark_replied`/`has_replied`
> (Step 2), `Draft` + `show_gate` + `deliver` + the gate buttons (Step 1) are all ready.

### Open call (your decision, not blocking)
- **Borderline "Security alert" emails** flip ESCALATE/IGNORE. Add an explicit IGNORE line to
  `triage_policy.md` if you want automated Google/account notices always ignored. Demonstrated
  working; otherwise leave as-is (usually ESCALATE — the safe default).
- The `voice.md` / `triage_policy.md` are dog-walking-shaped drafts — edit to match reality.

---

## How to run (current state)

```powershell
# from the project root
.\venv\Scripts\python.exe gate.py
```
Stop with **Ctrl+C**.

Smoke test (no inbox needed): DM the bot `/test` → tap **Send / Edit / Skip**.
Live commands: `/start` (chat id), `/check` (instant inbox scan with categories).

---

## Done so far

### Step 0 — Environment + scaffold ✅
- Installed **Python 3.12.10** (machine had none — only the Windows Store stub), created
  `venv/`.
- Scaffold: `requirements.txt`, `.gitignore`, `.env.example`, `.env` (gitignored).
- Deps installed: python-telegram-bot 22.7, anthropic 0.109.1, httpx, python-dotenv,
  **truststore** (added to fix TLS — see notes).

### Step 1 — Telegram bot + the gate (`gate.py`) ✅
- Created Telegram bot **"Inbox Agent"** via @BotFather; `TELEGRAM_BOT_TOKEN` is in `.env`.
- Built `gate.py`: in-memory `PENDING` store, `Draft` dataclass, inline **Send / Edit / Skip**
  keyboard + callback handler, edit-then-resend flow, `/test` and `/start` commands.
- **`deliver(draft)` is the single send chokepoint** — currently a SAFE_MODE-aware stub that
  logs `[OUTBOX]` and sends nothing. Step 5 replaces only its *inside* with the real Unipile
  send. `SAFE_MODE` defaults to **true**.
- **Smoke test passed** against the live bot: `/test` renders the draft; Send → `[OUTBOX]`
  logged, nothing sent; Skip → dropped; Edit → re-draws with new text.

#### Snags resolved in Step 1
- **No Python on the machine** → installed 3.12 via winget.
- **TLS `CERTIFICATE_VERIFY_FAILED` to Telegram** → local HTTPS inspection (AV/proxy) re-signs
  with a private root CA that certifi doesn't trust. Fixed by adding **`truststore`** and
  calling `truststore.inject_into_ssl()` at the top of `gate.py` (uses the Windows cert store).
  Reuse it in any standalone script that makes HTTPS calls (Unipile/Anthropic).

### Step 2 — Read the real inbox (Unipile) + dedupe + poller ✅
- Unipile: DSN `api26.unipile.com:15640`, access token + Gmail (`janssenwilliam331@gmail.com`,
  `UNIPILE_ACCOUNT_ID=8uNPumbyQPepcRgiaGF7Pw`) all in `.env`. Free trial.
- API (verified live): auth header `X-API-KEY`; base `https://{DSN}/api/v1`;
  `GET /emails?account_id=&role=inbox&limit=` (unread = `read_date` null);
  `POST /emails` (JSON: `account_id`, `to:[{identifier,display_name}]`, `subject`, `body`,
  `reply_to`) for Step 5.
- Built `unipile_client.py` (async httpx; `Email` dataclass; `list_inbox`, `send_email`) and
  `db.py` (SQLite dedupe + `mark_replied`/`has_replied` for Step 5).
- Poller wired into `gate.py` via JobQueue (`POLL_INTERVAL_SECONDS`=60); `/check` for instant
  scans (now lists subjects + categories). `TELEGRAM_CHAT_ID` captured. UTF-8 logging fixed.
- **Acceptance passed:** new unread logged once; dedupe holds across restart; `/check` works.
- Note: the 60s auto-poller usually catches new mail before a manual `/check`, so `/check`
  often reports "nothing new" — that's correct dedupe, not a bug.

### Step 3 — Triage (HANDLE / ESCALATE / IGNORE) ✅
- `triage_policy.md` (user-owned, dog-walking; re-read each poll so edits apply next scan).
- Built `triage.py`: deterministic **always-escalate override** (money/legal/dog-wellbeing
  terms) runs first; otherwise Claude (`MODEL_TRIAGE`=Haiku 4.5) returns strict-JSON
  `{category, reason}` via `output_config` structured outputs, cached policy in `system`.
  **Fails closed to ESCALATE** on any error/unknown category.
- Wired into `process_inbox`; category stored in SQLite and shown in `/check` + logs.
- **Acceptance passed (on real inbox):** bookings→HANDLE, gibberish→IGNORE, Google security
  alert→ESCALATE/IGNORE (borderline), invoice/contract/injury→ESCALATE via override; editing
  the policy changed the classification (model cited the new rule).
- Caveat: policy ~1.9k chars is under Haiku's ~4k-token cache floor, so prompt caching is a
  no-op for now (wired correctly; engages if the policy grows). Haiku variance can flip
  borderline emails — pin them with explicit policy rules.

### Step 4 — Voice guide + drafting ✅
- `voice.md` (user-owned, dog-walking, signs off "Cheers, William"; re-read each draft).
- Built `draft.py` (`Drafter`): for HANDLE emails, Claude (`MODEL_DRAFT`=Haiku 4.5) writes a
  plain-text reply body from `voice.md` + the email. Shares the `AsyncAnthropic` client with
  triage; fails soft (returns None) on error. Added `Email.draft` field.
- Wired into `process_inbox` (HANDLE only); draft previewed in logs and `/check`.
- **Acceptance passed (on real inbox):** both booking emails produced warm, on-voice drafts
  that ask for specifics and don't over-promise; a formal `voice.md` variant flipped the tone
  to "Dear … / Kind regards" — proving edits change behaviour. Drafts go to Telegram as plain
  text (no parse mode), so arbitrary characters can't break rendering.

---

## Roadmap (remaining)

- **Step 5** — Wire `deliver()` to real Unipile send (respect SAFE_MODE), idempotent
  (mark replied in SQLite), HANDLE→gate ping, ESCALATE ping with no Send button; write
  `TESTING.md`; then one controlled live send with `SAFE_MODE=false`. ← next (last step)

## Guardrails (never break)
- One send path only: `deliver()`, reached only after an explicit Send tap.
- `SAFE_MODE=true` by default; never default to live sending.
- Idempotent sends (SQLite); secrets only in `.env`; wrap network calls in try/except;
  Telegram bodies sent so they can never fail to render.

## Files
| File | State |
|------|-------|
| `gate.py` | ✅ spine — app, PENDING, gate buttons, `deliver()` stub, poller, triage, `/test` `/start` `/check` |
| `requirements.txt`, `.gitignore`, `.env.example`, `.env` | ✅ (+ `truststore`) |
| `unipile_client.py` | ✅ Step 2 — async list/send + `Email` |
| `db.py` | ✅ Step 2 — dedupe + replied tracking |
| `triage.py` | ✅ Step 3 — override + Claude classify |
| `triage_policy.md` | ✅ Step 3 — user-owned (dog-walking) |
| `draft.py` | ✅ Step 4 — Claude drafts reply in voice |
| `voice.md` | ✅ Step 4 — user-owned voice guide |
| `TESTING.md` | ⬜ Step 5 |
