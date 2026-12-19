"""OS abstraction shared by Linux and Windows.

THIS FILE IS THE CONTRACT BETWEEN THE TWO DEVELOPMENT MACHINES.
- linux.py is owned by the Linux machine, windows.py by the Windows machine.
- Changing a signature here needs a PR labelled `contract` that updates
  linux.py, windows.py and fake.py together (see AGENTS.md).

Rules for every implementation:
- Never raise for "expected" failures (app not found, no player running);
  return ActionResult(ok=False, message=...) instead. Raise only for bugs.
- Never block for more than ~2 s; spawn apps detached.
- Destructive actions (trash, shutdown, restart) are only ever called after
  vela.safety has confirmed them. Implementations must NOT ask again.
- `delete` does not exist on purpose: files go to the OS trash / recycle bin.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path


@dataclass(frozen=True)
class ActionResult:
    ok: bool
    message: str = ""
    data: dict = field(default_factory=dict)

    @classmethod
    def success(cls, message: str = "", **data) -> ActionResult:
        return cls(True, message, data)

    @classmethod
    def fail(cls, message: str, **data) -> ActionResult:
        return cls(False, message, data)


class MediaKey(StrEnum):
    PLAY_PAUSE = "play_pause"
    NEXT = "next"
    PREVIOUS = "previous"
    STOP = "stop"


class PowerAction(StrEnum):
    LOCK = "lock"
    SLEEP = "sleep"
    SHUTDOWN = "shutdown"
    RESTART = "restart"
    LOGOUT = "logout"


class Priority(StrEnum):
    """CPU priority for the Vela service process (decision Q6)."""

    BACKGROUND = "background"  # idle: waiting for wake word
    ACTIVE = "active"  # listening/thinking/speaking: ahead of other apps


class Platform(ABC):
    """Everything Vela needs from the operating system."""

    name: str = "base"

    # ---- apps -----------------------------------------------------------
    @abstractmethod
    def open_app(self, app_id: str) -> ActionResult:
        """Launch an app. `app_id` is a canonical id from the alias table
        (e.g. "firefox", "calculator") or an executable/desktop-entry name."""

    @abstractmethod
    def close_app(self, app_id: str) -> ActionResult:
        """Gracefully close all windows of an app (no force-kill)."""

    @abstractmethod
    def list_installed_apps(self) -> dict[str, str]:
        """Map display name -> launch id. Used to build the alias table."""

    # ---- sound & screen -------------------------------------------------
    @abstractmethod
    def get_volume(self) -> int | None:
        """Master output volume 0-100, or None if unknown."""

    @abstractmethod
    def set_volume(self, percent: int) -> ActionResult:
        """Set master output volume, clamped to 0-100."""

    @abstractmethod
    def set_mute(self, muted: bool) -> ActionResult: ...

    @abstractmethod
    def set_brightness(self, percent: int) -> ActionResult:
        """Set built-in display brightness, clamped to 1-100."""

    # ---- media ----------------------------------------------------------
    @abstractmethod
    def media_key(self, key: MediaKey) -> ActionResult: ...

    @abstractmethod
    def pause_media_for_listening(self) -> list[str]:
        """Pause whatever is playing; return opaque handles of the players
        that WERE playing so `resume_media` can resume only those."""

    @abstractmethod
    def resume_media(self, handles: list[str]) -> None: ...

    # ---- files & web ----------------------------------------------------
    @abstractmethod
    def open_path(self, path: Path) -> ActionResult:
        """Open a file or folder with the default app / file manager."""

    @abstractmethod
    def open_url(self, url: str) -> ActionResult: ...

    @abstractmethod
    def move_to_trash(self, path: Path) -> ActionResult:
        """Move to Trash / Recycle Bin. Never permanently delete."""

    @abstractmethod
    def known_folders(self) -> dict[str, Path]:
        """Canonical keys: home, desktop, documents, downloads, music,
        pictures, videos. Must respect localized/redirected folders."""

    # ---- power & session ------------------------------------------------
    @abstractmethod
    def power(self, action: PowerAction) -> ActionResult: ...

    @abstractmethod
    def is_screen_locked(self) -> bool:
        """True while the session is locked. Vela runs no actions then."""

    # ---- process --------------------------------------------------------
    @abstractmethod
    def set_self_priority(self, priority: Priority) -> None:
        """Raise/lower the CPU priority of the current Vela process.
        Must never require admin rights; silently no-op if not allowed."""

    @abstractmethod
    def notify(self, title: str, body: str) -> None:
        """Desktop notification (fallback when the Qt app is closed)."""
