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


class FakeAudioEndpoint:
    def __init__(self, scalar: float = 0.5, muted: int = 0, fail: bool = False):
        self.scalar = scalar
        self.muted = muted
        self.fail = fail
        self.calls: list[tuple[str, object]] = []

    def GetMasterVolumeLevelScalar(self) -> float:
        if self.fail:
            raise OSError("COM error")
        return self.scalar

    def SetMasterVolumeLevelScalar(self, value: float, context) -> None:
        if self.fail:
            raise OSError("COM error")
        self.calls.append(("set_volume", value))
        self.scalar = value

    def SetMute(self, muted: int, context) -> None:
        if self.fail:
            raise OSError("COM error")
        self.calls.append(("set_mute", muted))
        self.muted = muted


def make(
    responses=None,
    which=lambda name: f"C:\\Windows\\System32\\{name}.exe",
    audio: FakeAudioEndpoint | None = None,
):
    rec = Recorder(responses)
    ep = audio if audio is not None else FakeAudioEndpoint()
    plat = WindowsPlatform(
        runner=rec.run,
        spawner=rec.spawn,
        which=which,
        audio_endpoint=lambda: ep,
    )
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


def test_get_volume_reads_and_rounds_scalar():
    ep = FakeAudioEndpoint(scalar=0.446)
    plat, _ = make(audio=ep)
    assert plat.get_volume() == 45


def test_get_volume_returns_none_when_unavailable_or_error():
    plat_missing = WindowsPlatform(audio_endpoint=lambda: None)
    assert plat_missing.get_volume() is None

    plat_err, _ = make(audio=FakeAudioEndpoint(fail=True))
    assert plat_err.get_volume() is None


def test_set_volume_clamps_and_sets_scalar():
    ep = FakeAudioEndpoint()
    plat, _ = make(audio=ep)

    res_hi = plat.set_volume(150)
    assert res_hi.ok
    assert res_hi.data == {"volume": 100}
    assert ep.scalar == pytest.approx(1.0)

    res_lo = plat.set_volume(-10)
    assert res_lo.ok
    assert res_lo.data == {"volume": 0}
    assert ep.scalar == pytest.approx(0.0)

    res_mid = plat.set_volume(35)
    assert res_mid.ok
    assert res_mid.message == "Volume 35 percent"
    assert ep.scalar == pytest.approx(0.35)


def test_set_volume_fails_gracefully_without_endpoint():
    plat_missing = WindowsPlatform(audio_endpoint=lambda: None)
    assert not plat_missing.set_volume(50).ok

    plat_err, _ = make(audio=FakeAudioEndpoint(fail=True))
    assert not plat_err.set_volume(50).ok


def test_set_mute_toggles_and_handles_errors():
    ep = FakeAudioEndpoint(muted=0)
    plat, _ = make(audio=ep)

    r1 = plat.set_mute(True)
    assert r1.ok and r1.message == "Muted"
    assert ep.muted == 1

    r2 = plat.set_mute(False)
    assert r2.ok and r2.message == "Unmuted"
    assert ep.muted == 0

    plat_missing = WindowsPlatform(audio_endpoint=lambda: None)
    assert not plat_missing.set_mute(True).ok

    plat_err, _ = make(audio=FakeAudioEndpoint(fail=True))
    assert not plat_err.set_mute(True).ok


@pytest.mark.live
def test_live_default_runner_executes_hidden_python():
    cp = _default_runner([sys.executable, "-c", "print('vela-ok')"], 5.0)
    assert _ok(cp)
    assert cp is not None and cp.stdout.strip() == "vela-ok"


@pytest.mark.live
def test_live_get_volume_reads_master_volume():
    vol = WindowsPlatform().get_volume()
    assert vol is None or (0 <= vol <= 100)
