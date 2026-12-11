# Dependencies

Runtime needs only two third-party packages. Everything else is optional and imported lazily, so a missing one disables one feature instead of breaking startup.

| Package | Needed for | Required? | Notes |
|---|---|---|---|
| `psutil` | stats, processes, network counters | yes | widely used, maintained |
| `cryptography` | AES-GCM memory encryption | yes | |
| `keyring` | API keys in Windows Credential Manager | strongly recommended | without it Igris refuses to save keys (unless `--insecure`) |
| `pycaw`, `comtypes` | volume and mute | Windows | version-sensitive; the adapter handles old and new `pycaw` APIs |
| `screen-brightness-control` | brightness | optional | some displays cannot report brightness (reported as `unverified`) |
| `mss` | screenshots | optional | falls back to Pillow if present |
| `pywebview` | native window (`--window`) | optional | otherwise the default browser is used |
| `pyautogui` | keyboard/mouse tools | optional, off by default | |
| `sounddevice`, `numpy`, `faster-whisper`, `pyttsx3` | voice | optional | `faster-whisper` downloads a model on first use (resumable, checksummed by the library) |
| `playwright` | browser tests | dev only | |

**No lockfile is included** because no network was available to resolve and hash one. Before relying on this:
```
python -m pip install pip-tools
pip-compile --generate-hashes -o requirements.lock requirements.txt
python -m pip install --require-hashes -r requirements.lock
pip-audit
```
The lower bounds in `pyproject.toml` are conservative minimums, not tested pins.
