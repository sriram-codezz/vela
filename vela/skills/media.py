"""Media playback controls skill.

Calls ONLY `Platform.media_key()`.
"""

from __future__ import annotations

from vela.platform.base import ActionResult, MediaKey, Platform

_DEFAULT_REPLIES: dict[MediaKey, str] = {
    MediaKey.PLAY_PAUSE: "Toggled playback.",
    MediaKey.NEXT: "Skipping to the next track.",
    MediaKey.PREVIOUS: "Going to the previous track.",
    MediaKey.STOP: "Stopped playback.",
}


def _send_key(platform: Platform, key: MediaKey, reply: str | None = None) -> ActionResult:
    res = platform.media_key(key)
    if res.ok and not res.message:
        return ActionResult.success(reply or _DEFAULT_REPLIES[key], **res.data)
    return res


def play_pause(platform: Platform) -> ActionResult:
    return _send_key(platform, MediaKey.PLAY_PAUSE)


def next_track(platform: Platform) -> ActionResult:
    return _send_key(platform, MediaKey.NEXT)


def previous_track(platform: Platform) -> ActionResult:
    return _send_key(platform, MediaKey.PREVIOUS)


def stop_media(platform: Platform) -> ActionResult:
    return _send_key(platform, MediaKey.STOP)
