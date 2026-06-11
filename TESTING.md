# Testing & Runbook — Inbox Agent

The whole point: with `SAFE_MODE=true` (the default), tapping **Send** only *logs* a
fully-formed email — nothing leaves your inbox. So you can walk the entire real pipeline
safely, then flip to live for one controlled send.

## One-time setup

1. `pip install -r requirements.txt` (into the venv).
2. Fill `.env` (already done): `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ANTHROPIC_API_KEY`,
   `UNIPILE_API_KEY`, `UNIPILE_DSN`, `UNIPILE_ACCOUNT_ID`. Leave `SAFE_MODE=true`.
3. Edit `triage_policy.md` and `voice.md` to match your business.

## Start it

```powershell
.\venv\Scripts\python.exe gate.py
```
Stop with **Ctrl+C**. It polls every `POLL_INTERVAL_SECONDS` (default 60s) and pings you
only when there's something to HANDLE or ESCALATE.

## Smoke-test the gate (no inbox needed)

- DM `/test` → you get a fake draft with **Send / Edit / Skip**.
  - **Send** → terminal logs `[OUTBOX] (SAFE_MODE …)`, nothing sent.
  - **Skip** → dismissed.
  - **Edit** → type new text → it re-draws with fresh buttons.

## Test the real pipeline, branch by branch (still SAFE_MODE)

From another address (e.g. your other Gmail) email your connected inbox
(`janssenwilliam331@gmail.com`). Then either wait one poll cycle or DM `/check`.

1. **HANDLE** — send something that clearly wants a reply ("Can you walk Bella Tuesday 2pm?").
   → You get an unprompted ping with a **drafted reply in your voice** + Send / Edit / Skip.
   Tap **Send** → terminal logs `[OUTBOX]`, nothing actually sends.
2. **ESCALATE** — send something sensitive ("Invoice attached — please pay £120").
   → You get a **heads-up** with the summary + reason and **no Send button**.
3. **IGNORE** — send obvious noise (a newsletter). → No ping; just recorded in the log.
4. **Dedupe** — restart the bot. Already-seen emails don't re-trigger; a pending draft's
   buttons still work (drafts are restored from SQLite).
5. **Edit-then-send** — on a real draft, tap **Edit**, revise, then **Send** → `[OUTBOX]`
   shows your edited body with the correct To / Subject.

## Go live (one controlled real send)

6. Set `SAFE_MODE=false` in `.env`, restart the bot.
7. Send yourself one test booking email, wait for the ping, tap **Send** →
   the reply **actually arrives** via Unipile, exactly once.
8. Re-poll / restart → that email is marked replied in SQLite and never re-queues.

## Daily use

Leave `python gate.py` running. It pings you only when there's something to handle or
escalate, and sends only on your tap. Ctrl+C to stop. Flip `SAFE_MODE=true` any time you
want to go back to dry-run.

## The one rule

Every send goes through `deliver()` in `gate.py`, reached only after you tap **Send**.
`SAFE_MODE=true` makes `deliver()` log instead of send. Nothing else can send mail.
