"""Offline-first GitHub Releases update checker and installer launcher.

Design rules (AGENTS.md):
- Offline-first: network failures or missing releases return a clean status
  instead of raising or slowing down startup.
- Security: only `https://` release asset URLs are accepted; when a release
  publishes `SHA256SUMS.txt`, downloads are verified against SHA-256 before
  launching the installer and deleted immediately on mismatch.
- Zero admin rights: Windows updates invoke the per-user Inno Setup installer
  (`PrivilegesRequired=lowest`) which upgrades `%LOCALAPPDATA%\\Programs\\Vela`
  in place while preserving `%APPDATA%\\vela` config/voiceprint and
  `%LOCALAPPDATA%\\vela\\models`.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__

DEFAULT_REPO = "sriram-codezz/vela"
_VERSION_NUMS_RE = re.compile(r"\d+")
_SHA256_LINE_RE = re.compile(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")

JsonFetcher = Callable[[str, float], dict[str, Any]]
TextFetcher = Callable[[str, float], str]
ProgressCallback = Callable[[str, int, int], None]
FileFetcher = Callable[[str, Path, ProgressCallback | None], None]
Spawner = Callable[[Sequence[str]], Any]


@dataclass(frozen=True)
class UpdateInfo:
    """Result of checking GitHub Releases for a newer Vela version."""

    current_version: str
    latest_version: str
    update_available: bool
    release_url: str
    asset_name: str = ""
    download_url: str = ""
    expected_sha256: str | None = None
    notes: str = ""
    error: str = ""


def parse_version(version: str) -> tuple[int, ...]:
    """Parse a version tag like ``v0.2.1`` or ``0.0.1`` into a numeric tuple."""
    cleaned = str(version).strip().lstrip("vV")
    nums = [int(part) for part in _VERSION_NUMS_RE.findall(cleaned)]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    """Return True if ``latest`` is strictly newer than ``current``."""
    a = list(parse_version(latest))
    b = list(parse_version(current))
    width = max(len(a), len(b))
    a.extend([0] * (width - len(a)))
    b.extend([0] * (width - len(b)))
    return tuple(a) > tuple(b)


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse a ``SHA256SUMS.txt`` file into ``{filename: lowercase_hex}``."""
    sums: dict[str, str] = {}
    for line in text.splitlines():
        match = _SHA256_LINE_RE.match(line)
        if not match:
            continue
        digest, raw_name = match.group(1).lower(), match.group(2).strip()
        sums[Path(raw_name).name] = digest
    return sums


def select_release_asset(
    assets: Sequence[Mapping[str, Any]],
    *,
    platform: str | None = None,
) -> tuple[str, str] | None:
    """Pick the best installer asset ``(name, https_url)`` for the current OS."""
    plat = (sys.platform if platform is None else platform).strip().lower()
    candidates: list[tuple[str, str]] = []
    for asset in assets:
        name = str(asset.get("name") or "").strip()
        url = str(asset.get("browser_download_url") or "").strip()
        if not name or not url.lower().startswith("https://"):
            continue
        candidates.append((name, url))

    if plat in ("win32", "windows"):
        # Prefer compact online Setup.exe for in-place updates (preserves existing models),
        # then fall back to offline-full Setup.exe or any .exe installer.
        for pred in (
            lambda n: n.lower().endswith("-setup.exe") and "offline-full" not in n.lower(),
            lambda n: n.lower().endswith(".exe") and "offline-full" not in n.lower(),
            lambda n: n.lower().endswith(".exe"),
        ):
            for name, url in candidates:
                if pred(name):
                    return name, url
        return None

    if plat.startswith("linux"):
        for pred in (
            lambda n: n.lower().endswith(".appimage") and "offline-full" not in n.lower(),
            lambda n: n.lower().endswith(".deb") and "offline-full" not in n.lower(),
            lambda n: n.lower().endswith(".appimage"),
            lambda n: n.lower().endswith(".deb"),
        ):
            for name, url in candidates:
                if pred(name):
                    return name, url
        return None

    return None


def _default_fetch_json(url: str, timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"vela-updater/{__version__}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Unexpected release payload")
    return data


def _default_fetch_text(url: str, timeout: float) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": f"vela-updater/{__version__}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _default_download(url: str, dest: Path, progress: ProgressCallback | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": f"vela-updater/{__version__}"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(part, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while chunk := resp.read(1024 * 256):
            out.write(chunk)
            done += len(chunk)
            if progress:
                progress(dest.name, done, total)
    part.replace(dest)


def check_for_update(
    *,
    current_version: str = __version__,
    repo: str = DEFAULT_REPO,
    platform: str | None = None,
    timeout: float = 5.0,
    fetch_json: JsonFetcher = _default_fetch_json,
    fetch_text: TextFetcher = _default_fetch_text,
) -> UpdateInfo:
    """Check GitHub Releases for a newer Vela version without ever raising."""
    releases_page = f"https://github.com/{repo}/releases"
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    try:
        release = fetch_json(api_url, timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return UpdateInfo(
                current_version=current_version,
                latest_version=current_version,
                update_available=False,
                release_url=releases_page,
                error="No releases published yet.",
            )
        return UpdateInfo(
            current_version=current_version,
            latest_version=current_version,
            update_available=False,
            release_url=releases_page,
            error=f"Update check failed (HTTP {exc.code}).",
        )
    except (OSError, ValueError, json.JSONDecodeError, urllib.error.URLError):
        return UpdateInfo(
            current_version=current_version,
            latest_version=current_version,
            update_available=False,
            release_url=releases_page,
            error="Could not reach GitHub Releases (offline or network unavailable).",
        )

    tag = str(release.get("tag_name") or "").strip()
    latest = tag.lstrip("vV") or current_version
    release_url = str(release.get("html_url") or releases_page).strip()
    notes = str(release.get("body") or "").strip()
    assets = release.get("assets") or []
    if not isinstance(assets, list):
        assets = []

    picked = select_release_asset(assets, platform=platform)
    asset_name, download_url = picked if picked is not None else ("", "")

    expected_sha256: str | None = None
    if asset_name:
        for asset in assets:
            if not isinstance(asset, Mapping):
                continue
            name = str(asset.get("name") or "").strip().lower()
            sums_url = str(asset.get("browser_download_url") or "").strip()
            if name in ("sha256sums.txt", "sha256sums") and sums_url.lower().startswith("https://"):
                try:
                    sums = parse_sha256sums(fetch_text(sums_url, timeout))
                    expected_sha256 = sums.get(asset_name)
                except (OSError, ValueError, urllib.error.URLError):
                    expected_sha256 = None
                break

    return UpdateInfo(
        current_version=current_version,
        latest_version=latest,
        update_available=is_newer_version(latest, current_version),
        release_url=release_url,
        asset_name=asset_name,
        download_url=download_url,
        expected_sha256=expected_sha256,
        notes=notes,
    )


def sha256_file(path: Path) -> str:
    """Compute the lowercase hex SHA-256 digest of ``path``."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 256):
            h.update(chunk)
    return h.hexdigest()


def download_and_verify_update(
    info: UpdateInfo,
    *,
    dest_dir: Path | None = None,
    fetcher: FileFetcher = _default_download,
    progress: ProgressCallback | None = None,
) -> Path:
    """Download the installer for ``info`` and verify SHA-256 if provided."""
    if not info.download_url or not info.download_url.lower().startswith("https://"):
        raise ValueError("No HTTPS installer download URL available for this release.")
    safe_name = Path(info.asset_name or "Vela-Setup.exe").name
    target_dir = (
        Path(dest_dir) if dest_dir is not None else Path(tempfile.gettempdir()) / "vela-update"
    )
    dest = target_dir / safe_name
    fetcher(info.download_url, dest, progress)

    if info.expected_sha256:
        actual = sha256_file(dest)
        if actual.lower() != info.expected_sha256.lower():
            dest.unlink(missing_ok=True)
            raise ValueError(
                f"SHA-256 verification failed for {safe_name}: "
                f"expected {info.expected_sha256}, got {actual}"
            )
    return dest


def launch_update_installer(
    installer_path: Path,
    *,
    platform: str | None = None,
    silent: bool = False,
    spawner: Spawner | None = None,
) -> tuple[bool, str]:
    """Launch a downloaded Vela installer cleanly for an in-place upgrade."""
    path = Path(installer_path)
    if not path.is_file():
        return False, f"Installer not found: {path}"

    plat = (sys.platform if platform is None else platform).strip().lower()
    if plat in ("win32", "windows"):
        cmd = [str(path)]
        if silent:
            cmd.extend(["/SILENT", "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"])
        try:
            if spawner is not None:
                spawner(cmd)
            else:
                flags = getattr(subprocess, "DETACHED_PROCESS", 0)
                subprocess.Popen(  # noqa: S603
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                    close_fds=True,
                )
            return True, f"Launched Windows updater: {path.name}"
        except OSError as exc:
            return False, f"Could not launch updater: {exc}"

    if path.suffix.lower() == ".deb":
        return True, f"Downloaded update to {path}. Install with: sudo apt install '{path}'"
    return True, f"Downloaded update to {path}."
