"""Command router bridging dual-STT transcripts to skills and SafetyGate.

Accepts `TranscriptPair` (or any duck-typed `.en`/`.ta` object), checks rules
on BOTH transcripts, and returns a structured `RouteResult` with:
- `intent`: canonical intent name (or `"unmatched"` for Phase 5 LLM handoff)
- `risk`: `RiskLevel` (`SAFE`, `RISKY`, `SHELL`)
- `reply_prompt`: always-English confirmation prompt or status reply
- `execute_fn`: zero-argument callable returning `ActionResult` (or `None` when unmatched)
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from vela.brain.rules import RuleMatch, TranscriptLike, match_rules
from vela.lang import DEFAULT_LANGUAGES, load_aliases
from vela.platform.base import ActionResult, Platform, PowerAction
from vela.safety import RiskLevel
from vela.skills import apps, files, media, system, timers


@dataclass(frozen=True)
class RouteResult:
    """Structured routing output ready for `SafetyGate` and `VoiceService`."""

    intent: str
    risk: RiskLevel
    reply_prompt: str
    execute_fn: Callable[[], ActionResult] | None
    matched: bool = True
    params: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    matched_lang: str = ""


class CommandRouter:
    """Routes dual-STT transcripts to skill callables with risk classification."""

    def __init__(
        self,
        platform: Platform,
        *,
        timer_manager: timers.TimerManager | None = None,
        languages: Sequence[str] = DEFAULT_LANGUAGES,
        extra_app_aliases: Mapping[str, str] | None = None,
        extra_folder_aliases: Mapping[str, str] | None = None,
    ) -> None:
        self._platform = platform
        self._timers = timer_manager if timer_manager is not None else timers.TimerManager()
        self._system_state = system.SystemState()
        self._catalog = load_aliases(
            languages,
            extra_app_aliases=extra_app_aliases,
            extra_folder_aliases=extra_folder_aliases,
        )

    @property
    def timer_manager(self) -> timers.TimerManager:
        return self._timers

    def route(self, pair: TranscriptLike | str) -> RouteResult:
        """Route a transcript pair to a `RouteResult` without executing it."""
        hit = match_rules(pair, catalog=self._catalog)
        if hit is None:
            return RouteResult(
                intent="unmatched",
                risk=RiskLevel.SAFE,
                reply_prompt="I didn't understand that command.",
                execute_fn=None,
                matched=False,
                description="unmatched utterance",
            )
        return self._build_route(hit)

    def _build_route(self, hit: RuleMatch) -> RouteResult:
        intent = hit.intent
        p = hit.params

        if intent == "control.cancel":
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Cancelled.",
                execute_fn=lambda: ActionResult.success("Cancelled."),
                params=p,
                description="cancel current action",
                matched_lang=hit.matched_lang,
            )

        if intent == "apps.open":
            app_query = p["app"]
            _, display = apps.resolve_app_id(app_query, self._platform, self._catalog.apps)
            label = display or app_query
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt=f"Opening {label}.",
                execute_fn=lambda q=app_query: apps.open_app(self._platform, q, self._catalog.apps),
                params=p,
                description=f"open {label}",
                matched_lang=hit.matched_lang,
            )

        if intent == "apps.close":
            app_query = p["app"]
            _, display = apps.resolve_app_id(app_query, self._platform, self._catalog.apps)
            label = display or app_query
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt=f"Closing {label}.",
                execute_fn=lambda q=app_query: apps.close_app(
                    self._platform, q, self._catalog.apps
                ),
                params=p,
                description=f"close {label}",
                matched_lang=hit.matched_lang,
            )

        if intent == "system.volume_up":
            step = int(p.get("step", system.DEFAULT_VOLUME_STEP))
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Turning volume up.",
                execute_fn=lambda s=step: system.volume_up(self._platform, s),
                params=p,
                description=f"increase volume by {step}%",
                matched_lang=hit.matched_lang,
            )

        if intent == "system.volume_down":
            step = int(p.get("step", system.DEFAULT_VOLUME_STEP))
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Turning volume down.",
                execute_fn=lambda s=step: system.volume_down(self._platform, s),
                params=p,
                description=f"decrease volume by {step}%",
                matched_lang=hit.matched_lang,
            )

        if intent == "system.volume_set":
            percent = int(p["percent"])
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt=f"Setting volume to {percent} percent.",
                execute_fn=lambda v=percent: system.set_volume(self._platform, v),
                params=p,
                description=f"set volume to {percent}%",
                matched_lang=hit.matched_lang,
            )

        if intent == "system.mute":
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Muted.",
                execute_fn=lambda: system.mute(self._platform),
                params=p,
                description="mute audio",
                matched_lang=hit.matched_lang,
            )

        if intent == "system.unmute":
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Unmuted.",
                execute_fn=lambda: system.unmute(self._platform),
                params=p,
                description="unmute audio",
                matched_lang=hit.matched_lang,
            )

        if intent == "system.brightness_up":
            step = int(p.get("step", system.DEFAULT_BRIGHTNESS_STEP))
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Increasing brightness.",
                execute_fn=lambda s=step: system.brightness_up(
                    self._platform, s, state=self._system_state
                ),
                params=p,
                description=f"increase brightness by {step}%",
                matched_lang=hit.matched_lang,
            )

        if intent == "system.brightness_down":
            step = int(p.get("step", system.DEFAULT_BRIGHTNESS_STEP))
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Decreasing brightness.",
                execute_fn=lambda s=step: system.brightness_down(
                    self._platform, s, state=self._system_state
                ),
                params=p,
                description=f"decrease brightness by {step}%",
                matched_lang=hit.matched_lang,
            )

        if intent == "system.brightness_set":
            percent = int(p["percent"])
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt=f"Setting brightness to {percent} percent.",
                execute_fn=lambda v=percent: system.set_brightness(
                    self._platform, v, state=self._system_state
                ),
                params=p,
                description=f"set brightness to {percent}%",
                matched_lang=hit.matched_lang,
            )

        if intent == "system.power":
            action: PowerAction = p["action"]
            risk = system.power_risk(action)
            desc = system.POWER_DESCRIPTIONS[action]
            reply = (
                system.POWER_REPLIES[action]
                if risk == RiskLevel.SAFE
                else f"Say yes to confirm: {desc}."
            )
            return RouteResult(
                intent=intent,
                risk=risk,
                reply_prompt=reply,
                execute_fn=lambda a=action: system.power_action(self._platform, a),
                params=p,
                description=desc,
                matched_lang=hit.matched_lang,
            )

        if intent == "media.play_pause":
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Toggled playback.",
                execute_fn=lambda: media.play_pause(self._platform),
                params=p,
                description="play or pause media",
                matched_lang=hit.matched_lang,
            )

        if intent == "media.next":
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Skipping to the next track.",
                execute_fn=lambda: media.next_track(self._platform),
                params=p,
                description="next track",
                matched_lang=hit.matched_lang,
            )

        if intent == "media.previous":
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Going to the previous track.",
                execute_fn=lambda: media.previous_track(self._platform),
                params=p,
                description="previous track",
                matched_lang=hit.matched_lang,
            )

        if intent == "media.stop":
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Stopped playback.",
                execute_fn=lambda: media.stop_media(self._platform),
                params=p,
                description="stop media playback",
                matched_lang=hit.matched_lang,
            )

        if intent == "files.open_folder":
            folder_query = p["folder"]
            key, _ = files.resolve_folder(folder_query, self._platform, self._catalog.folders)
            folder_label = key or self._catalog.folders.get(folder_query.casefold(), folder_query)
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt=f"Opening {folder_label} folder.",
                execute_fn=lambda f=folder_query: files.open_folder(
                    self._platform, f, self._catalog.folders
                ),
                params=p,
                description=f"open {folder_label} folder",
                matched_lang=hit.matched_lang,
            )

        if intent == "files.find":
            query = p["query"]
            folder_query = p.get("folder")
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt=f"Searching for {query}.",
                execute_fn=lambda q=query, f=folder_query: files.find_file_action(
                    self._platform, q, folder_query=f, folder_aliases=self._catalog.folders
                ),
                params=p,
                description=f"find {query}",
                matched_lang=hit.matched_lang,
            )

        if intent == "files.trash":
            query = p["query"]
            folder_query = p.get("folder")
            # Preview matched filename if available so confirmation prompt is clear.
            matches = files.find_files(
                self._platform,
                query,
                folder_query=folder_query,
                folder_aliases=self._catalog.folders,
            )
            target_label = matches[0].name if matches else query
            target_arg = matches[0] if matches else query
            return RouteResult(
                intent=intent,
                risk=RiskLevel.RISKY,
                reply_prompt=f"Say yes to move {target_label} to Trash.",
                execute_fn=lambda t=target_arg, f=folder_query: files.trash_file(
                    self._platform, t, folder_query=f, folder_aliases=self._catalog.folders
                ),
                params=p,
                description=f"move {target_label} to Trash",
                matched_lang=hit.matched_lang,
            )

        if intent == "timers.set":
            duration_s = float(p["duration_s"])
            formatted = timers.format_duration(duration_s)
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt=f"Timer set for {formatted}.",
                execute_fn=lambda d=duration_s: self._timers.set_timer(d),
                params=p,
                description=f"set a {formatted} timer",
                matched_lang=hit.matched_lang,
            )

        if intent == "timers.cancel":
            cancel_all = bool(p.get("cancel_all", False))
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Cancelling timer.",
                execute_fn=lambda ca=cancel_all: self._timers.cancel_timer(cancel_all=ca),
                params=p,
                description="cancel timer",
                matched_lang=hit.matched_lang,
            )

        if intent == "timers.status":
            return RouteResult(
                intent=intent,
                risk=RiskLevel.SAFE,
                reply_prompt="Checking timers.",
                execute_fn=lambda: self._timers.status(),
                params=p,
                description="check active timers",
                matched_lang=hit.matched_lang,
            )

        return RouteResult(
            intent="unmatched",
            risk=RiskLevel.SAFE,
            reply_prompt="I didn't understand that command.",
            execute_fn=None,
            matched=False,
            description="unmatched utterance",
        )
