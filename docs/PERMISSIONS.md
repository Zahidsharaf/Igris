# Permissions and tools

_Generated from `src/igris/tools/specs.py` by `scripts/gen_docs.py`. Do not edit by hand._

## How a request becomes an action

validate arguments -> policy decision -> (approval) -> executor re-checks -> run -> read back -> audit -> report

After a turn has read content from outside (a file, the clipboard, the process list, script output), every later action in that turn is escalated one tier. T3 becomes T4, which is refused outright.

## T0 - Read-only

Runs immediately.

| Tool | What it does | Notes |
|---|---|---|
| `get_time` | Current local date and time. | runs inside the core, not the executor |
| `system_stats` | CPU, memory, disk, battery and uptime. |  |
| `network_speed` | Measure current network download/upload speed over a few seconds. |  |
| `list_processes` | Top running processes. | reads outside content (taints the turn) |
| `search_files` | Find files by name inside the allowed folders. | reads outside content (taints the turn) |
| `list_folder` | List the entries of an allowed folder. | reads outside content (taints the turn) |
| `read_file` | Read a text file from an allowed folder. | reads outside content (taints the turn) |
| `recall` | Search the user's stored memory. | runs inside the core, not the executor |
| `list_reminders` | List pending reminders. | runs inside the core, not the executor |

## T1 - Reversible tweaks

Runs immediately, rate-limited.

| Tool | What it does | Notes |
|---|---|---|
| `set_volume` | Set the master volume (0-100). | undoable |
| `adjust_volume` | Raise or lower the volume by a delta (-50..50). | undoable |
| `set_mute` | Mute or unmute the speakers. | undoable |
| `set_brightness` | Set screen brightness (0-100). | undoable |
| `open_app` | Open an allowlisted application by its name. |  |
| `open_site` | Open an allowlisted website by name (e.g. youtube). |  |
| `open_url` | Open an https:// address in the default browser. |  |
| `open_folder` | Open an allowed folder in Explorer. |  |
| `media_control` | Media key: play/pause, next, previous, stop. |  |
| `lock_screen` | Lock the workstation. |  |
| `cancel_shutdown` | Cancel a pending shutdown or restart. |  |
| `set_reminder` | Set a reminder that fires after N minutes. | undoable; runs inside the core, not the executor |
| `cancel_reminder` | Cancel a reminder by id. | runs inside the core, not the executor |

## T2 - Recoverable changes

Asks for approval; may be remembered for a short time (not in a tainted turn).

| Tool | What it does | Notes |
|---|---|---|
| `clipboard_get` | Read the clipboard text (it may hold passwords, so this asks first). | reads outside content (taints the turn) |
| `create_folder` | Create a folder inside an allowed folder. | undoable |
| `create_file` | Create a new text file (never overwrites). | undoable |
| `move_path` | Move a file or folder inside the allowed folders. | undoable |
| `rename_path` | Rename a file or folder (same location). | undoable |
| `polite_close_app` | Ask an allowlisted application to close (it may prompt to save). |  |
| `set_clipboard` | Replace the clipboard text. | undoable |
| `take_screenshot` | Save a screenshot into the Pictures/Igris folder. | undoable |
| `sleep_pc` | Put the computer to sleep. |  |
| `remember` | Store a fact the USER explicitly asked to remember. | undoable; runs inside the core, not the executor |

## T3 - Destructive or external effect

Always asks, every time, and only a click in the app can approve it (never voice).

| Tool | What it does | Notes |
|---|---|---|
| `delete_path` | Move a file or folder to the Igris trash (restorable). | undoable |
| `shutdown` | Shut the computer down after a countdown. | undoable |
| `restart` | Restart the computer after a countdown. | undoable |
| `kill_process` | Force-terminate a running process by name. |  |
| `run_script` | Run an allowlisted Python script. | reads outside content (taints the turn) |
| `forget` | Permanently delete stored memories matching a query. | runs inside the core, not the executor |
| `empty_trash` | Permanently delete everything in the Igris trash. |  |
| `type_text` | Type text into the focused window (keyboard control). | off unless keyboard/mouse control is enabled |
| `press_keys` | Press a key combination (keyboard control). | off unless keyboard/mouse control is enabled |
| `click` | Click at screen coordinates (mouse control). | off unless keyboard/mouse control is enabled |

## Defaults

- Allowed folders: `Documents`, `Downloads`, `Desktop`, `Pictures`, `Videos`, `Music` (inside your user folder)
- Applications: calculator, chrome, discord, edge, excel, explorer, firefox, notepad, powerpoint, spotify, steam, task manager, terminal, vlc, vs code, vscode, whatsapp, word
- Websites by name: claude, github, google, tradingview, wikipedia, youtube
- Keyboard/mouse control: **off**
- Approval window: 120 s; remember-for: 30 min
- Tier-4 actions: **not available**
