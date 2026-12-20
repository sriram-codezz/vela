"""Offline unit tests for the GitHub Releases update checker and updater."""

from __future__ import annotations

import hashlib
import urllib.error
from pathlib import Path

import pytest

import vela.__main__ as cli_mod
from vela.update import (
    UpdateInfo,
    check_for_update,
    download_and_verify_update,
    is_newer_version,
    launch_update_installer,
    parse_sha256sums,
    parse_version,
    select_release_asset,
)


def test_parse_and_compare_versions():
    assert parse_version("0.0.1") == (0, 0, 1)
    assert parse_version("v0.2.0") == (0, 2, 0)
    assert is_newer_version("v0.1.0", "0.0.1") is True
    assert is_newer_version("0.0.2", "0.0.1") is True
    assert is_newer_version("0.0.1", "0.0.1") is False
    assert is_newer_version("0.0.1", "0.1.0") is False
    assert is_newer_version("1.0", "0.9.9") is True


def test_select_release_asset_picks_right_installer_per_platform():
    assets = [
        {
            "name": "Vela-0.2.0-offline-full-Setup.exe",
            "browser_download_url": "https://github.com/sriram-codezz/vela/releases/download/v0.2.0/Vela-0.2.0-offline-full-Setup.exe",
        },
        {
            "name": "Vela-0.2.0-Setup.exe",
            "browser_download_url": "https://github.com/sriram-codezz/vela/releases/download/v0.2.0/Vela-0.2.0-Setup.exe",
        },
        {
            "name": "vela_0.2.0_amd64.deb",
            "browser_download_url": "https://github.com/sriram-codezz/vela/releases/download/v0.2.0/vela_0.2.0_amd64.deb",
        },
        {
            "name": "Vela-0.2.0-x86_64.AppImage",
            "browser_download_url": "https://github.com/sriram-codezz/vela/releases/download/v0.2.0/Vela-0.2.0-x86_64.AppImage",
        },
        {
            "name": "bad-http.exe",
            "browser_download_url": "http://insecure.example/bad.exe",
        },
    ]

    win_pick = select_release_asset(assets, platform="win32")
    assert win_pick is not None and win_pick[0] == "Vela-0.2.0-Setup.exe"

    lin_pick = select_release_asset(assets, platform="linux")
    assert lin_pick is not None and lin_pick[0] == "Vela-0.2.0-x86_64.AppImage"

    # Rejects non-HTTPS download URLs
    assert (
        select_release_asset(
            [{"name": "Vela-0.2.0-Setup.exe", "browser_download_url": "http://evil/a.exe"}],
            platform="win32",
        )
        is None
    )


def test_parse_sha256sums():
    h1 = "a" * 64
    h2 = "B" * 64
    parsed = parse_sha256sums(f"{h1}  Vela-0.2.0-Setup.exe\n{h2} *dir/vela_0.2.0_amd64.deb\n")
    assert parsed == {
        "Vela-0.2.0-Setup.exe": h1,
        "vela_0.2.0_amd64.deb": "b" * 64,
    }


def test_check_for_update_detects_release_and_sha256():
    digest = "c" * 64
    payload = {
        "tag_name": "v0.2.0",
        "html_url": "https://github.com/sriram-codezz/vela/releases/tag/v0.2.0",
        "body": "Phase 5 release",
        "assets": [
            {
                "name": "Vela-0.2.0-Setup.exe",
                "browser_download_url": "https://github.com/sriram-codezz/vela/releases/download/v0.2.0/Vela-0.2.0-Setup.exe",
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://github.com/sriram-codezz/vela/releases/download/v0.2.0/SHA256SUMS.txt",
            },
        ],
    }

    info = check_for_update(
        current_version="0.0.1",
        platform="win32",
        fetch_json=lambda _u, _t: payload,
        fetch_text=lambda _u, _t: f"{digest}  Vela-0.2.0-Setup.exe\n",
    )
    assert info.update_available is True
    assert info.latest_version == "0.2.0"
    assert info.asset_name == "Vela-0.2.0-Setup.exe"
    assert info.expected_sha256 == digest
    assert info.error == ""


def test_check_for_update_handles_offline_and_no_releases():
    def raise_offline(_url, _timeout):
        raise OSError("network unreachable")

    info_off = check_for_update(current_version="0.0.1", fetch_json=raise_offline)
    assert info_off.update_available is False
    assert "offline" in info_off.error.lower()

    def raise_404(url, _timeout):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    info_404 = check_for_update(current_version="0.0.1", fetch_json=raise_404)
    assert info_404.update_available is False
    assert "No releases published yet" in info_404.error


def test_download_and_verify_update_checks_sha256(tmp_path: Path):
    data = b"fake-vela-setup-installer-bytes"
    good_sha = hashlib.sha256(data).hexdigest()

    def fake_fetch(_url: str, dest: Path, _progress) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)

    good_info = UpdateInfo(
        current_version="0.0.1",
        latest_version="0.2.0",
        update_available=True,
        release_url="https://github.com/sriram-codezz/vela/releases/tag/v0.2.0",
        asset_name="Vela-0.2.0-Setup.exe",
        download_url="https://github.com/sriram-codezz/vela/releases/download/v0.2.0/Vela-0.2.0-Setup.exe",
        expected_sha256=good_sha,
    )
    out = download_and_verify_update(good_info, dest_dir=tmp_path, fetcher=fake_fetch)
    assert out.is_file()
    assert out.read_bytes() == data

    # Tampered SHA-256 deletes file and raises ValueError
    bad_info = UpdateInfo(
        current_version="0.0.1",
        latest_version="0.2.0",
        update_available=True,
        release_url="https://github.com/sriram-codezz/vela/releases/tag/v0.2.0",
        asset_name="Vela-0.2.0-bad.exe",
        download_url="https://github.com/sriram-codezz/vela/releases/download/v0.2.0/Vela-0.2.0-bad.exe",
        expected_sha256="0" * 64,
    )
    with pytest.raises(ValueError, match="SHA-256 verification failed"):
        download_and_verify_update(bad_info, dest_dir=tmp_path, fetcher=fake_fetch)
    assert not (tmp_path / "Vela-0.2.0-bad.exe").exists()


def test_launch_update_installer_windows_faked(tmp_path: Path):
    installer = tmp_path / "Vela-0.2.0-Setup.exe"
    installer.write_bytes(b"MZ")
    spawned: list[list[str]] = []

    ok, _msg = launch_update_installer(
        installer, platform="win32", silent=True, spawner=lambda cmd: spawned.append(list(cmd))
    )
    assert ok is True
    assert spawned == [[str(installer), "/SILENT", "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"]]


def test_cli_update_check(monkeypatch, capsys):
    fake_info = UpdateInfo(
        current_version="0.0.1",
        latest_version="0.0.1",
        update_available=False,
        release_url="https://github.com/sriram-codezz/vela/releases",
    )
    monkeypatch.setattr("vela.update.check_for_update", lambda: fake_info)
    assert cli_mod.main(["update"]) == 0
    assert "up to date" in capsys.readouterr().out.lower()
