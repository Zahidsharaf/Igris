"""Generates docs/PERMISSIONS.md from the real tool registry so the documentation cannot drift from the code.
Usage: python scripts/gen_docs.py          (write)      python scripts/gen_docs.py --check   (fail if out of date)"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from igris.config import PolicyConfig  # noqa: E402
from igris.tools.specs import TOOLS  # noqa: E402

TIERS = {
    0: ("T0 - Read-only", "Runs immediately."),
    1: ("T1 - Reversible tweaks", "Runs immediately, rate-limited."),
    2: ("T2 - Recoverable changes", "Asks for approval; may be remembered for a short time (not in a tainted turn)."),
    3: ("T3 - Destructive or external effect", "Always asks, every time, and only a click in the app can approve it (never voice)."),
}


def render() -> str:
    d = PolicyConfig()
    out = ["# Permissions and tools", "",
           "_Generated from `src/igris/tools/specs.py` by `scripts/gen_docs.py`. Do not edit by hand._", "",
           "## How a request becomes an action", "",
           "validate arguments -> policy decision -> (approval) -> executor re-checks -> run -> read back -> audit -> report", "",
           "After a turn has read content from outside (a file, the clipboard, the process list, script output), "
           "every later action in that turn is escalated one tier. T3 becomes T4, which is refused outright.", ""]
    for t, (title, note) in TIERS.items():
        rows = [s for s in TOOLS.values() if s.tier == t]
        out += [f"## {title}", "", note, "", "| Tool | What it does | Notes |", "|---|---|---|"]
        for s in rows:
            notes = [n for n, c in (("reads outside content (taints the turn)", s.untrusted_output), ("undoable", s.undoable),
                                    ("off unless keyboard/mouse control is enabled", s.needs_injection),
                                    ("runs inside the core, not the executor", s.internal)) if c]
            out.append(f"| `{s.name}` | {s.description} | {'; '.join(notes)} |")
        out.append("")
    out += ["## Defaults", "",
            f"- Allowed folders: {', '.join(f'`{pathlib.Path(f).name}`' for f in d.allowed_folders)} (inside your user folder)",
            f"- Applications: {', '.join(sorted(d.apps))}", f"- Websites by name: {', '.join(sorted(d.sites))}",
            "- Keyboard/mouse control: **off**", f"- Approval window: {d.confirm_ttl} s; remember-for: {d.grant_minutes} min",
            "- Tier-4 actions: **not available**", ""]
    return "\n".join(out)


if __name__ == "__main__":
    target = ROOT / "docs" / "PERMISSIONS.md"
    text = render()
    if "--check" in sys.argv:
        ok = target.exists() and target.read_text(encoding="utf-8") == text
        print("PERMISSIONS.md is up to date" if ok else "PERMISSIONS.md is OUT OF DATE: run python scripts/gen_docs.py")
        sys.exit(0 if ok else 1)
    target.write_text(text, encoding="utf-8")
    print("wrote", target)
