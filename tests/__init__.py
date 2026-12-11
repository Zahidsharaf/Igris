"""Test package setup."""
import os
import pathlib
import sys
import tempfile

# run straight from a checkout: no install and no PYTHONPATH needed
_here = pathlib.Path(__file__).resolve().parent
for _p in (_here.parent / "src", _here):               # src for `igris`, tests/ for the shared `harness` module
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

if os.name == "nt":
    # Igris (correctly) treats everything under %USERPROFILE%\AppData as protected, and the default temp folder
    # lives there, so test sandboxes must be created somewhere else on Windows.
    _base = os.environ.get("IGRIS_TEST_TMP") or r"C:\igris-test-tmp"
    try:
        os.makedirs(_base, exist_ok=True)
        tempfile.tempdir = _base
    except OSError:
        pass
