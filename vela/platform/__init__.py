"""Pick the right Platform implementation for the running OS."""

from __future__ import annotations

import sys

from .base import ActionResult, MediaKey, Platform, PowerAction, Priority

__all__ = ["ActionResult", "MediaKey", "Platform", "PowerAction", "Priority", "get_platform"]


def get_platform() -> Platform:
    if sys.platform.startswith("linux"):
        from .linux import LinuxPlatform

        return LinuxPlatform()
    if sys.platform == "win32":
        from .windows import WindowsPlatform

        return WindowsPlatform()
    raise RuntimeError(f"Unsupported platform: {sys.platform}")
