"""Fails if the project tree contains junk such as literal brace-expansion folders."""
import pathlib, sys
root = pathlib.Path(__file__).resolve().parent.parent
bad = [str(p.relative_to(root)) for p in root.rglob("*") if any(c in p.name for c in "{}")]
if bad:
    print("Junk paths found:", *bad, sep="\n  ")
    sys.exit(1)
print("scaffold OK")
