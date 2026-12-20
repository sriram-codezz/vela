"""App launching and closing skill with alias resolution + fuzzy matching.

Calls ONLY `Platform.list_installed_apps()`, `Platform.open_app()`, and
`Platform.close_app()`.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping

from vela.lang import DEFAULT_LANGUAGES, load_aliases
from vela.platform.base import ActionResult, Platform

_TRAILING_FILLER_RE = re.compile(
    r"\b(?:app|application|program|software|window)\b$",
    re.IGNORECASE,
)


def _normalize(text: str) -> str:
    cleaned = " ".join(text.strip().strip(".,!?\"'").casefold().split())
    cleaned = _TRAILING_FILLER_RE.sub("", cleaned).strip()
    return cleaned


def resolve_app_id(
    query: str,
    platform: Platform,
    aliases: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Resolve a spoken English/Tanglish/Tamil app name to `(launch_id, display_name)`.

    Resolution order:
    1. Exact alias lookup (language packs + optional user aliases).
    2. Fuzzy alias lookup (for slight ASR typos like "chrom" -> "chrome").
    3. Exact match against `platform.list_installed_apps()` display names or launch IDs.
    4. Token/substring match against installed apps.
    5. Fuzzy match against installed apps.
    6. Fallback to the canonical alias or normalized query so `Platform` can still try it.
    """
    raw_norm = _normalize(query)
    if not raw_norm:
        return "", ""

    alias_map: Mapping[str, str]
    if aliases is None:
        alias_map = load_aliases(DEFAULT_LANGUAGES).apps
    else:
        alias_map = {k.casefold(): v.casefold() for k, v in aliases.items()}

    canonical = alias_map.get(raw_norm)
    if canonical is None and alias_map:
        close_alias = difflib.get_close_matches(raw_norm, alias_map.keys(), n=1, cutoff=0.78)
        if close_alias:
            canonical = alias_map[close_alias[0]]

    candidates = [c for c in (canonical, raw_norm) if c]
    installed = platform.list_installed_apps()

    if installed:
        # 1. Exact display name or launch id match
        for cand in candidates:
            for display, launch_id in installed.items():
                if display.casefold() == cand or launch_id.casefold() == cand:
                    return launch_id, display

        # 2. Substring / token match (e.g. "chrome" -> "Google Chrome")
        for cand in candidates:
            for display, launch_id in installed.items():
                disp_cf = display.casefold()
                lid_cf = launch_id.casefold()
                if cand in disp_cf.split() or cand in lid_cf.split("."):
                    return launch_id, display
            for display, launch_id in installed.items():
                if cand in display.casefold() or cand in launch_id.casefold():
                    return launch_id, display

        # 3. Fuzzy match against display names and launch IDs
        by_key: dict[str, tuple[str, str]] = {}
        for display, launch_id in installed.items():
            by_key[display.casefold()] = (launch_id, display)
            by_key[launch_id.casefold()] = (launch_id, display)
        for cand in candidates:
            close = difflib.get_close_matches(cand, by_key.keys(), n=1, cutoff=0.65)
            if close:
                return by_key[close[0]]

    chosen = canonical or raw_norm
    return chosen, chosen


def open_app(
    platform: Platform,
    app_query: str,
    aliases: Mapping[str, str] | None = None,
) -> ActionResult:
    """Resolve and launch an application via `Platform.open_app()`."""
    app_id, _ = resolve_app_id(app_query, platform, aliases)
    if not app_id:
        return ActionResult.fail("Please tell me which app to open.")
    return platform.open_app(app_id)


def close_app(
    platform: Platform,
    app_query: str,
    aliases: Mapping[str, str] | None = None,
) -> ActionResult:
    """Resolve and gracefully close an application via `Platform.close_app()`."""
    app_id, _ = resolve_app_id(app_query, platform, aliases)
    if not app_id:
        return ActionResult.fail("Please tell me which app to close.")
    return platform.close_app(app_id)
