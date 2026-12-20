"""Rule-based command parser for English + Tanglish (mixed Tamil & English).

Checks BOTH transcripts (`pair.en` and `pair.ta`) in strict priority order:
1. Standalone stop / cancel across either transcript.
2. Fixed English + Tanglish command rules covering timers, power, media,
   volume, brightness, files (trash/find/folder), and apps (open/close).
3. Returns `None` when unmatched so the router can hand off to Phase 5 LLM.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from vela.lang import DEFAULT_LANGUAGES, AliasCatalog, load_aliases
from vela.platform.base import PowerAction
from vela.safety import RiskLevel
from vela.skills.system import DEFAULT_BRIGHTNESS_STEP, DEFAULT_VOLUME_STEP, POWER_RISK
from vela.skills.timers import parse_duration_seconds


class TranscriptLike(Protocol):
    """Duck-typed protocol matching `vela.speech.stt.TranscriptPair`."""

    @property
    def ta(self) -> str: ...

    @property
    def en(self) -> str: ...


@dataclass(frozen=True)
class RuleMatch:
    """Structured result of matching a fixed command rule."""

    intent: str
    risk: RiskLevel
    params: dict[str, Any] = field(default_factory=dict)
    matched_text: str = ""
    matched_lang: str = "en"


# Leading wake/politeness prefixes stripped before command matching.
_PREFIX_RE = re.compile(
    r"^(?:(?:hey\s+)?(?:jarvis|vela)\s*,?\s*|"
    r"(?:please|can\s+you|could\s+you|would\s+you)\s+)+",
    re.IGNORECASE,
)

# Standalone cancel/stop phrases (never matches "cancel timer" or "stop music").
_CANCEL_EXACT = frozenset(
    {
        "stop",
        "stop it",
        "cancel",
        "cancel it",
        "cancel that",
        "never mind",
        "nevermind",
        "forget it",
        "abort",
        "niruthu",
        "vendam",
        "venda",
        "venam",
        "நிறுத்து",
        "வேண்டாம்",
        "வேணாம்",
        "கேன்சல்",
    }
)

_NUMBER_WORDS: dict[str, int] = {
    "zero": 0,
    "ten": 10,
    "fifteen": 15,
    "twenty": 20,
    "twenty five": 25,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "seventy five": 75,
    "eighty": 80,
    "ninety": 90,
    "hundred": 100,
    "one hundred": 100,
    "max": 100,
    "full": 100,
    "half": 50,
    "minimum": 10,
    "min": 10,
}

# ---- Compiled patterns --------------------------------------------------

_TIMER_CANCEL_RE = re.compile(
    r"^(?:(?:cancel|stop|delete|clear|remove)\s+(?:the\s+|my\s+)?(?P<all>all\s+)?timers?|"
    r"(?P<all_ta>all\s+|ella\s+|எல்லா\s+)?(?:timer|டைமர்)\s*(?:cancel|stop|niruthu|delete|கேன்சல்|நிறுத்து)(?:\s+(?:pannu|panna|பண்ணு))?)$",
    re.IGNORECASE,
)
_TIMER_STATUS_RE = re.compile(
    r"(?:how\s+much\s+time(?:\s+is)?\s+left|time\s+left\s+on\s+(?:the\s+)?timer|"
    r"timer\s+status|check\s+(?:the\s+)?timer|timer\s+evlo\s+neram)",
    re.IGNORECASE,
)
_TIMER_WORD_RE = re.compile(r"\b(?:timer|timers|remind\s+me\s+in)\b|டைமர்", re.IGNORECASE)

_POWER_LOCK_RE = re.compile(
    r"^(?:lock(?:\s+(?:the\s+)?(?:screen|computer|laptop|pc|system))?|"
    r"(?:screen|system|laptop|computer|pc|ஸ்கிரீன்)\s*(?:lock|லாக்)(?:\s+(?:pannu|panna|பண்ணு))?|"
    r"லாக்\s+பண்ணு)$",
    re.IGNORECASE,
)
_POWER_SHUTDOWN_RE = re.compile(
    r"^(?:(?:shut\s*down|power\s+off)(?:\s+(?:the\s+)?(?:computer|laptop|pc|system|machine))?|"
    r"turn\s+off\s+(?:the\s+)?(?:computer|laptop|pc|system|machine)|"
    r"(?:system|computer|laptop|pc)\s+(?:shut\s*down|off|power\s+off)(?:\s+(?:pannu|panna))?|"
    r"(?:ஷட்டவுன்|ஷட்\s*டவுன்)(?:\s+பண்ணு)?|கணினியை\s+நிறுத்து)$",
    re.IGNORECASE,
)
_POWER_RESTART_RE = re.compile(
    r"^(?:(?:restart|reboot)(?:\s+(?:the\s+)?(?:computer|laptop|pc|system|machine))?|"
    r"(?:system|computer|laptop|pc)\s+(?:restart|reboot)(?:\s+(?:pannu|panna))?|"
    r"ரீஸ்டார்ட்(?:\s+பண்ணு)?)$",
    re.IGNORECASE,
)
_POWER_SLEEP_RE = re.compile(
    r"^(?:(?:go\s+to\s+sleep|sleep|suspend|put\s+(?:the\s+)?(?:computer|laptop|pc|system)\s+to\s+sleep)|"
    r"(?:system|computer|laptop|pc)?\s*sleep(?:\s+mode)?\s+(?:podu|pannu|panna)|"
    r"ஸ்லீப்(?:\s+பண்ணு)?)$",
    re.IGNORECASE,
)
_POWER_LOGOUT_RE = re.compile(
    r"^(?:(?:log\s*out|sign\s*out)(?:\s+(?:of\s+)?(?:my\s+)?(?:session|account|computer|system))?|"
    r"(?:log\s*out|sign\s*out)\s+(?:pannu|panna)|"
    r"லாக்\s*அவுட்(?:\s+பண்ணு)?)$",
    re.IGNORECASE,
)

_MEDIA_NEXT_RE = re.compile(
    r"^(?:(?:next|skip)\s+(?:the\s+|this\s+)?(?:song|track|music|video)|skip|"
    r"(?:next|adutha)\s+(?:song|track|paatu)\s*(?:podu|pannu|panna)?|"
    r"(?:அடுத்த\s+பாட்டு|நெக்ஸ்ட்\s+சாங்)(?:\s+போடு)?)$",
    re.IGNORECASE,
)
_MEDIA_PREV_RE = re.compile(
    r"^(?:(?:previous|prev|last)\s+(?:song|track|music|video)|"
    r"(?:previous|prev|munnadi|mundhaiya)\s+(?:song|track|paatu)\s*(?:podu|pannu|panna)?|"
    r"முந்தைய\s+பாட்டு(?:\s+போடு)?)$",
    re.IGNORECASE,
)
_MEDIA_STOP_RE = re.compile(
    r"^(?:stop\s+(?:the\s+)?(?:music|song|songs|playback|media|audio|player)|"
    r"(?:music|song|paatu|media)\s+(?:stop|niruthu)(?:\s+(?:pannu|panna))?|"
    r"(?:பாட்டு|மியூசிக்)\s+நிறுத்து)$",
    re.IGNORECASE,
)
_MEDIA_PLAY_PAUSE_RE = re.compile(
    r"^(?:(?:pause|play|resume)(?:\s+(?:the\s+)?(?:music|song|songs|track|video|playback|media))?|"
    r"play\s*/?\s*pause|"
    r"(?:music|song|paatu)\s+(?:play|pause|resume|podu)(?:\s+(?:pannu|panna))?|"
    r"(?:பாட்டு\s+போடு|(?:மியூசிக்\s+)?பாஸ்\s+பண்ணு))$",
    re.IGNORECASE,
)

_UNMUTE_RE = re.compile(
    r"^(?:unmute(?:\s+(?:the\s+)?(?:volume|audio|sound|mic|system))?|"
    r"(?:volume|sound|audio)\s+unmute(?:\s+(?:pannu|panna))?|"
    r"(?:sound|volume)\s+on\s+(?:pannu|panna)|"
    r"அன்மியூட்(?:\s+பண்ணு)?)$",
    re.IGNORECASE,
)
_MUTE_RE = re.compile(
    r"^(?:mute(?:\s+(?:the\s+)?(?:volume|audio|sound|system))?|"
    r"(?:volume|sound|audio)\s+(?:mute|off)(?:\s+(?:pannu|panna))?|"
    r"(?:மியூட்(?:\s+பண்ணு)?|சவுண்ட்\s+ஆஃப்\s+பண்ணு))$",
    re.IGNORECASE,
)
_VOLUME_SET_RE = re.compile(
    r"^(?:(?:set\s+(?:the\s+)?)?(?:volume|sound|வால்யூம்|சவுண்ட்)\s+(?:to\s+)?(?P<val>\d{1,3}|[a-z]+(?:\s+[a-z]+)?)\s*(?:%|percent|per\s+cent)?(?:\s+(?:vai|vaikka|set\s+pannu|pannu|வை))?)$",
    re.IGNORECASE,
)
_VOLUME_DOWN_RE = re.compile(
    r"(?:(?:turn\s+down|decrease|lower|reduce)\s+(?:the\s+)?(?:volume|sound)|"
    r"(?:turn\s+)?(?:the\s+)?(?:volume|sound)\s+down|"
    r"\b(?:quieter|softer)\b|"
    r"(?:volume|sound|வால்யூம்|சவுண்ட்)\s+(?:konjam\s+|romba\s+|கொஞ்சம்\s+)?"
    r"(?:kammi|kurai|kuraichu|decrease|down|low|கம்மி|குறை))",
    re.IGNORECASE,
)
_VOLUME_UP_RE = re.compile(
    r"(?:(?:turn\s+up|increase|raise|boost)\s+(?:the\s+)?(?:volume|sound)|"
    r"(?:turn\s+)?(?:the\s+)?(?:volume|sound)\s+up|"
    r"\blouder\b|"
    r"(?:volume|sound|வால்யூம்|சவுண்ட்)\s+(?:konjam\s+|romba\s+|கொஞ்சம்\s+)?"
    r"(?:athigam|adhigam|ethu|yeththu|jasti|jaasthi|increase|up|high|அதிகம்|ஏத்து))",
    re.IGNORECASE,
)

_BRIGHTNESS_SET_RE = re.compile(
    r"^(?:(?:set\s+(?:the\s+)?)?(?:screen\s+)?(?:brightness|பிரைட்னஸ்)\s+(?:to\s+)?(?P<val>\d{1,3}|[a-z]+(?:\s+[a-z]+)?)\s*(?:%|percent|per\s+cent)?(?:\s+(?:vai|vaikka|set\s+pannu|pannu|வை))?)$",
    re.IGNORECASE,
)
_BRIGHTNESS_DOWN_RE = re.compile(
    r"(?:(?:turn\s+down|decrease|lower|reduce)\s+(?:the\s+)?(?:screen\s+)?brightness|"
    r"brightness\s+down|"
    r"dim\s+(?:the\s+)?screen|\bdarker\b|"
    r"(?:brightness|பிரைட்னஸ்)\s+(?:konjam\s+|romba\s+|கொஞ்சம்\s+)?"
    r"(?:kammi|kurai|kuraichu|decrease|down|low|கம்மி|குறை))",
    re.IGNORECASE,
)
_BRIGHTNESS_UP_RE = re.compile(
    r"(?:(?:turn\s+up|increase|raise|boost)\s+(?:the\s+)?(?:screen\s+)?brightness|"
    r"brightness\s+up|"
    r"(?:screen\s+)?\bbrighter\b|"
    r"(?:brightness|பிரைட்னஸ்)\s+(?:konjam\s+|romba\s+|கொஞ்சம்\s+)?"
    r"(?:athigam|adhigam|ethu|yeththu|jasti|jaasthi|increase|up|high|அதிகம்|ஏத்து))",
    re.IGNORECASE,
)

_STEP_BY_RE = re.compile(r"\bby\s+(\d{1,3})\b", re.IGNORECASE)
_BIG_STEP_RE = re.compile(r"\b(?:romba|a\s+lot|much)\b|ரொம்ப", re.IGNORECASE)

# Files: Trash (ALWAYS RISKY)
_TRASH_EN_RE = re.compile(
    r"^(?:(?:delete|remove|trash)\s+(?:the\s+|my\s+)?(?:file\s+)?(?P<target>.+?)"
    r"(?:\s+from\s+(?P<folder>[a-zA-Z\u0b80-\u0bff]+))?|"
    r"(?:move|put|send)\s+(?:the\s+|my\s+)?(?:file\s+)?(?P<target2>.+?)\s+(?:to|in|into)\s+(?:the\s+)?(?:trash|recycle\s+bin))$",
    re.IGNORECASE,
)
_TRASH_TA_RE = re.compile(
    r"^(?P<target>.+?)\s+(?:delete|remove|trash|azhi|டெலீட்|அழி)(?:\s+(?:pannu|panna|la\s+podu|பண்ணு))?$",
    re.IGNORECASE,
)

# Files: Find
_FIND_EN_RE = re.compile(
    r"^(?:(?:find|locate|search\s+for|search)\s+(?:the\s+|my\s+)?(?:file\s+)?(?P<query>.+?)"
    r"(?:\s+in\s+(?P<folder>[a-zA-Z\u0b80-\u0bff]+))?|"
    r"where\s+is\s+(?:the\s+|my\s+)?(?:file\s+)?(?P<query2>.+?))$",
    re.IGNORECASE,
)
_FIND_TA_RE = re.compile(
    r"^(?P<query>.+?)\s+(?:enga\s+irukku|thedu|find\s+pannu|search\s+pannu|எங்கே\s+இருக்கு|தேடு)$",
    re.IGNORECASE,
)

# Open / Close (checked against folder aliases first, then apps)
_OPEN_EN_RE = re.compile(
    r"^(?:open|launch|start|run)\s+(?:the\s+|my\s+)?(?P<target>.+?)$",
    re.IGNORECASE,
)
_OPEN_TA_RE = re.compile(
    r"^(?P<target>.+?)\s+(?:open\s+(?:pannu|panna|panu)|launch\s+(?:pannu|panna)|start\s+(?:pannu|panna)|"
    r"on\s+(?:pannu|panna)|thira|ஓபன்\s+பண்ணு|திற|ஆரம்பி)$",
    re.IGNORECASE,
)
_CLOSE_EN_RE = re.compile(
    r"^(?:close|quit|exit)\s+(?:the\s+|my\s+)?(?P<target>.+?)$",
    re.IGNORECASE,
)
_CLOSE_TA_RE = re.compile(
    r"^(?P<target>.+?)\s+(?:close\s+(?:pannu|panna|panu)|quit\s+(?:pannu|panna)|"
    r"moodu|off\s+(?:pannu|panna)|க்ளோஸ்\s+பண்ணு|மூடு)$",
    re.IGNORECASE,
)

_EXPLICIT_FOLDER_RE = re.compile(
    r"^(?P<name>.+?)\s+(?:folder|directory|dir|ஃபோல்டர்|போல்டர்)$",
    re.IGNORECASE,
)


def _clean_utterance(text: str) -> str:
    cleaned = " ".join(text.strip().strip(".,!?\"'").split())
    cleaned = _PREFIX_RE.sub("", cleaned).strip()
    return cleaned


def _clean_target(target: str) -> str:
    cleaned = " ".join(target.strip().strip(".,!?\"'").split())
    # Strip explicit hyphenated Tamil accusative suffix like "old report-a" / "report-ai".
    cleaned = re.sub(r"-(?:a|ai)$", "", cleaned, flags=re.IGNORECASE).strip()
    # Strip leading/trailing "file" qualifier if another word exists.
    stripped = re.sub(r"^(?:the|my)\s+", "", cleaned, flags=re.IGNORECASE).strip()
    if stripped:
        cleaned = stripped
    no_file = re.sub(r"\s+file$", "", cleaned, flags=re.IGNORECASE).strip()
    if no_file:
        cleaned = no_file
    return cleaned


def _parse_percent(raw: str) -> int | None:
    token = " ".join(raw.strip().casefold().split())
    if token.isdigit():
        return int(token)
    return _NUMBER_WORDS.get(token)


def _extract_step(text: str, default: int) -> int:
    m = _STEP_BY_RE.search(text)
    if m:
        return max(1, min(100, int(m.group(1))))
    if _BIG_STEP_RE.search(text):
        return 25
    return default


def _is_known_folder(name: str, folder_aliases: Mapping[str, str]) -> bool:
    norm = " ".join(name.strip().casefold().split())
    return norm in folder_aliases


def _match_single(text: str, lang: str, catalog: AliasCatalog) -> RuleMatch | None:
    if not text:
        return None

    # 1. Timers
    m = _TIMER_CANCEL_RE.match(text)
    if m:
        cancel_all = bool(m.group("all") or m.group("all_ta"))
        return RuleMatch(
            intent="timers.cancel",
            risk=RiskLevel.SAFE,
            params={"cancel_all": cancel_all},
            matched_text=text,
            matched_lang=lang,
        )

    if _TIMER_STATUS_RE.search(text):
        return RuleMatch(
            intent="timers.status",
            risk=RiskLevel.SAFE,
            matched_text=text,
            matched_lang=lang,
        )

    if _TIMER_WORD_RE.search(text):
        duration_s = parse_duration_seconds(text)
        if duration_s is not None:
            return RuleMatch(
                intent="timers.set",
                risk=RiskLevel.SAFE,
                params={"duration_s": duration_s},
                matched_text=text,
                matched_lang=lang,
            )

    # 2. Power
    for pattern, action in (
        (_POWER_LOCK_RE, PowerAction.LOCK),
        (_POWER_SHUTDOWN_RE, PowerAction.SHUTDOWN),
        (_POWER_RESTART_RE, PowerAction.RESTART),
        (_POWER_SLEEP_RE, PowerAction.SLEEP),
        (_POWER_LOGOUT_RE, PowerAction.LOGOUT),
    ):
        if pattern.match(text):
            return RuleMatch(
                intent="system.power",
                risk=POWER_RISK[action],
                params={"action": action},
                matched_text=text,
                matched_lang=lang,
            )

    # 3. Media
    if _MEDIA_NEXT_RE.match(text):
        return RuleMatch("media.next", RiskLevel.SAFE, matched_text=text, matched_lang=lang)
    if _MEDIA_PREV_RE.match(text):
        return RuleMatch("media.previous", RiskLevel.SAFE, matched_text=text, matched_lang=lang)
    if _MEDIA_STOP_RE.match(text):
        return RuleMatch("media.stop", RiskLevel.SAFE, matched_text=text, matched_lang=lang)
    if _MEDIA_PLAY_PAUSE_RE.match(text):
        return RuleMatch("media.play_pause", RiskLevel.SAFE, matched_text=text, matched_lang=lang)

    # 4. Volume & Mute (unmute before mute!)
    if _UNMUTE_RE.match(text):
        return RuleMatch("system.unmute", RiskLevel.SAFE, matched_text=text, matched_lang=lang)
    if _MUTE_RE.match(text):
        return RuleMatch("system.mute", RiskLevel.SAFE, matched_text=text, matched_lang=lang)

    m = _VOLUME_SET_RE.match(text)
    if m:
        val = _parse_percent(m.group("val"))
        if val is not None:
            return RuleMatch(
                intent="system.volume_set",
                risk=RiskLevel.SAFE,
                params={"percent": max(0, min(100, val))},
                matched_text=text,
                matched_lang=lang,
            )

    if _VOLUME_DOWN_RE.search(text):
        return RuleMatch(
            intent="system.volume_down",
            risk=RiskLevel.SAFE,
            params={"step": _extract_step(text, DEFAULT_VOLUME_STEP)},
            matched_text=text,
            matched_lang=lang,
        )
    if _VOLUME_UP_RE.search(text):
        return RuleMatch(
            intent="system.volume_up",
            risk=RiskLevel.SAFE,
            params={"step": _extract_step(text, DEFAULT_VOLUME_STEP)},
            matched_text=text,
            matched_lang=lang,
        )

    # 5. Brightness
    m = _BRIGHTNESS_SET_RE.match(text)
    if m:
        val = _parse_percent(m.group("val"))
        if val is not None:
            return RuleMatch(
                intent="system.brightness_set",
                risk=RiskLevel.SAFE,
                params={"percent": max(1, min(100, val))},
                matched_text=text,
                matched_lang=lang,
            )

    if _BRIGHTNESS_DOWN_RE.search(text):
        return RuleMatch(
            intent="system.brightness_down",
            risk=RiskLevel.SAFE,
            params={"step": _extract_step(text, DEFAULT_BRIGHTNESS_STEP)},
            matched_text=text,
            matched_lang=lang,
        )
    if _BRIGHTNESS_UP_RE.search(text):
        return RuleMatch(
            intent="system.brightness_up",
            risk=RiskLevel.SAFE,
            params={"step": _extract_step(text, DEFAULT_BRIGHTNESS_STEP)},
            matched_text=text,
            matched_lang=lang,
        )

    # 6. Files: Trash (ALWAYS RISKY)
    m = _TRASH_EN_RE.match(text)
    if m:
        raw_target = m.group("target") or m.group("target2") or ""
        target = _clean_target(raw_target)
        folder = m.group("folder")
        if target:
            params: dict[str, Any] = {"query": target}
            if folder:
                params["folder"] = folder
            return RuleMatch(
                intent="files.trash",
                risk=RiskLevel.RISKY,
                params=params,
                matched_text=text,
                matched_lang=lang,
            )

    m = _TRASH_TA_RE.match(text)
    if m:
        target = _clean_target(m.group("target"))
        if target:
            return RuleMatch(
                intent="files.trash",
                risk=RiskLevel.RISKY,
                params={"query": target},
                matched_text=text,
                matched_lang=lang,
            )

    # 7. Files: Find
    m = _FIND_EN_RE.match(text)
    if m:
        raw_query = m.group("query") or m.group("query2") or ""
        query = _clean_target(raw_query)
        folder = m.group("folder")
        if query:
            params = {"query": query}
            if folder:
                params["folder"] = folder
            return RuleMatch(
                intent="files.find",
                risk=RiskLevel.SAFE,
                params=params,
                matched_text=text,
                matched_lang=lang,
            )

    m = _FIND_TA_RE.match(text)
    if m:
        query = _clean_target(m.group("query"))
        if query:
            return RuleMatch(
                intent="files.find",
                risk=RiskLevel.SAFE,
                params={"query": query},
                matched_text=text,
                matched_lang=lang,
            )

    # 8. Open: known folder first, else app
    for pattern in (_OPEN_TA_RE, _OPEN_EN_RE):
        m = pattern.match(text)
        if m:
            target = _clean_target(m.group("target"))
            if not target:
                continue
            explicit_folder = _EXPLICIT_FOLDER_RE.match(target)
            if explicit_folder:
                return RuleMatch(
                    intent="files.open_folder",
                    risk=RiskLevel.SAFE,
                    params={"folder": explicit_folder.group("name").strip()},
                    matched_text=text,
                    matched_lang=lang,
                )
            if _is_known_folder(target, catalog.folders):
                return RuleMatch(
                    intent="files.open_folder",
                    risk=RiskLevel.SAFE,
                    params={"folder": target},
                    matched_text=text,
                    matched_lang=lang,
                )
            return RuleMatch(
                intent="apps.open",
                risk=RiskLevel.SAFE,
                params={"app": target},
                matched_text=text,
                matched_lang=lang,
            )

    # 9. Close app
    for pattern in (_CLOSE_TA_RE, _CLOSE_EN_RE):
        m = pattern.match(text)
        if m:
            target = _clean_target(m.group("target"))
            if target:
                return RuleMatch(
                    intent="apps.close",
                    risk=RiskLevel.SAFE,
                    params={"app": target},
                    matched_text=text,
                    matched_lang=lang,
                )

    return None


def _extract_pair(pair: TranscriptLike | str) -> tuple[str, str]:
    if isinstance(pair, str):
        return _clean_utterance(pair), ""
    return _clean_utterance(pair.en), _clean_utterance(pair.ta)


def match_rules(
    pair: TranscriptLike | str,
    *,
    catalog: AliasCatalog | None = None,
) -> RuleMatch | None:
    """Check BOTH English and Tamil transcripts against fixed command rules.

    Priority:
    1. Standalone "stop" / "cancel" in either transcript wins immediately.
    2. Fixed English + Tanglish skill rules checked on `en` first, then `ta`.
    3. `None` if unmatched (ready for Phase 5 LLM fallback).
    """
    en_text, ta_text = _extract_pair(pair)
    if not en_text and not ta_text:
        return None

    # (1) Stop / cancel first across BOTH transcripts.
    for lang, text in (("en", en_text), ("ta", ta_text)):
        if text and text.casefold() in _CANCEL_EXACT:
            return RuleMatch(
                intent="control.cancel",
                risk=RiskLevel.SAFE,
                matched_text=text,
                matched_lang=lang,
            )

    active_catalog = catalog if catalog is not None else load_aliases(DEFAULT_LANGUAGES)

    # (2) Match concrete skill rules in English transcript first, then Tamil transcript.
    for lang, text in (("en", en_text), ("ta", ta_text)):
        hit = _match_single(text, lang, active_catalog)
        if hit is not None:
            return hit

    return None
