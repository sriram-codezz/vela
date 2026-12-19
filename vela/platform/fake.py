"""In-memory Platform for tests: records calls, touches nothing real."""

from __future__ import annotations

from pathlib import Path

from .base import ActionResult, MediaKey, Platform, PowerAction, Priority


class FakePlatform(Platform):
    name = "fake"

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.volume = 50
        self.muted = False
        self.locked = False
        self.playing: list[str] = ["spotify"]
        self.open_apps: set[str] = set()

    def _log(self, name: str, *args) -> None:
        self.calls.append((name, args))

    def open_app(self, app_id: str) -> ActionResult:
        self._log("open_app", app_id)
        self.open_apps.add(app_id)
        return ActionResult.success(f"Opening {app_id}")

    def close_app(self, app_id: str) -> ActionResult:
        self._log("close_app", app_id)
        if app_id not in self.open_apps:
            return ActionResult.fail(f"{app_id} isn't open")
        self.open_apps.discard(app_id)
        return ActionResult.success(f"Closing {app_id}")

    def list_installed_apps(self) -> dict[str, str]:
        return {"Firefox": "firefox", "Calculator": "calculator", "Google Chrome": "chrome"}

    def get_volume(self) -> int | None:
        return self.volume

    def set_volume(self, percent: int) -> ActionResult:
        self._log("set_volume", percent)
        self.volume = max(0, min(100, percent))
        return ActionResult.success(f"Volume {self.volume} percent")

    def set_mute(self, muted: bool) -> ActionResult:
        self._log("set_mute", muted)
        self.muted = muted
        return ActionResult.success("Muted" if muted else "Unmuted")

    def set_brightness(self, percent: int) -> ActionResult:
        self._log("set_brightness", percent)
        return ActionResult.success(f"Brightness {percent} percent")

    def media_key(self, key: MediaKey) -> ActionResult:
        self._log("media_key", key)
        return ActionResult.success("")

    def pause_media_for_listening(self) -> list[str]:
        self._log("pause_media_for_listening")
        paused, self.playing = self.playing, []
        return paused

    def resume_media(self, handles: list[str]) -> None:
        self._log("resume_media", tuple(handles))
        self.playing = list(handles)

    def open_path(self, path: Path) -> ActionResult:
        self._log("open_path", path)
        return ActionResult.success(f"Opening {Path(path).name}")

    def open_url(self, url: str) -> ActionResult:
        self._log("open_url", url)
        return ActionResult.success("Opening in your browser")

    def move_to_trash(self, path: Path) -> ActionResult:
        self._log("move_to_trash", path)
        return ActionResult.success(f"Moved {Path(path).name} to Trash")

    def known_folders(self) -> dict[str, Path]:
        home = Path("/home/test")
        return {"home": home, "downloads": home / "Downloads", "documents": home / "Documents"}

    def power(self, action: PowerAction) -> ActionResult:
        self._log("power", action)
        return ActionResult.success(action.value)

    def is_screen_locked(self) -> bool:
        return self.locked

    def set_self_priority(self, priority: Priority) -> None:
        self._log("set_self_priority", priority)

    def notify(self, title: str, body: str) -> None:
        self._log("notify", title, body)
