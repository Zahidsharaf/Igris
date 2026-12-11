# Status (honest)

Last full run, Linux sandbox, Python 3.12: **288 tests, 286 pass, 2 skipped** (Windows-only named-pipe tests). 6,688 lines of Python, 1,196 of UI (15 files), 2,954 of tests. Real Chromium drove the UI in 22 end-to-end tests and measured about 59 frames/s in software rendering (screenshots in `docs/screenshots/`, 17 of them).

Legend: ✅ implemented and tested here · 🟡 implemented, **never run on its real target** · ❌ not implemented

## Core
| Area | | Notes |
|---|---|---|
| Strict schemas, 42 tools in 4 tiers, policy engine, tier escalation, panic, rate limits, loop detection | ✅ | `test_policy`, `test_agent` |
| Approval broker (T3 by click only), grants for T2 | ✅ | |
| Executor process, HMAC-authenticated socket, re-validation, restart, timeouts, scrubbed env | ✅ | AF_UNIX tested; Windows named pipe 🟡 (tests written, skipped here) |
| Read-back verification, undo (volume, mute, brightness, clipboard, files, trash, reminders, memory, shutdown) | ✅ | with a fake adapter that can lie |
| Audit chain (HMAC + anchor), Doctor with real checks, secret scan | ✅ | |
| Encrypted memory with consent rules, reminders, routines, dry-run | ✅ | |
| Secret/ID redaction before cloud calls; key storage via keyring | ✅ / 🟡 | redaction tested; keyring never run here |
| Loopback server hardening, SSE, token, CSP | ✅ | |
| Web UI v3: chat with live orb, approvals with countdown, activity timeline, system gauges and charts, permissions, memory, automations, models & keys, doctor, settings; light/dark themes; command palette; mobile layout | ✅ | 22 real-browser tests: XSS attempt, zero external requests, single-use launch link, no animation-loop leaks, no overflow on a 390 px screen |
| One-time launch codes, sensitive-file blocklist, Permissions-Policy header | ✅ | `test_server.LaunchCodes`, `SensitiveFiles` |
| Settings API, data erase with typed confirmation, audit export and reset | ✅ | `test_batch2` |
| Token usage tracking and daily budget (remote models only) | ✅ | `test_batch2.UsageAndBudget` |
| Demo mode (`igris demo`) | ✅ | `test_batch2.DemoMode`, `test_e2e_ui.test_21` |
| Number words and timers in the built-in command router | ✅ | `test_brain_units` |

## Models
| | | |
|---|---|---|
| OpenAI-compatible (Gemini, OpenAI, Groq, Ollama) and Anthropic clients, typed errors, fallback, circuit breaker | ✅ vs fake servers | **Never run against the real services** (no network). Gemini's endpoint was checked against Google's docs; a live model list showed some listed models are unavailable to new accounts, so use *Test connection*. |
| Live model list + suggestion + `placeholder` rejection | ✅ | |

## Windows-only (all 🟡)
`WindowsAdapter` (pycaw volume/mute, brightness, clipboard, screenshot, lock, sleep, shutdown/abort, media keys, optional pyautogui), `os.startfile` launching, named pipe, single-instance lock (msvcrt), pywebview window, global panic hotkey, `setup.ps1`, CI workflow, COM initialisation on the worker thread. **First step on your PC: `python -m igris selftest`** (reads back and restores state), then `docs/MANUAL_TESTS.md`.

## Voice
| | | |
|---|---|---|
| Hallucination filter, wake word, VAD (adaptive), single mic owner, no self-listening, T3 never voice-approved | ✅ | synthetic audio + fakes |
| Microphone capture, faster-whisper, pyttsx3 | 🟡 | |
| Push-to-talk, barge-in (speaking over it), spoken approval of T2, speaker verification, a trained wake-word model | ❌ | |

## Not implemented (from the original brief)
Web browsing/fetch tool, calendar/email/messaging, plugins/skills, UI-Automation (element-based) control, OCR / screen understanding, clipboard history, file index (search walks folders for up to 8 s), notification triage, briefing/weather/news, smart-home, money-denominated cost tracking (budgets are in tokens because prices change), system tray, auto-start, installer/updater/signing, i18n, Tier-4 actions, a web fetch / weather / news tool (designed, not built: it needs SSRF-safe networking and a tier above T1, since a URL can carry data out), browser-based push-to-talk.

## Deviations from `IGRIS_BUILD_PROMPT.md`
Standard-library server and a vanilla-JS UI (native ES modules, canvas graphics) instead of FastAPI/pydantic/React (no network to install them); Server-Sent Events instead of WebSocket; own trash instead of the Recycle Bin; JSON policy instead of YAML; `set_reminder` is T1 not T2. Reasons in `ARCHITECTURE.md`.

## Known gaps in v3
- The UI was reviewed in headless Chromium only. It has not been seen on your screen, in Edge/WebView2, or at high-DPI Windows scaling.
- Animations are CPU-drawn canvas (no WebGL). They pause when the tab is hidden and honour `prefers-reduced-motion`, but an old laptop may run them below 60 fps.
- Erasing data is not a secure wipe: on SSDs, deleted data may remain until the drive reuses the space.
