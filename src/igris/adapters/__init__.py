import os

from .base import Adapter


def get_adapter(name: str | None = None) -> Adapter:
    name = name or ("windows" if os.name == "nt" else "dev")
    if name == "windows":
        from .windows import WindowsAdapter
        return WindowsAdapter()
    if name == "fake":
        from .fake import FakeAdapter
        return FakeAdapter()
    from .dev import DevAdapter
    return DevAdapter()
