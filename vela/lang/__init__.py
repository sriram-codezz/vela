"""Pluggable language packs: one folder per language code (decision Q7).

Each language pack lives in ``vela/lang/<code>/`` and provides ``aliases.json``
containing app aliases, known-folder aliases, and confirmation keywords.
Additional languages can be added simply by creating a new folder with an
``aliases.json`` file.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Any

DEFAULT_LANGUAGES: tuple[str, ...] = ("en", "ta")


@dataclass(frozen=True)
class AliasCatalog:
    """Merged alias mappings loaded from one or more language packs."""

    apps: dict[str, str] = field(default_factory=dict)
    folders: dict[str, str] = field(default_factory=dict)
    confirm_yes: frozenset[str] = field(default_factory=frozenset)
    confirm_no: frozenset[str] = field(default_factory=frozenset)


def _norm_key(text: str) -> str:
    return " ".join(text.strip().casefold().split())


def discover_languages() -> tuple[str, ...]:
    """Return sorted language pack codes found under ``vela/lang/``."""
    base = Path(__file__).parent
    codes = [
        entry.name
        for entry in base.iterdir()
        if entry.is_dir() and (entry / "aliases.json").is_file()
    ]
    return tuple(sorted(codes))


@lru_cache(maxsize=16)
def load_language_pack(lang_code: str) -> dict[str, Any]:
    """Load ``aliases.json`` for ``lang_code`` via ``importlib.resources``."""
    code = lang_code.strip().lower()
    if not code or "/" in code or "\\" in code or ".." in code:
        raise ValueError(f"Invalid language pack code: {lang_code!r}")

    pack_file = resources.files("vela.lang").joinpath(code, "aliases.json")
    if pack_file.is_file():
        return json.loads(pack_file.read_text(encoding="utf-8"))

    fallback = Path(__file__).parent / code / "aliases.json"
    if fallback.is_file():
        return json.loads(fallback.read_text(encoding="utf-8"))

    raise FileNotFoundError(f"Language pack not found: {code}")


def load_aliases(
    languages: Sequence[str] = DEFAULT_LANGUAGES,
    *,
    extra_app_aliases: Mapping[str, str] | None = None,
    extra_folder_aliases: Mapping[str, str] | None = None,
) -> AliasCatalog:
    """Merge aliases from the requested language packs plus optional user overrides."""
    apps: dict[str, str] = {}
    folders: dict[str, str] = {}
    yes_words: set[str] = set()
    no_words: set[str] = set()

    for code in languages:
        pack = load_language_pack(code)
        for spoken, canonical in pack.get("apps", {}).items():
            apps[_norm_key(spoken)] = canonical.strip().lower()
        for spoken, canonical in pack.get("folders", {}).items():
            folders[_norm_key(spoken)] = canonical.strip().lower()
        confirmations = pack.get("confirmations", {})
        for word in confirmations.get("yes", []):
            yes_words.add(_norm_key(word))
        for word in confirmations.get("no", []):
            no_words.add(_norm_key(word))

    if extra_app_aliases:
        for spoken, canonical in extra_app_aliases.items():
            apps[_norm_key(spoken)] = canonical.strip().lower()
    if extra_folder_aliases:
        for spoken, canonical in extra_folder_aliases.items():
            folders[_norm_key(spoken)] = canonical.strip().lower()

    return AliasCatalog(
        apps=apps,
        folders=folders,
        confirm_yes=frozenset(yes_words),
        confirm_no=frozenset(no_words),
    )
