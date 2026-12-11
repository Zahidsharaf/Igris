"""Minimal adapter for development on non-Windows systems. Anything not implemented says so honestly."""
from __future__ import annotations

import subprocess
import webbrowser

from .base import Adapter


class DevAdapter(Adapter):
    name = "dev"

    def launch(self, exe):
        subprocess.Popen([exe], shell=False)

    def open_url(self, url):
        return bool(webbrowser.open(url))
