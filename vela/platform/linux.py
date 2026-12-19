"""Linux implementation (X11 first; Wayland best effort).

Owned by the Linux development machine. Uses only standard desktop tools:
wpctl/pactl, playerctl, wmctrl, xdg-open, gio, loginctl, gdbus, notify-send.
Every external call goes through `self._run` so tests can inject a fake.
"""

from __future__ import annotations

import configparser
import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from .base import ActionResult, MediaKey, Platform, PowerAction, Priority

Runner = Callable[[Sequence[str], float], subprocess.CompletedProcess | None]

_SERVICE_UNIT = "vela.service"
_CPU_WEIGHT = {Priority.BACKGROUND: 20, Priority.ACTIVE: 1000}  # default app weight is 100

_XDG_DIRS = {
    "desktop": "DESKTOP",
    "documents": "DOCUMENTS",
    "downloads": "DOWNLOAD",
    "music": "MUSIC",
    "pictures": "PICTURES",
    "videos": "VIDEOS",
}


def _default_runner(args: Sequence[str], timeout: float) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            list(args), capture_output=True, text=True, timeout=timeout, check=False
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


def _default_spawner(args: Sequence[str]) -> bool:
    try:
        subprocess.Popen(
            list(args),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except (FileNotFoundError, PermissionError):
        return False


def _ok(cp: subprocess.CompletedProcess | None) -> bool:
    return cp is not None and cp.returncode == 0


class LinuxPlatform(Platform):
    name = "linux"

    def __init__(
        self,
        runner: Runner = _default_runner,
        spawner: Callable[[Sequence[str]], bool] = _default_spawner,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self._run = runner
        self._spawn = spawner
        self._which = which

    # ---- apps -----------------------------------------------------------
    def open_app(self, app_id: str) -> ActionResult:
        desktop_id = app_id.removesuffix(".desktop")
        if self._which("gtk-launch") and _ok(self._run(["gtk-launch", desktop_id], 3)):
            return ActionResult.success(f"Opening {app_id}")
        if self._which(app_id) and self._spawn([app_id]):
            return ActionResult.success(f"Opening {app_id}")
        return ActionResult.fail(f"I couldn't find an app called {app_id}")

    def close_app(self, app_id: str) -> ActionResult:
        cp = self._run(["wmctrl", "-l", "-x"], 2)
        if not _ok(cp):
            return ActionResult.fail("Window control isn't available on this desktop")
        needle = app_id.lower()
        ids = [
            line.split()[0]
            for line in cp.stdout.splitlines()
            if len(line.split()) > 2 and needle in line.split()[2].lower()
        ]
        if not ids:
            return ActionResult.fail(f"{app_id} isn't open")
        for wid in ids:
            self._run(["wmctrl", "-i", "-c", wid], 2)
        return ActionResult.success(f"Closing {app_id}", windows=len(ids))

    def list_installed_apps(self) -> dict[str, str]:
        dirs = [
            Path.home() / ".local/share/applications",
            Path("/usr/local/share/applications"),
            Path("/usr/share/applications"),
            Path("/var/lib/flatpak/exports/share/applications"),
            Path.home() / ".local/share/flatpak/exports/share/applications",
        ]
        apps: dict[str, str] = {}
        for d in dirs:
            if not d.is_dir():
                continue
            for f in sorted(d.glob("*.desktop")):
                parser = configparser.ConfigParser(interpolation=None, strict=False)
                try:
                    parser.read(f, encoding="utf-8")
                    entry = parser["Desktop Entry"]
                except (configparser.Error, KeyError, UnicodeDecodeError):
                    continue
                if entry.get("NoDisplay", "false").lower() == "true":
                    continue
                if entry.get("Type", "Application") != "Application":
                    continue
                name = entry.get("Name")
                if name:
                    apps.setdefault(name, f.stem)
        return apps

    # ---- sound & screen -------------------------------------------------
    def get_volume(self) -> int | None:
        cp = self._run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], 2)
        if _ok(cp):  # "Volume: 0.45" or "Volume: 0.45 [MUTED]"
            try:
                return round(float(cp.stdout.split()[1]) * 100)
            except (IndexError, ValueError):
                return None
        return None

    def set_volume(self, percent: int) -> ActionResult:
        p = max(0, min(100, int(percent)))
        if _ok(self._run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{p / 100:.2f}"], 2)):
            return ActionResult.success(f"Volume {p} percent", volume=p)
        if _ok(self._run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{p}%"], 2)):
            return ActionResult.success(f"Volume {p} percent", volume=p)
        return ActionResult.fail("I couldn't change the volume")

    def set_mute(self, muted: bool) -> ActionResult:
        flag = "1" if muted else "0"
        if _ok(self._run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", flag], 2)) or _ok(
            self._run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", flag], 2)
        ):
            return ActionResult.success("Muted" if muted else "Unmuted")
        return ActionResult.fail("I couldn't change mute")

    def set_brightness(self, percent: int) -> ActionResult:
        # brightnessctl is often missing; logind allows unprivileged changes.
        p = max(1, min(100, int(percent)))
        devices = sorted(Path("/sys/class/backlight").glob("*"))
        if not devices:
            return ActionResult.fail("This screen's brightness can't be controlled")
        dev = devices[0]
        try:
            max_b = int((dev / "max_brightness").read_text().strip())
        except (OSError, ValueError):
            return ActionResult.fail("This screen's brightness can't be controlled")
        value = max(1, round(max_b * p / 100))
        cp = self._run(
            [
                "gdbus", "call", "--system",
                "--dest", "org.freedesktop.login1",
                "--object-path", "/org/freedesktop/login1/session/auto",
                "--method", "org.freedesktop.login1.Session.SetBrightness",
                "backlight", dev.name, str(value),
            ],
            3,
        )  # fmt: skip
        if _ok(cp):
            return ActionResult.success(f"Brightness {p} percent", brightness=p)
        return ActionResult.fail("I couldn't change the brightness")

    # ---- media ----------------------------------------------------------
    _PLAYERCTL = {
        MediaKey.PLAY_PAUSE: "play-pause",
        MediaKey.NEXT: "next",
        MediaKey.PREVIOUS: "previous",
        MediaKey.STOP: "stop",
    }

    def media_key(self, key: MediaKey) -> ActionResult:
        if _ok(self._run(["playerctl", self._PLAYERCTL[key]], 2)):
            return ActionResult.success("")
        return ActionResult.fail("Nothing is playing")

    def pause_media_for_listening(self) -> list[str]:
        cp = self._run(["playerctl", "-l"], 2)
        if not _ok(cp):
            return []
        paused: list[str] = []
        for player in cp.stdout.split():
            status = self._run(["playerctl", "-p", player, "status"], 1)
            if _ok(status) and status.stdout.strip() == "Playing":
                if _ok(self._run(["playerctl", "-p", player, "pause"], 1)):
                    paused.append(player)
        return paused

    def resume_media(self, handles: list[str]) -> None:
        for player in handles:
            self._run(["playerctl", "-p", player, "play"], 1)

    # ---- files & web ----------------------------------------------------
    def open_path(self, path: Path) -> ActionResult:
        if not Path(path).exists():
            return ActionResult.fail(f"{Path(path).name} doesn't exist")
        if self._spawn(["xdg-open", str(path)]):
            return ActionResult.success(f"Opening {Path(path).name}")
        return ActionResult.fail("I couldn't open it")

    def open_url(self, url: str) -> ActionResult:
        if not url.startswith(("http://", "https://")):
            return ActionResult.fail("Only web links can be opened")
        if self._spawn(["xdg-open", url]):
            return ActionResult.success("Opening in your browser")
        return ActionResult.fail("I couldn't open the browser")

    def move_to_trash(self, path: Path) -> ActionResult:
        p = Path(path)
        if not p.exists():
            return ActionResult.fail(f"{p.name} doesn't exist")
        if _ok(self._run(["gio", "trash", str(p)], 5)):
            return ActionResult.success(f"Moved {p.name} to Trash")
        return ActionResult.fail(f"I couldn't move {p.name} to Trash")

    def known_folders(self) -> dict[str, Path]:
        home = Path.home()
        folders = {"home": home}
        for key, xdg in _XDG_DIRS.items():
            cp = self._run(["xdg-user-dir", xdg], 1)
            value = cp.stdout.strip() if _ok(cp) else ""
            folders[key] = Path(value) if value and Path(value) != home else home / key.title()
        return folders

    # ---- power & session ------------------------------------------------
    def power(self, action: PowerAction) -> ActionResult:
        commands: dict[PowerAction, list[list[str]]] = {
            PowerAction.LOCK: [
                ["loginctl", "lock-session"],
                ["cinnamon-screensaver-command", "-l"],
                ["xdg-screensaver", "lock"],
            ],
            PowerAction.SLEEP: [["systemctl", "suspend"]],
            PowerAction.SHUTDOWN: [["systemctl", "poweroff"]],
            PowerAction.RESTART: [["systemctl", "reboot"]],
            PowerAction.LOGOUT: [
                ["cinnamon-session-quit", "--logout", "--no-prompt"],
                ["gnome-session-quit", "--logout", "--no-prompt"],
            ],
        }
        for cmd in commands[action]:
            if _ok(self._run(cmd, 5)):
                return ActionResult.success(action.value)
        return ActionResult.fail(f"I couldn't {action.value}")

    def is_screen_locked(self) -> bool:
        session = os.environ.get("XDG_SESSION_ID")
        if session:
            cp = self._run(["loginctl", "show-session", session, "-p", "LockedHint", "--value"], 1)
            if _ok(cp) and cp.stdout.strip() == "yes":
                return True
        cp = self._run(["cinnamon-screensaver-command", "-q"], 1)
        return _ok(cp) and "is active" in cp.stdout

    # ---- process --------------------------------------------------------
    def set_self_priority(self, priority: Priority) -> None:
        # Unprivileged processes can't lower their nice value, so we change the
        # cgroup CPU weight of our systemd --user unit instead (decision Q6).
        if not os.environ.get("INVOCATION_ID"):
            return  # not running under systemd; nothing safe to do
        weight = _CPU_WEIGHT[priority]
        self._run(
            ["systemctl", "--user", "set-property", "--runtime", _SERVICE_UNIT,
             f"CPUWeight={weight}"],
            2,
        )  # fmt: skip

    def notify(self, title: str, body: str) -> None:
        self._spawn(["notify-send", "--app-name=Vela", title, body])
