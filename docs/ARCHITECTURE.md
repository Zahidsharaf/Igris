# Architecture

```
 Browser / native window  ──HTTP + SSE (127.0.0.1, bearer token)──►  Core process
                                                                     ├─ Agent (turn pipeline)
   voice (mic ▸ VAD ▸ STT ▸ wake word) ─────────────────────────────►├─ Policy engine · Approval broker
                                                                     ├─ LLM router (Gemini/Anthropic/OpenAI-compat/Ollama)
                                                                     ├─ Memory (AES-GCM) · Reminders · Routines · Audit (HMAC chain)
                                                                     └─ Executor client
                                                                          │  JSON over an HMAC-authenticated pipe/socket
                                                                          ▼
                                                              Executor process (the only code that touches the OS)
                                                              re-validates schema + guards, runs on ONE worker thread
```

## One request, step by step

1. The text arrives (UI or voice). The **intent router** tries to match it deterministically; if it does, no model is involved.
2. Otherwise the **LLM router** sends the conversation, the visible tool schemas and a delimited memory block to the first working provider (falling back on credit/auth/rate/network errors; a circuit breaker skips failing providers). Secrets and ID/card numbers are redacted first.
3. The model answers with **native tool calls**. Arguments are validated strictly (unknown fields rejected). One repair attempt on malformed calls, then a visible error.
4. The **policy engine** decides allow / confirm / deny. Order: tool disabled -> keyboard/mouse switch -> panic -> per-argument guards (paths, URLs, apps, processes) -> rate limits -> failure loops -> tier mapping. Configuration can only make a tool *stricter*.
5. **Confirm** creates an approval card in the UI. Only an authenticated UI request can approve a T3 action. Policy is re-evaluated after approval (panic may have been pressed while waiting).
6. The **executor** re-validates everything with the same guard code, runs the tool on its single worker thread with a timeout, **reads the state back**, and returns `verified` / `unverified` / `failed` plus an undo token.
7. The result is audited, tainting the turn if it carried outside content, and reported **by code**. The model's closing comment is shown separately as "not verified".

## Decisions and trade-offs

| Decision | Why | Cost |
|---|---|---|
| Standard library HTTP server + SSE, vanilla JS UI | The build environment had no network; everything shipped had to be runnable and tested. No supply chain beyond `psutil` and `cryptography`. | Not FastAPI/React as the original brief suggested. SSE is one-way (commands use POST). The server is simple, not high-performance (fine for one user). |
| Executor as a separate process over an authenticated pipe | A bug or compromise in the core/model path cannot skip the guards; the executor re-checks everything. | Not an OS sandbox: it runs as the same user and nothing stops it using the network (see threat model). |
| One executor worker thread | Windows COM (volume, brightness) needs per-thread initialisation; one automated action at a time is also safer. | A hung tool is abandoned and replaced; its side effects are then unknown (reported as such). |
| Own trash folder instead of the Recycle Bin | Deterministic, testable, restorable with exact-path checks. | Files appear in Igris' data folder, not the Recycle Bin; there is no automatic purge. |
| JSON policy file, tiers fixed in code | Config cannot weaken a tool; easy to review. | Less flexible than a rules language. |
| STT-based wake word ("arise" at the start of an utterance) | No wake-word model to train. | Every utterance is transcribed locally; false accepts are possible; T2+ actions still require a click. |
| No Tier-4 | Payments, credentials, elevation were never needed. | Not available. |
| Memory retrieval in RAM after decryption | A plaintext search index on disk would defeat encryption. | Fine for hundreds of facts, not for thousands. |

## The interface (v3)

Native ES modules served from a fixed in-memory table (no build step, no CDN, `script-src 'self'`, no inline script or style; dynamic styling uses CSSOM only).

| Module | Role |
|---|---|
| `core.js` | shared state, `api()` client, DOM helpers (`h`, `svgEl`; never `innerHTML`) |
| `fx.js` | ONE `requestAnimationFrame` driver for every loop (paused when the tab is hidden), theme-aware palette, count-up numbers, button ripples, ambient background |
| `orb.js` | canvas plasma orb; colour, speed and rings follow the state (idle, thinking, acting, awaiting approval, listening, error, panic, offline) |
| `charts.js` | monotone-curve scrolling line chart with hover tooltips; animated arc gauge |
| `palette.js`, `icons.js`, `toast.js` | command palette, inline SVG icon set, toasts |
| `views_chat.js` ... `views_misc.js` | one object per page; `mount()` returns its own cleanup, which is how loops are stopped on navigation |
| `app.js` | session handshake, shell, event stream, theme, shortcuts |

Design rules: every colour comes from CSS variables (canvases read them, so the light theme needs no extra code); chat messages are appended incrementally so existing ones never flicker; a tested invariant says only the background and the header orb animate once you leave a heavy page.

**Session handshake.** `igris run` prints `http://127.0.0.1:PORT/#code=...`. The page POSTs the code to `/api/session`, receives the session token, stores it in `sessionStorage` and scrubs the address bar. A code is single use and expires (60 s for the automatic browser launch, 15 min for the printed one); guessing counts toward the same lockout as bad tokens.
