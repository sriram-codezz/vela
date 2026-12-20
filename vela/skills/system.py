"""System controls skill: volume, brightness, and power actions.

Calls ONLY `Platform` methods (`get_volume`, `set_volume`, `set_mute`,
`set_brightness`, `power`). Power risk policy:
- `PowerAction.LOCK` -> SAFE
- `PowerAction.SLEEP`, `LOGOUT`, `SHUTDOWN`, `RESTART` -> RISKY
"""

from __future__ import annotations

from dataclasses import dataclass

from vela.platform.base import ActionResult, Platform, PowerAction
from vela.safety import RiskLevel

DEFAULT_VOLUME_STEP = 10
DEFAULT_BRIGHTNESS_STEP = 15

POWER_RISK: dict[PowerAction, RiskLevel] = {
    PowerAction.LOCK: RiskLevel.SAFE,
    PowerAction.SLEEP: RiskLevel.RISKY,
    PowerAction.LOGOUT: RiskLevel.RISKY,
    PowerAction.SHUTDOWN: RiskLevel.RISKY,
    PowerAction.RESTART: RiskLevel.RISKY,
}

POWER_DESCRIPTIONS: dict[PowerAction, str] = {
    PowerAction.LOCK: "lock the screen",
    PowerAction.SLEEP: "put the computer to sleep",
    PowerAction.LOGOUT: "log out of your session",
    PowerAction.SHUTDOWN: "shut down the computer",
    PowerAction.RESTART: "restart the computer",
}

POWER_REPLIES: dict[PowerAction, str] = {
    PowerAction.LOCK: "Locking the screen.",
    PowerAction.SLEEP: "Putting the computer to sleep.",
    PowerAction.LOGOUT: "Logging out.",
    PowerAction.SHUTDOWN: "Shutting down.",
    PowerAction.RESTART: "Restarting.",
}


@dataclass
class SystemState:
    """Tracks estimated brightness across relative up/down commands."""

    brightness: int = 50


def power_risk(action: PowerAction) -> RiskLevel:
    return POWER_RISK[action]


def volume_up(platform: Platform, step: int = DEFAULT_VOLUME_STEP) -> ActionResult:
    current = platform.get_volume()
    base = 50 if current is None else current
    target = max(0, min(100, base + abs(int(step))))
    return platform.set_volume(target)


def volume_down(platform: Platform, step: int = DEFAULT_VOLUME_STEP) -> ActionResult:
    current = platform.get_volume()
    base = 50 if current is None else current
    target = max(0, min(100, base - abs(int(step))))
    return platform.set_volume(target)


def set_volume(platform: Platform, percent: int) -> ActionResult:
    clamped = max(0, min(100, int(percent)))
    return platform.set_volume(clamped)


def mute(platform: Platform) -> ActionResult:
    return platform.set_mute(True)


def unmute(platform: Platform) -> ActionResult:
    return platform.set_mute(False)


def set_brightness(
    platform: Platform,
    percent: int,
    *,
    state: SystemState | None = None,
) -> ActionResult:
    clamped = max(1, min(100, int(percent)))
    res = platform.set_brightness(clamped)
    if res.ok and state is not None:
        state.brightness = clamped
    return res


def brightness_up(
    platform: Platform,
    step: int = DEFAULT_BRIGHTNESS_STEP,
    *,
    state: SystemState | None = None,
) -> ActionResult:
    base = state.brightness if state is not None else 50
    target = max(1, min(100, base + abs(int(step))))
    return set_brightness(platform, target, state=state)


def brightness_down(
    platform: Platform,
    step: int = DEFAULT_BRIGHTNESS_STEP,
    *,
    state: SystemState | None = None,
) -> ActionResult:
    base = state.brightness if state is not None else 50
    target = max(1, min(100, base - abs(int(step))))
    return set_brightness(platform, target, state=state)


def power_action(platform: Platform, action: PowerAction) -> ActionResult:
    res = platform.power(action)
    if res.ok:
        return ActionResult.success(POWER_REPLIES[action], **res.data)
    return res
