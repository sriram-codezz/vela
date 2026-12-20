"""File & folder skill: open known folders, find files, and move files to Trash.

Hard rules:
- Calls ONLY `Platform.known_folders()`, `Platform.open_path()`, and
  `Platform.move_to_trash()`.
- NEVER permanently deletes or unlinks files directly.
- Trashing a file is ALWAYS `RiskLevel.RISKY` (enforced by router + SafetyGate).
"""

from __future__ import annotations

import difflib
import os
import re
from collections.abc import Mapping
from pathlib import Path

from vela.lang import DEFAULT_LANGUAGES, load_aliases
from vela.platform.base import ActionResult, Platform

_FOLDER_SUFFIX_RE = re.compile(r"\b(?:folder|directory|dir)\b$", re.IGNORECASE)
_SEP_RE = re.compile(r"[\s_\-.]+")

# Prioritized order when searching across user folders (most common first).
_SEARCH_ORDER = ("downloads", "documents", "desktop", "pictures", "music", "videos", "home")
_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", ".cache"})


def _normalize_folder(text: str) -> str:
    cleaned = " ".join(text.strip().strip(".,!?\"'").casefold().split())
    cleaned = _FOLDER_SUFFIX_RE.sub("", cleaned).strip()
    return cleaned


def _normalize_filename(text: str) -> str:
    return _SEP_RE.sub(" ", text.strip().casefold()).strip()


def resolve_folder(
    folder_query: str,
    platform: Platform,
    folder_aliases: Mapping[str, str] | None = None,
) -> tuple[str | None, Path | None]:
    """Resolve a spoken folder name (English/Tanglish/Tamil) to `(key, Path)`."""
    raw_norm = _normalize_folder(folder_query)
    if not raw_norm:
        return None, None

    alias_map: Mapping[str, str]
    if folder_aliases is None:
        alias_map = load_aliases(DEFAULT_LANGUAGES).folders
    else:
        alias_map = {k.casefold(): v.casefold() for k, v in folder_aliases.items()}

    canonical = alias_map.get(raw_norm)
    if canonical is None and alias_map:
        close = difflib.get_close_matches(raw_norm, alias_map.keys(), n=1, cutoff=0.78)
        if close:
            canonical = alias_map[close[0]]

    known = {k.casefold(): v for k, v in platform.known_folders().items()}
    for cand in (canonical, raw_norm):
        if cand and cand in known:
            return cand, known[cand]

    if known:
        close = difflib.get_close_matches(canonical or raw_norm, known.keys(), n=1, cutoff=0.7)
        if close:
            key = close[0]
            return key, known[key]

    return None, None


def open_folder(
    platform: Platform,
    folder_query: str,
    folder_aliases: Mapping[str, str] | None = None,
) -> ActionResult:
    """Open a known user folder via `Platform.open_path()`."""
    key, path = resolve_folder(folder_query, platform, folder_aliases)
    if path is None or key is None:
        return ActionResult.fail(f"I couldn't find a folder called {folder_query}.")
    return platform.open_path(path)


def _iter_files_bounded(root: Path, max_depth: int) -> list[Path]:
    """Walk `root` up to `max_depth` levels without following symlinks or hidden trees."""
    if not root.is_dir():
        return []
    found: list[Path] = []
    root_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        depth = len(current.parts) - root_depth
        # Prune hidden and build/cache directories in place.
        dirnames[:] = [
            d for d in sorted(dirnames) if not d.startswith(".") and d.casefold() not in _SKIP_DIRS
        ]
        if depth >= max_depth:
            dirnames[:] = []
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            found.append(current / fname)
    return found


def _score_match(query_norm: str, query_tokens: list[str], path: Path) -> float:
    stem_norm = _normalize_filename(path.stem)
    name_norm = _normalize_filename(path.name)

    if query_norm == name_norm or query_norm == stem_norm:
        return 1.0
    if query_norm in stem_norm or query_norm in name_norm:
        return 0.92
    if query_tokens and all(tok in name_norm for tok in query_tokens):
        return 0.85

    ratio = max(
        difflib.SequenceMatcher(None, query_norm, stem_norm).ratio(),
        difflib.SequenceMatcher(None, query_norm, name_norm).ratio(),
    )
    return ratio


def find_files(
    platform: Platform,
    query: str,
    *,
    folder_query: str | None = None,
    folder_aliases: Mapping[str, str] | None = None,
    max_depth: int = 3,
    max_results: int = 10,
) -> list[Path]:
    """Find files matching `query` inside known folders (ranked best match first)."""
    query_norm = _normalize_filename(query)
    if not query_norm:
        return []
    query_tokens = [t for t in query_norm.split() if t]

    roots: list[Path] = []
    if folder_query:
        _, folder_path = resolve_folder(folder_query, platform, folder_aliases)
        if folder_path is not None:
            roots.append(folder_path)
    else:
        known = {k.casefold(): v for k, v in platform.known_folders().items()}
        seen_roots: set[Path] = set()
        for key in _SEARCH_ORDER:
            p = known.get(key)
            if p is not None and p not in seen_roots:
                roots.append(p)
                seen_roots.add(p)
        for p in known.values():
            if p not in seen_roots:
                roots.append(p)
                seen_roots.add(p)

    scored: list[tuple[float, Path]] = []
    seen_paths: set[Path] = set()
    for root in roots:
        for file_path in _iter_files_bounded(root, max_depth=max_depth):
            if file_path in seen_paths:
                continue
            seen_paths.add(file_path)
            score = _score_match(query_norm, query_tokens, file_path)
            if score >= 0.65:
                scored.append((score, file_path))

    scored.sort(key=lambda item: (-item[0], len(item[1].name), str(item[1])))
    return [path for _, path in scored[:max_results]]


def find_file_action(
    platform: Platform,
    query: str,
    *,
    folder_query: str | None = None,
    folder_aliases: Mapping[str, str] | None = None,
) -> ActionResult:
    """Search known folders for `query` and report the best match in English."""
    matches = find_files(
        platform,
        query,
        folder_query=folder_query,
        folder_aliases=folder_aliases,
    )
    if not matches:
        return ActionResult.fail(f"I couldn't find any file matching {query}.")
    top = matches[0]
    if len(matches) == 1:
        msg = f"Found {top.name} in {top.parent.name}."
    else:
        msg = f"Found {len(matches)} matches. Top match is {top.name} in {top.parent.name}."
    return ActionResult.success(msg, path=str(top), matches=[str(p) for p in matches])


def trash_file(
    platform: Platform,
    query_or_path: str | Path,
    *,
    folder_query: str | None = None,
    folder_aliases: Mapping[str, str] | None = None,
) -> ActionResult:
    """Move a matched file to Trash using `Platform.move_to_trash()` ONLY.

    Never unlinks or permanently removes files.
    """
    target: Path | None = None
    if isinstance(query_or_path, Path):
        target = query_or_path
    else:
        candidate = Path(query_or_path)
        if candidate.is_absolute() and candidate.exists():
            target = candidate
        else:
            matches = find_files(
                platform,
                query_or_path,
                folder_query=folder_query,
                folder_aliases=folder_aliases,
            )
            if matches:
                target = matches[0]

    if target is None:
        return ActionResult.fail(f"I couldn't find a file matching {query_or_path} to trash.")
    return platform.move_to_trash(target)
