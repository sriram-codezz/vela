"""WindowsPlatform unit tests. All external calls are faked; nothing real is executed."""

from __future__ import annotations

import subprocess
import sys

import pytest

from vela.platform.windows import (
    WindowsPlatform,
    _default_runner,
    _default_spawner,
    _ok,
)

pytestmark = [
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tests"),
]


class Recorder:
    def __init__(self, responses: dict[tuple[str, ...], tuple[str, int]] | None = None):
        self.calls: list[list[str]] = []
        self.spawned: list[list[str]] = []
        self.responses = responses or {}

    def run(self, args, timeout):
        cmd = list(args)
        self.calls.append(cmd)
        out, code = self.responses.get(tuple(cmd[:2]), ("", 0))
        return subprocess.CompletedProcess(cmd, code, stdout=out, stderr="")

    def spawn(self, args):
        self.spawned.append(list(args))
        return True


def make(responses=None, which=lambda name: f"C:\\Windows\\System32\\{name}.exe"):
    rec = Recorder(responses)
    plat = WindowsPlatform(runner=rec.run, spawner=rec.spawn, which=which)
    return plat, rec


def test_constructor_injects_runner_spawner_and_which():
    plat, rec = make()
    assert plat._run == rec.run
    assert plat._spawn == rec.spawn
    assert plat._which("notepad") == "C:\\Windows\\System32\\notepad.exe"


def test_default_runner_uses_create_no_window(monkeypatch):
    seen = {}

    def fake_run(args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(args, 0, stdout="hi", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    cp = _default_runner(["echo", "hi"], 2.0)
    assert _ok(cp)
    assert seen["args"] == ["echo", "hi"]
    assert seen["kwargs"]["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert seen["kwargs"]["timeout"] == 2.0


def test_default_runner_handles_missing_binary_and_timeout(monkeypatch):
    def raise_missing(*args, **kwargs):
        raise FileNotFoundError("no such binary")

    monkeypatch.setattr(subprocess, "run", raise_missing)
    assert _default_runner(["nonexistent"], 1.0) is None

    def raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=["slow"], timeout=1.0)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    assert _default_runner(["slow"], 1.0) is None


def test_default_spawner_uses_create_no_window_and_detaches(monkeypatch):
    seen = {}

    def fake_popen(args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    assert _default_spawner(["notepad.exe"]) is True
    assert seen["args"] == ["notepad.exe"]
    assert seen["kwargs"]["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert seen["kwargs"]["creationflags"] & subprocess.CREATE_NEW_PROCESS_GROUP
    assert seen["kwargs"]["stdin"] is subprocess.DEVNULL
    assert seen["kwargs"]["stdout"] is subprocess.DEVNULL
    assert seen["kwargs"]["stderr"] is subprocess.DEVNULL


def test_default_spawner_handles_errors(monkeypatch):
    def raise_perm(*args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(subprocess, "Popen", raise_perm)
    assert _default_spawner(["blocked.exe"]) is False


@pytest.mark.live
def test_live_default_runner_executes_hidden_python():
    cp = _default_runner([sys.executable, "-c", "print('vela-ok')"], 5.0)
    assert _ok(cp)
    assert cp is not None and cp.stdout.strip() == "vela-ok"
