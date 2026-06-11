# Build Brief — Autonomous Inbox Agent with a Human Approval Gate

You are building, with me, a Python agent that runs my email inbox autonomously
**except for the one thing that matters**: it never sends anything until I tap "Send"
in Telegram. Read this whole brief first, then build it **one step at a time, pausing
at each checkpoint** so I can verify before we move on. Do not build all steps in one
pass.

---

## The objective

An always-on agent that:

1. Reads my inbox on a schedule.
2. Triages every email into **HANDLE / ESCALATE / IGNORE**.
3. For HANDLE: drafts a reply in my voice, from a voice-guide file I control.
4. Pings me on Telegram with the draft and **Send / Edit / Skip** buttons.
5. Sends **only** when I tap Send. ESCALATE pings me but offers no Send button.
6. Runs locally on my own machine, started/stopped by hand for now (no cloud, no GPU —
   we use a managed LLM API).

---

## THE ONE RULE THAT CANNOT BREAK

There is exactly one function, `deliver(draft)`, that performs the irreversible
action (sending an email). **Every send path in the entire system goes through it,
and it is only ever called after I explicitly tap Send.** Nothing — not triage, not
drafting, not a scheduler, not an error handler — may send an email by any other route.
The gate is the product. Treat any design that lets mail leave without a tap as a bug.

A `SAFE_MODE` env flag must exist: when `SAFE_MODE=true`, `deliver()` logs the email it
_would_ send instead of actually sending. This lets us test the full pipeline against
my real inbox with zero risk. Default to `SAFE_MODE=true`.

---

## Existing foundation — build ON this, do not rewrite it

There is already a working file `gate.py` in this project: the proven Telegram approval
gate, tested against a fake email. It contains the `PENDING` store, the inline-keyboard
buttons, the callback handlers, and the `deliver()` chokepoint (currently a print stub).
**Extend this file/structure.** In step 5 you will replace the _inside_ of `deliver()`
with the real Unipile send call and change nothing else about the gate.

---

## Stack (pinned where it matters)

- **Python 3.11+**
- **python-telegram-bot v22.x** (async; `Application`, `JobQueue`, `CallbackQueryHandler`).
  Its `JobQueue` IS the scheduler — one long-running process polls the inbox on an
  interval AND listens for my taps. No cron, no second service.
- **Anthropic Claude API** for triage and drafting. Default **both** to **Claude
  Haiku 4.5** (`claude-haiku-4-5-20251001`) — the cheapest current-generation model and
  more than capable of classifying and drafting short replies. Make each configurable via
  env (`MODEL_TRIAGE`, `MODEL_DRAFT`). Only consider bumping `MODEL_DRAFT` to Sonnet 4.6 if
  the drafted voice ever feels too thin; triage should stay on Haiku regardless. Use prompt
  caching on the static voice guide + triage policy to cut repeated-input cost.
- **Unipile** for reading and sending email (multi-inbox, unified API).
  **Before wiring it, fetch the current Unipile API docs and confirm the exact
  endpoints, auth (DSN + API key), and the account/message payload shapes** — do not
  rely on assumed endpoint names.
- **SQLite** (stdlib `sqlite3`) for state: processed-message IDs (dedupe) and a
  persisted record of pending/sent drafts so a restart loses nothing.

---

## Architecture

```
  JobQueue every N min
        │
        ▼
  read unread via Unipile ─→ skip IDs already in SQLite (dedupe)
        │
        ▼
  Claude triage  →  HANDLE / ESCALATE / IGNORE
        │                 │            │
        ▼                 ▼            ▼
  Claude drafts     "needs your    mark seen,
  in my voice        eyes" ping     archive/log
        │                 │
        └───────┬─────────┘
                ▼
        Telegram gate  (Send / Edit / Skip)   ← from gate.py, unchanged
                │ I tap Send
                ▼
        deliver(draft)  →  Unipile send   (or log, if SAFE_MODE)
                │
                ▼
        record as sent in SQLite (idempotent — never send twice)
```

Single process. State persists in SQLite. Secrets live in env vars, never in code.

---

## Manual setup — you guide me through these first (human-only steps)

Before building Step 2, walk me through the accounts and credentials below **one at a
time**: tell me exactly where to click, what to copy, and which variable it goes into,
then wait for me to confirm I've got it before the next one. These are the parts only I
can do by hand. A few rules for this phase:

- **Secrets go into a `.env` file (gitignored), never pasted into this chat.** Ask me to
  put each value in `.env` myself; don't ask me to send you the actual token/key. Load
  `.env` at startup (e.g. python-dotenv).
- **Fetch the current Unipile docs before guiding me** — the dashboard layout, the
  connect-mailbox flow, and the exact field names change, so confirm them live rather
  than working from memory.
- After each item, give me a one-line way to verify it's right.
  **1. Python environment**
- Confirm Python 3.11+, create a venv, and install deps into a `requirements.txt`
  (`python-telegram-bot`, `anthropic`, `python-dotenv`, plus the Unipile HTTP client / `httpx`).
  **2. Telegram bot → `TELEGRAM_BOT_TOKEN`**
- In Telegram, message **@BotFather** → `/newbot` → pick a name and username → it returns
  a bot token. That token goes in `.env` as `TELEGRAM_BOT_TOKEN`.
- (My chat ID, `TELEGRAM_CHAT_ID`, gets captured in Step 2 via `/start` — flag that it's
  coming, don't block on it now.)
  **3. Anthropic API key → `ANTHROPIC_API_KEY`**
- Guide me to the Anthropic Console → API Keys → create a key, and remind me the account
  needs billing/credit set up. Key goes in `.env`.
  **4. Unipile → `UNIPILE_API_KEY`, `UNIPILE_DSN`, `UNIPILE_ACCOUNT_ID`**
- Sign up for Unipile (free trial). From the dashboard, capture the **API key** and the
  **DSN** (the account-specific API host) → `.env`.
- **Connect my mailbox:** use Unipile's hosted "connect account" flow to authorize my
  Gmail. _This is where Gmail comes in_ — on the Unipile track I do **not** set up the raw
  Gmail API or a Google Cloud OAuth app myself; I just log into Google through Unipile's
  flow and grant access. Confirm the current steps from Unipile's docs and walk me through
  the Google consent screen.
- Once connected, retrieve the **account_id** Unipile assigns to that mailbox →
  `UNIPILE_ACCOUNT_ID`. Verify by listing my recent emails through Unipile and showing me
  one subject line, so we know the connection actually works before building on it.
  **5. Voice guide + triage policy → `voice.md`, `triage_policy.md`**
- Help me draft `voice.md`: tone, default greeting/sign-off, do's and don'ts, and 2–3
  short example replies.
- Help me draft `triage_policy.md`: what my business is, and concrete rules for what's
  HANDLE vs ESCALATE vs IGNORE. Both are content only I can provide — prompt me for them.
  When all five are confirmed and the Unipile list-emails check passes, move on to Step 2.

---

## Build sequence — stop at each checkpoint

### Step 2 — Capture my chat ID + read the real inbox

- Add a `/start` handler that replies with my Telegram chat ID; I'll put it in env as
  `TELEGRAM_CHAT_ID` so the poller can ping me unprompted.
- Wire Unipile: list unread emails for my connected account.
- Add SQLite dedupe so the same message is never processed twice.
- Add a JobQueue job (default interval **60 seconds**, env-configurable via
  `POLL_INTERVAL_SECONDS`) that fetches unread and, for now, just logs subjects + sender.
- Add a `/check` command that triggers an immediate poll on demand, so I never have to
  wait for the next tick when I know an email just arrived. It runs the exact same
  fetch-and-process path as the scheduled job (no duplicate logic).
- **Acceptance:** running the bot, I see new unread emails logged once each; restarting
  does not re-log old ones; `/check` forces an instant scan.

### Step 3 — Triage

- Create `triage_policy.md` — a plain file I write and own — describing my business and
  what counts as HANDLE vs ESCALATE vs IGNORE (e.g. "dog-walking bookings, schedule
  changes, and client questions = HANDLE; invoices / contracts / anything about money =
  ESCALATE; newsletters, receipts, platform notifications = IGNORE"). Inject it into the
  triage system prompt so classification follows MY rules, not generic guesswork.
- For each new email, call Claude to classify **HANDLE / ESCALATE / IGNORE** against that
  policy and return a short reason, as strict JSON (instruct the model to output JSON
  only; parse safely).
- Keep the "always-escalate" hard override (trigger terms / sender patterns) as a
  deterministic safety net that forces ESCALATE regardless of the model's call.
- **Acceptance:** every new email gets a category + reason that visibly follows
  `triage_policy.md`; editing the policy changes behaviour on the next run; the override
  forces ESCALATE when it should.

### Step 4 — Voice guide + drafting

- Create `voice.md` — a plain file I own: tone, default sign-off, do's/don'ts, a couple
  of example replies. Inject it into the drafting system prompt.
- For HANDLE emails, draft a reply using `voice.md` + the email thread context.
- Fix Telegram formatting safety: real email bodies can contain characters that break
  Telegram parsing — escape them (or send plain text) so a draft can never silently fail
  to render in the gate.
- **Acceptance:** HANDLE emails produce a draft that visibly follows `voice.md`; editing
  `voice.md` changes the tone on the next run; no draft ever fails to render.

### Step 5 — Wire the gate to real send

- HANDLE → push the draft into the existing `PENDING` store and ping me via the gate
  (Send / Edit / Skip).
- ESCALATE → ping me with the email summary and a link/preview, **no Send button**.
- Replace the inside of `deliver()` with the real Unipile send (respecting `SAFE_MODE`).
  **Change nothing else about the gate.** After a successful send, mark the message as
  replied in SQLite so it's never re-queued.
- **Acceptance:** with `SAFE_MODE=true`, tapping Send logs a fully-formed real email but
  sends nothing. Flipping `SAFE_MODE=false` and tapping Send actually delivers via
  Unipile, exactly once.

### Staying local — no deployment for now

- We run this on my own machine; do not set up any VPS, systemd, or Docker deployment.
- Just keep a current `requirements.txt` so I can recreate the environment, and make sure
  the bot starts with a single `python` command and stops cleanly with Ctrl+C.
- **Acceptance:** from a fresh checkout, `pip install -r requirements.txt`, set the env
  vars, `python` it, and it runs.

---

## Guardrails (non-negotiable)

- Nothing sends except through `deliver()`, only after an explicit Send tap.
- `SAFE_MODE=true` by default; never default to live sending.
- Idempotent sends — track sent message IDs in SQLite; never send the same reply twice.
- All secrets in env vars (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ANTHROPIC_API_KEY`,
  `UNIPILE_API_KEY`, `UNIPILE_DSN`, `UNIPILE_ACCOUNT_ID`). Never hardcode them; never log
  full secrets.
- Wrap API/network calls in try/except; a failure on one email must not crash the loop or
  cause a send. On error, log and move on.
- Telegram bodies must be escaped so a draft can never fail to render.

---

## Usage & test flow (how I actually exercise it)

This is the end-to-end runbook once the build is done. Also build a short `TESTING.md`
that captures it. The whole point: I can run the **full real pipeline** safely because
`SAFE_MODE=true` means taps only _log_ a send — so I walk every branch before going live.

**One-time setup**

1. `pip install -r requirements.txt`
2. Set env vars: `TELEGRAM_BOT_TOKEN`, `ANTHROPIC_API_KEY`, `UNIPILE_API_KEY`,
   `UNIPILE_DSN`, `UNIPILE_ACCOUNT_ID`. Leave `SAFE_MODE=true`.
3. Connect my mailbox in Unipile and confirm `UNIPILE_ACCOUNT_ID` points at it.
4. Edit `voice.md` with my tone, sign-off, and a couple of example replies.
5. Start the bot, DM it `/start`, copy the chat ID it returns into `TELEGRAM_CHAT_ID`,
   then restart so the poller can ping me unprompted.
   **Smoke test the gate (no inbox needed)**
6. DM `/test` → I should get a fake draft with Send / Edit / Skip. Tap **Send** → with
   `SAFE_MODE=true` the terminal logs `[OUTBOX]` and nothing actually sends. Tap **Skip**
   → nothing. Tap **Edit**, type new text → it re-draws with fresh buttons.

**Test the real pipeline, branch by branch (still in SAFE_MODE)** 7. From another address, email my connected inbox something that clearly warrants a reply
(e.g. "Can you do Tuesday 2pm?"). Tap `/check` (or wait one poll cycle) → I should get a
Telegram ping with a drafted reply in my voice + buttons → **HANDLE** works. 8. Send something that should be flagged (e.g. an invoice / contract / "please send
payment"). I should get an **ESCALATE** heads-up with the email summary and **no Send
button** → escalation works. 9. Send obvious noise (newsletter / receipt). It should be logged as **IGNORE** with no
ping → ignore works. 10. Confirm **dedupe**: restart the bot. None of the already-processed emails re-trigger. 11. Confirm the **edit-then-send** path on a real draft, and that tapping **Send** in
SAFE_MODE logs a fully-formed real email (correct To / Subject / body) but sends nothing.

**Go live (one controlled real send)** 12. Set `SAFE_MODE=false`. Send myself one test email, wait for the ping, tap **Send**,
and verify the reply actually arrives via Unipile — exactly once. 13. Re-poll / restart to confirm that replied email is marked done and never re-queues.

**Daily use** 14. Leave `python …` running. It polls on the interval, pings me only when there's
something to handle or escalate, and sends only on my tap. Ctrl+C to stop.

---

## How to work with me

- Verify current docs for Unipile and python-telegram-bot before writing integration code;
  don't trust assumed endpoint or method names.
- Build **one step at a time**. At each checkpoint, show me what to run and what I should
  see, then wait for my confirmation before continuing.
- Keep the code readable and commented at the decision points (especially anything near
  `deliver()`).
- If a design choice is ambiguous, ask one sharp question rather than guessing.
  Start by reading `gate.py`, then propose your plan for Step 2 and wait for my go-ahead.
