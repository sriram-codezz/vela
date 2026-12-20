"""In-memory timer manager with deterministic clock and callback injection.

Never sleeps or spawns threads by default: callers advance time (or the voice
loop ticks) and invoke `poll()` to fire due timers.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from vela.platform.base import ActionResult

_WORD_NUMBERS: dict[str, int] = {
    # English
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "ninety": 90,
    # Tanglish
    "oru": 1,
    "onnu": 1,
    "rendu": 2,
    "moonu": 3,
    "naalu": 4,
    "nalu": 4,
    "anju": 5,
    "ainthu": 5,
    "aaru": 6,
    "aru": 6,
    "ezhu": 7,
    "elu": 7,
    "ettu": 8,
    "onbadhu": 9,
    "pathu": 10,
    "paththu": 10,
    "padhinanju": 15,
    "irupathu": 20,
    "irubathu": 20,
    "muppathu": 30,
    "naappathu": 40,
    "aimbathu": 50,
    # Tamil script
    "ஒரு": 1,
    "ஒன்று": 1,
    "ரெண்டு": 2,
    "இரண்டு": 2,
    "மூன்று": 3,
    "மூணு": 3,
    "நான்கு": 4,
    "நாலு": 4,
    "ஐந்து": 5,
    "அஞ்சு": 5,
    "ஆறு": 6,
    "ஏழு": 7,
    "எட்டு": 8,
    "ஒன்பது": 9,
    "பத்து": 10,
    "பதினைந்து": 15,
    "இருபது": 20,
    "முப்பது": 30,
}

_UNIT_SECONDS: dict[str, int] = {
    # Seconds
    "s": 1,
    "sec": 1,
    "secs": 1,
    "second": 1,
    "seconds": 1,
    "nodi": 1,
    "நொடி": 1,
    "நொடிகள்": 1,
    "வினாடி": 1,
    "வினாடிகள்": 1,
    # Minutes
    "m": 60,
    "min": 60,
    "mins": 60,
    "minute": 60,
    "minutes": 60,
    "nimisham": 60,
    "nimidam": 60,
    "நிமிஷம்": 60,
    "நிமிடம்": 60,
    "நிமிடங்கள்": 60,
    # Hours
    "h": 3600,
    "hr": 3600,
    "hrs": 3600,
    "hour": 3600,
    "hours": 3600,
    "mani": 3600,
    "மணி": 3600,
}

_HALF_HOUR_RE = re.compile(r"\b(?:half\s+an?\s+hour|arai\s+mani)\b|அரை\s+மணி", re.IGNORECASE)
_NUM_UNIT_TOKEN_RE = re.compile(r"[a-zA-Z0-9]+|[\u0b80-\u0bff]+")


def _parse_number_tokens(tokens: list[str]) -> float | None:
    """Parse 1 or 2 preceding number tokens (e.g. '10', 'ten', 'twenty five')."""
    if not tokens:
        return None
    last = tokens[-1].casefold()
    if last.isdigit():
        return float(int(last))
    if last in _WORD_NUMBERS:
        val = _WORD_NUMBERS[last]
        if len(tokens) >= 2:
            prev = tokens[-2].casefold()
            if prev in _WORD_NUMBERS and _WORD_NUMBERS[prev] in (20, 30, 40, 50) and 1 <= val <= 9:
                return float(_WORD_NUMBERS[prev] + val)
        return float(val)
    return None


def parse_duration_seconds(text: str) -> float | None:
    """Extract a duration in seconds from English, Tanglish, or Tamil text."""
    if not text.strip():
        return None

    total = 0.0
    matched = False

    remaining = text
    if _HALF_HOUR_RE.search(remaining):
        total += 1800.0
        matched = True
        remaining = _HALF_HOUR_RE.sub(" ", remaining)

    # Also split compact forms like "10m", "30s", "2hr".
    expanded = re.sub(
        r"(\d+)\s*(hrs?|hours?|mins?|minutes?|secs?|seconds?|h|m|s)\b",
        r"\1 \2",
        remaining,
    )
    tokens = _NUM_UNIT_TOKEN_RE.findall(expanded)

    i = 0
    while i < len(tokens):
        unit_key = tokens[i].casefold()
        if unit_key in _UNIT_SECONDS:
            # Look back 1-2 tokens for the number.
            prev_tokens = tokens[max(0, i - 2) : i]
            qty = _parse_number_tokens(prev_tokens)
            if qty is not None and qty > 0:
                total += qty * _UNIT_SECONDS[unit_key]
                matched = True
        i += 1

    return total if matched and total > 0 else None


def format_duration(seconds: float) -> str:
    """Format a duration in seconds as clear English speech."""
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)

    parts: list[str] = []
    if hours:
        parts.append(f"{hours} {'hour' if hours == 1 else 'hours'}")
    if minutes:
        parts.append(f"{minutes} {'minute' if minutes == 1 else 'minutes'}")
    if secs or not parts:
        parts.append(f"{secs} {'second' if secs == 1 else 'seconds'}")

    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return f"{parts[0]}, {parts[1]}, and {parts[2]}"


@dataclass
class TimerEntry:
    """A single in-memory timer."""

    timer_id: int
    label: str
    duration_s: float
    started_at: float
    ends_at: float
    cancelled: bool = False
    fired: bool = False

    def remaining_s(self, now: float) -> float:
        if self.cancelled or self.fired:
            return 0.0
        return max(0.0, self.ends_at - now)


class TimerManager:
    """In-memory timer manager with injectable clock and expiry callback."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        on_fire: Callable[[TimerEntry], None] | None = None,
    ) -> None:
        self._clock = clock
        self._on_fire = on_fire
        self._timers: list[TimerEntry] = []
        self._next_id = 1

    def active_timers(self) -> list[TimerEntry]:
        return [t for t in self._timers if not t.cancelled and not t.fired]

    def set_timer(self, duration_s: float, *, label: str = "") -> ActionResult:
        if duration_s <= 0:
            return ActionResult.fail("Timer duration must be greater than zero.")

        now = self._clock()
        formatted = format_duration(duration_s)
        entry = TimerEntry(
            timer_id=self._next_id,
            label=label.strip() or f"{formatted} timer",
            duration_s=float(duration_s),
            started_at=now,
            ends_at=now + float(duration_s),
        )
        self._next_id += 1
        self._timers.append(entry)
        return ActionResult.success(
            f"Timer set for {formatted}.",
            timer_id=entry.timer_id,
            duration_s=entry.duration_s,
            ends_at=entry.ends_at,
        )

    def cancel_timer(self, *, label: str | None = None, cancel_all: bool = False) -> ActionResult:
        active = self.active_timers()
        if not active:
            return ActionResult.fail("There are no active timers to cancel.")

        if cancel_all:
            for entry in active:
                entry.cancelled = True
            count = len(active)
            word = "timer" if count == 1 else "timers"
            return ActionResult.success(f"Cancelled {count} {word}.", cancelled=count)

        if label:
            needle = label.strip().casefold()
            for entry in reversed(active):
                if needle in entry.label.casefold():
                    entry.cancelled = True
                    return ActionResult.success(
                        f"Cancelled {entry.label}.", timer_id=entry.timer_id
                    )
            return ActionResult.fail(f"I couldn't find an active timer matching {label}.")

        latest = active[-1]
        latest.cancelled = True
        return ActionResult.success(f"Cancelled {latest.label}.", timer_id=latest.timer_id)

    def status(self) -> ActionResult:
        active = self.active_timers()
        if not active:
            return ActionResult.success("You have no active timers.", active=0)
        now = self._clock()
        if len(active) == 1:
            rem = format_duration(active[0].remaining_s(now))
            return ActionResult.success(f"{rem} left on your timer.", active=1)
        summaries = [f"{format_duration(t.remaining_s(now))}" for t in active]
        return ActionResult.success(
            f"You have {len(active)} active timers: {', '.join(summaries)} remaining.",
            active=len(active),
        )

    def poll(self) -> list[TimerEntry]:
        """Fire all active timers whose `ends_at <= clock()`. Returns newly fired entries."""
        now = self._clock()
        fired_now: list[TimerEntry] = []
        for entry in self._timers:
            if not entry.cancelled and not entry.fired and now >= entry.ends_at:
                entry.fired = True
                fired_now.append(entry)
                if self._on_fire is not None:
                    self._on_fire(entry)
        return fired_now
