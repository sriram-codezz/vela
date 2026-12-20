"""Safety gate and confirmation state machine for Vela (Phase 3).

Enforces the hard rules from AGENTS.md and docs/PLAN.md:
- No actions while the screen is locked (`platform.is_screen_locked()`).
- Web text can NEVER trigger actions (`from_web=True` is always rejected).
- SAFE actions execute immediately.
- RISKY and SHELL actions require an explicit confirmation turn:
  ONLY an affirmative reply ("yes"/"yeah"/"ok"/"confirm"/"aamam"/"ஆமாம்", etc.)
  AND `is_owner_voice=True` approves execution; silence, unclear speech,
  negatives, or a non-owner voice ALWAYS reject and clear the pending action.
- SHELL actions are disabled by default (`shell_enabled=False`) and owner-only.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from vela.lang import DEFAULT_LANGUAGES, load_aliases
from vela.platform.base import ActionResult, Platform

# Matches ASCII words or Tamil Unicode word sequences (letters + combining marks).
_TAMIL_OR_WORD_RE = re.compile(r"[a-zA-Z0-9']+|[\u0b80-\u0bff]+")

_FALLBACK_YES = frozenset(
    {
        "yes",
        "yeah",
        "yep",
        "yup",
        "ok",
        "okay",
        "confirm",
        "confirmed",
        "aamam",
        "aama",
        "ama",
        "sari",
        "seri",
        "ஆமாம்",
        "ஆமா",
        "ஆம்",
        "சரி",
    }
)
_FALLBACK_NO = frozenset(
    {
        "no",
        "nope",
        "nah",
        "cancel",
        "stop",
        "abort",
        "never",
        "nevermind",
        "dont",
        "don't",
        "not",
        "vendam",
        "venda",
        "venam",
        "illai",
        "illa",
        "niruthu",
        "வேண்டாம்",
        "வேணாம்",
        "இல்லை",
        "இல்ல",
        "நிறுத்து",
        "கேன்சல்",
    }
)


class RiskLevel(StrEnum):
    """Risk classification for every routed action."""

    SAFE = "safe"
    RISKY = "risky"
    SHELL = "shell"


class _Routable(Protocol):
    intent: str
    risk: RiskLevel
    reply_prompt: str
    execute_fn: Callable[[], ActionResult] | None
    description: str


@dataclass(frozen=True)
class PendingAction:
    """A risky or shell action awaiting owner-verified spoken confirmation."""

    intent: str
    description: str
    risk: RiskLevel
    execute_fn: Callable[[], ActionResult]
    prompt: str
    created_at: float
    shell_command: str | None = None


@dataclass(frozen=True)
class SafetyOutcome:
    """Result of submitting an action to the SafetyGate."""

    executed: bool
    needs_confirmation: bool
    blocked: bool
    reply: str
    reason: str
    result: ActionResult | None = None
    pending: PendingAction | None = None


@dataclass(frozen=True)
class ConfirmationOutcome:
    """Result of a spoken confirmation attempt on a pending risky/shell action."""

    approved: bool
    executed: bool
    reply: str
    reason: str
    result: ActionResult | None = None


def _tokenize(text: str) -> list[str]:
    return [tok.casefold() for tok in _TAMIL_OR_WORD_RE.findall(text)]


def is_affirmative(
    transcript_en: str,
    transcript_ta: str = "",
    *,
    yes_words: frozenset[str] | None = None,
    no_words: frozenset[str] | None = None,
) -> bool:
    """Return True ONLY when either transcript expresses a clear affirmative
    and neither transcript contains a negative/cancel word."""
    tokens_en = _tokenize(transcript_en)
    tokens_ta = _tokenize(transcript_ta)
    all_tokens = tokens_en + tokens_ta
    if not all_tokens:
        return False

    yes_set = yes_words if yes_words is not None else _FALLBACK_YES
    no_set = no_words if no_words is not None else _FALLBACK_NO

    if any(tok in no_set for tok in all_tokens):
        return False

    # Require short, clear confirmation (avoid accidental matches buried in long unrelated speech).
    for tokens in (tokens_en, tokens_ta):
        if not tokens or len(tokens) > 5:
            continue
        if any(tok in yes_set for tok in tokens):
            return True
    return False


class SafetyGate:
    """State machine enforcing screen-lock, web-isolation, and owner-voice confirmation."""

    def __init__(
        self,
        platform: Platform,
        *,
        shell_enabled: bool = False,
        confirm_timeout_s: float | None = 30.0,
        languages: tuple[str, ...] = DEFAULT_LANGUAGES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._platform = platform
        self._shell_enabled = shell_enabled
        self._confirm_timeout_s = confirm_timeout_s
        self._clock = clock
        self._pending: PendingAction | None = None

        catalog = load_aliases(languages)
        self._yes_words = _FALLBACK_YES | catalog.confirm_yes
        self._no_words = _FALLBACK_NO | catalog.confirm_no

    @property
    def pending_action(self) -> PendingAction | None:
        return self._pending

    @property
    def has_pending(self) -> bool:
        return self._pending is not None

    def cancel_pending(self) -> bool:
        """Clear any pending action. Returns True if one was waiting."""
        if self._pending is None:
            return False
        self._pending = None
        return True

    def submit(
        self,
        *,
        intent: str,
        risk: RiskLevel,
        description: str,
        execute_fn: Callable[[], ActionResult],
        confirm_prompt: str | None = None,
        from_web: bool = False,
        shell_command: str | None = None,
    ) -> SafetyOutcome:
        """Evaluate an action against all safety rules.

        - `from_web=True` -> always blocked.
        - `platform.is_screen_locked()` -> always blocked.
        - `RiskLevel.SHELL` when `shell_enabled=False` -> blocked.
        - `RiskLevel.SAFE` -> executed immediately.
        - `RiskLevel.RISKY` / `RiskLevel.SHELL` -> stored as pending confirmation.
        """
        if from_web:
            return SafetyOutcome(
                executed=False,
                needs_confirmation=False,
                blocked=True,
                reply="Web content cannot trigger actions.",
                reason="web_source_blocked",
            )

        if self._platform.is_screen_locked():
            return SafetyOutcome(
                executed=False,
                needs_confirmation=False,
                blocked=True,
                reply="The screen is locked. Unlock it first to run commands.",
                reason="screen_locked",
            )

        if risk == RiskLevel.SHELL and not self._shell_enabled:
            return SafetyOutcome(
                executed=False,
                needs_confirmation=False,
                blocked=True,
                reply="Shell commands are disabled.",
                reason="shell_disabled",
            )

        if risk == RiskLevel.SAFE:
            res = execute_fn()
            reply = res.message or description
            return SafetyOutcome(
                executed=True,
                needs_confirmation=False,
                blocked=False,
                reply=reply,
                reason="executed",
                result=res,
            )

        prompt = confirm_prompt or f"Please say yes to confirm: {description}."
        pending = PendingAction(
            intent=intent,
            description=description,
            risk=risk,
            execute_fn=execute_fn,
            prompt=prompt,
            created_at=self._clock(),
            shell_command=shell_command,
        )
        self._pending = pending
        return SafetyOutcome(
            executed=False,
            needs_confirmation=True,
            blocked=False,
            reply=prompt,
            reason="awaiting_confirmation",
            pending=pending,
        )

    def evaluate(self, route: _Routable, *, from_web: bool = False) -> SafetyOutcome:
        """Convenience wrapper to submit a `RouteResult` directly to the gate."""
        if route.execute_fn is None:
            return SafetyOutcome(
                executed=False,
                needs_confirmation=False,
                blocked=False,
                reply=route.reply_prompt,
                reason="no_action",
            )
        return self.submit(
            intent=route.intent,
            risk=route.risk,
            description=route.description or route.intent,
            execute_fn=route.execute_fn,
            confirm_prompt=route.reply_prompt,
            from_web=from_web,
        )

    def confirm(
        self,
        transcript_en: str,
        transcript_ta: str = "",
        is_owner_voice: bool = False,
    ) -> ConfirmationOutcome:
        """Resolve a pending risky/shell action.

        Approves and executes ONLY when:
        1. A pending action exists and has not expired.
        2. The screen is unlocked.
        3. Either transcript is clearly affirmative (and neither is negative).
        4. `is_owner_voice` is True.

        Every non-approval path rejects and clears the pending action.
        """
        pending = self._pending
        if pending is None:
            return ConfirmationOutcome(
                approved=False,
                executed=False,
                reply="There is nothing waiting for confirmation.",
                reason="no_pending_action",
            )

        # Always clear pending on any confirmation attempt so stale actions never linger.
        self._pending = None

        if self._platform.is_screen_locked():
            return ConfirmationOutcome(
                approved=False,
                executed=False,
                reply="The screen is locked. Action cancelled.",
                reason="screen_locked",
            )

        if (
            self._confirm_timeout_s is not None
            and (self._clock() - pending.created_at) > self._confirm_timeout_s
        ):
            return ConfirmationOutcome(
                approved=False,
                executed=False,
                reply="Confirmation timed out. Action cancelled.",
                reason="expired",
            )

        if not (transcript_en.strip() or transcript_ta.strip()):
            return ConfirmationOutcome(
                approved=False,
                executed=False,
                reply="I didn't hear a confirmation. Action cancelled.",
                reason="empty_or_unclear",
            )

        if not is_affirmative(
            transcript_en,
            transcript_ta,
            yes_words=self._yes_words,
            no_words=self._no_words,
        ):
            return ConfirmationOutcome(
                approved=False,
                executed=False,
                reply="Action cancelled.",
                reason="not_affirmative",
            )

        if not is_owner_voice:
            return ConfirmationOutcome(
                approved=False,
                executed=False,
                reply="Voice did not match the owner. Action cancelled.",
                reason="not_owner_voice",
            )

        res = pending.execute_fn()
        reply = res.message or f"Done: {pending.description}."
        return ConfirmationOutcome(
            approved=True,
            executed=True,
            reply=reply,
            reason="approved",
            result=res,
        )
