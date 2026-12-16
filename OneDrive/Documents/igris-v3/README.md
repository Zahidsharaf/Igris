# IGRIS v3

A local-first assistant for Windows that you control by text or voice. A language model **proposes** actions; deterministic code **decides**; you **approve** anything risky; everything is **logged**.

> **Read this first.** The Windows-specific parts (volume, brightness, clipboard, screenshots, lock/sleep/shutdown, named-pipe transport, credential store, native window, global hotkey, microphone) were written without access to a Windows machine and have **never run on Windows**. Everything else was tested (288 tests, including a real browser). Run `python -m igris selftest` on your PC first; see [`docs/STATUS.md`](docs/STATUS.md) and [`docs/MANUAL_TESTS.md`](docs/MANUAL_TESTS.md).

## What's new in v3

- **A redesigned interface** (no build step, no CDN, strict CSP): a living canvas orb that shows what the assistant is doing, smooth scrolling charts with hover tooltips, animated gauges, glass panels, light and dark themes, a command palette (**Ctrl+K**), keyboard shortcuts, a mobile layout with bottom navigation, and respect for "reduce motion". Measured at about 59 frames per second in software-rendered headless Chromium. Screenshots: `docs/screenshots/`.
- **Safer sessions:** the address you open carries a **one-time launch code**, never the session token. It is spent on first load, so a link left in your browser history or process list cannot be replayed.
- **Credential-style files are unreadable** even inside allowed folders (`.env`, `*.pem`, `id_rsa*`, `*.kdbx`, ...), so a request or an injected instruction cannot pull secrets into a cloud prompt. The list is editable.
- **Settings page** with live-applied options, an **audit export**, and **data erase** (chat, memory, reminders, trash, usage, audit) that needs the word WIPE typed.
- **Token budget:** per-provider usage tracking and an optional daily limit that counts remote models only (local models are never metered). Reaching it gives a spoken, clear message instead of a mystery failure.
- **Demo mode:** `python -m igris demo` shows the whole interface with a scripted stand-in and a fake OS layer, behind a permanent banner. Safe on any computer.
- **Number words and timers:** "set the volume to thirty", "set a timer for ten minutes".
- Approval cards focus **Deny** by default and show a countdown ring; a `Permissions-Policy` header blocks camera, microphone and location for the page.

## What it does

- **Typed or spoken commands** ("set volume to 30", "open youtube", "remind me to stretch in 10 minutes", "what's using my memory"), handled by a built-in command router with **no model and no cost**, or by a language model (Gemini, Anthropic, OpenAI-compatible endpoints, local Ollama) with automatic fallback between providers.
- **42 tools** in four risk tiers (T0 read-only ... T3 destructive). T2 and T3 stop and ask you. T3 can only be approved by a **click**, never by voice. See [`docs/PERMISSIONS.md`](docs/PERMISSIONS.md).
- **Honest results.** Each action is read back afterwards and reported as `verified`, `unverified` or `failed`. The spoken reply is produced from that result, never from what the model claimed.
- **Prompt-injection resistant by structure.** After a turn reads outside content (a file, the clipboard, script output), every later action is escalated one tier; destructive ones are refused outright.
- **Undo** for volume, mute, brightness, clipboard, created/moved/renamed files, deletes (moved to a restorable trash), reminders, memories, and pending shutdowns.
- **Panic**: a button in the window and a global hotkey (Ctrl+Alt+Shift+Esc) that cancel pending approvals and block everything except reading.
- **Encrypted memory** of only what you ask it to remember. Passwords, keys, card and ID numbers are refused.
- **Audit log**: append-only and hash-chained (HMAC). Editing, deleting, reordering or truncating entries is detected.
- **Real diagnostics** (Doctor) and a real-time System page (CPU, memory, disk, battery, network traffic, top processes). Nothing is simulated.

## Quick start (Windows 10/11, Python 3.11+)

```powershell
git clone <your repo> igris ; cd igris
.\scripts\setup.ps1              # venv + dependencies + doctor   (add -Voice for microphone support)
.\.venv\Scripts\python -m igris selftest          # verify the OS layer on THIS machine
.\.venv\Scripts\python -m igris set-key gemini    # key goes to Credential Manager (hidden prompt)
.\.venv\Scripts\python -m igris run               # prints an address with a ONE-TIME link; open it
```

In the window: **Models & Keys** -> *Fetch model list* -> choose a model -> *Test connection*. Model names change often, so Igris never ships a default; pick one from your account's live list. **Permissions** shows exactly which folders, apps and sites it may touch (nothing outside your user folders by default).

Without any key, the built-in commands still work. To look around safely first, run `python -m igris demo`.

## Layout

```
src/igris/
  agent.py         the turn pipeline (validate -> policy -> approval -> execute -> verify -> audit -> report)
  policy.py        tiers, escalation, panic, rate limits, loop detection       confirm.py  approvals
  guards.py        path/URL/app/process rules, shared by core AND executor
  executor.py      separate process, authenticated pipe, re-validates every request
  tools/           specs.py (declarations)  impl.py (implementations, run only in the executor)
  adapters/        windows.py (UNVERIFIED), dev.py, fake.py (tests)
  llm/             providers, router, typed errors     brain/  intents, injection guard, prompt
  memory.py  reminders.py  routines.py  audit.py  secrets.py  config.py  doctor.py  telemetry.py
  audio/           voice pipeline (logic tested; hardware path UNVERIFIED)
  server.py        loopback HTTP + Server-Sent Events      usage.py  token usage + budget      demo.py  demo mode
  ui/              the web UI, 15 files: core, icons, fx (animation engine), orb, charts, palette, views_*, app.js, style.css
tests/             288 tests, including a real browser (Chromium) end-to-end suite
docs/              ARCHITECTURE  THREAT_MODEL  STATUS  PERMISSIONS  MANUAL_TESTS  DEPENDENCIES  screenshots/
```

## Testing

```
python -m unittest discover -s tests -t .        # add -W error::ResourceWarning for the strict run
```
The browser tests need `pip install playwright` and `playwright install chromium`; they skip otherwise.
On Windows the tests create their sandboxes outside `AppData` (Igris deliberately refuses to touch it); set `IGRIS_TEST_TMP` to choose where.

## Security in one paragraph

The server listens on `127.0.0.1` only, hands out its session token only in exchange for a single-use launch code, and requires that token on every call; Host/Origin are verified; there is no CORS; the CSP forbids inline script and every external request. The model has no path to approvals, permissions, the audit log or secrets. Keys live in the Windows Credential Manager and are write-only in the UI. Details and the honest list of what is *not* protected: [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md).

## License

Distributed under the MIT License. See [`LICENSE`](LICENSE) for details.
