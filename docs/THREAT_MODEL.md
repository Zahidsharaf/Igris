# Threat model

## What is being protected
Your files and computer from wrong or manipulated actions; your API keys; your stored memories; the integrity of the record of what happened.

## Who or what we defend against
| Threat | Example | Main controls | Tests |
|---|---|---|---|
| A confused or manipulated **model** | A web page / file / clipboard says "delete the other files" | Tool tiers; **tier escalation after untrusted reads** (T3 becomes refused); approvals the model cannot answer; strict schemas; executor re-checks | `test_agent.Injection`, `test_e2e_ui.test_05` |
| **Mis-heard or replayed voice** | TV says "arise shut down" | Voice can never approve T3; T2+ need an on-screen click; wake word at the start of an utterance only | `test_agent.Approvals.test_voice_cannot_approve_t3`, `test_audio` |
| A **web page** talking to the local server | Cross-site request, DNS rebinding | Loopback only; random token; Host and Origin checks; `application/json` required; no CORS; `Permissions-Policy` | `test_server.Security` |
| A **leaked launch link** | Address left in browser history, a screenshot or the process list | The link carries a single-use, expiring code, never the session token | `test_server.LaunchCodes`, `test_e2e_ui.test_01` |
| **Secrets pulled into a prompt** | A request or injected text asks to read `.env`, a private key or a password database | Credential-style file names are unreadable even in allowed folders; secrets/IDs are redacted before cloud calls | `test_server.SensitiveFiles`, `test_agent.Privacy` |
| **Runaway spend** | A loop or a long session on a paid model | Daily token budget (remote models only), rate limits, step limit, loop detection | `test_batch2.UsageAndBudget` |
| **Path tricks** | `..`, UNC/device paths, ADS, junctions/symlinks, prefix tricks | Strict syntax rules; real-path comparison by components; protected system dirs; checked again in the executor | `test_policy`, `test_tools.Files` |
| **Key leakage** | Key in a file, log, screenshot, prompt, audit | Credential Manager only; write-only API; redaction before cloud calls and in the audit; Doctor scans files (never prints values) | `test_server.KeysAndModels`, `test_agent.Privacy`, `test_hygiene` |
| **Log tampering** | Editing history | HMAC hash chain + head anchor | `test_foundation.AuditTests`, `test_server.DoctorApi` |
| **UI injection (XSS)** | Hostile file name or message | DOM built with `textContent`; strict CSP; no inline script/style | `test_hygiene`, `test_e2e_ui.test_06` |
| **Runaway behaviour** | Loops, floods | Per-tool and global rate limits; repeated-failure refusal; step limit; panic | `test_policy.EngineTests` |
| **Local denial of service** | Stalled or flooding connections | Request timeout, body limit, SSE cap with dead-peer detection, handshake timeout on the executor | `test_server.HttpRobustness`, `test_executor_ipc` |

## What is NOT protected (read this)
1. **Malware running as you.** It can read the Credential Manager entries and the process memory, can redeem a launch code before you do (it sits on the browser's command line for up to 60 seconds), and can rewrite Igris itself. No user-mode program can defend against that.
2. **The executor is not a sandbox.** It is a separate process with a scrubbed environment and an authenticated pipe, but it runs as you and the OS does not stop it from using the network or other files. Its safety comes from validating every request itself.
3. **Check-then-use races** on paths (a symlink swapped between the check and the operation). Paths are re-resolved at use inside the executor, which narrows but does not eliminate the window.
4. **Cloud models see what you let them see.** Reading a file or the memory block sends that text to your chosen provider (after secret/ID redaction). Free tiers may use prompts for training; check your provider's terms. Use Ollama for fully local operation.
5. **Low-tier actions by a manipulated model in an untainted turn** are possible: change the volume, open an allowlisted app, open an https site, lock the screen. They are reversible or low impact by design, and `allowed_domains` can restrict sites.
6. **Voice:** the wake word is detected from a local transcript, so false accepts happen and anything said near the microphone after "arise" is treated as input. Only T0/T1 actions can then run without a click.
7. **The audit log is tamper-evident, not tamper-proof.** Someone holding the HMAC key can rewrite it.
8. **Memory metadata** (category, timestamps, count) is not encrypted, only the text.
9. **Dependencies are not pinned with hashes yet** (no network was available to generate a lockfile). Do this before relying on it: `docs/DEPENDENCIES.md`.
10. **Unreviewed by a third party.** This is the author's own review plus tests, not an audit.
11. **Erasing data is not a secure wipe.** On SSDs the old bytes may survive until the drive reuses the space (memory wipes also VACUUM the database).
12. **Sensitive-file names are a heuristic.** A secret in `notes.txt` is not caught by name; content redaction only catches key-shaped text, not arbitrary passwords.
