"""Pure-Python offline unit tests for Phase 4 UI IPC bridge, config writer, and service hooks.

Must pass completely offline and WITHOUT PySide6 installed in CI.
"""

from __future__ import annotations

import builtins
import ctypes
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from vela import __main__ as cli_mod
from vela.audio.vad import VAD_FRAME_SAMPLES
from vela.brain.router import CommandRouter
from vela.config import load_config
from vela.platform.fake import FakePlatform
from vela.safety import SafetyGate
from vela.service.ipc import IpcServer
from vela.service.loop import VoiceService
from vela.service.state import AssistantState, ServiceEvent
from vela.speech.stt import TranscriptPair
from vela.ui import app as ui_app
from vela.ui.app import (
    PYSIDE6_INSTALL_HINT,
    XCB_CURSOR_INSTALL_HINT,
    _needs_linux_xcb_cursor_check,
    is_xcb_cursor_available,
    run_ui,
)
from vela.ui.ipc_bridge import (
    ServiceConnectionWorker,
    UiUpdate,
    parse_ipc_message,
    ui_signal_actions,
)
from vela.ui.settings import is_forbidden_config_key, save_user_config_overrides


class FakeWake:
    def __init__(self, scores: list[float] | None = None) -> None:
        self._scores = list(scores or [])
        self.reset_count = 0

    def feed(self, pcm_float32: np.ndarray) -> float:  # noqa: ARG002
        return self._scores.pop(0) if self._scores else 0.0

    def reset(self) -> None:
        self.reset_count += 1


class FakeVad:
    def __init__(self, probs: list[float] | None = None) -> None:
        self._probs = list(probs or [])

    def probability(self, frame_512: np.ndarray) -> float:  # noqa: ARG002
        return self._probs.pop(0) if self._probs else 0.0

    def reset(self) -> None:
        pass


class FakeStt:
    def __init__(self, pair: TranscriptPair) -> None:
        self._pair = pair
        self.loaded = False

    @property
    def is_loaded(self) -> bool:
        return self.loaded

    @property
    def last_used_at(self) -> float:
        return 0.0

    def preload_async(self) -> None:
        self.loaded = True

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> TranscriptPair:  # noqa: ARG002
        self.loaded = True
        return self._pair

    def unload(self) -> None:
        self.loaded = False


class FakeTts:
    def __init__(self) -> None:
        self.loaded = False
        self.spoken: list[str] = []

    @property
    def is_loaded(self) -> bool:
        return self.loaded

    @property
    def last_used_at(self) -> float:
        return 0.0

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        self.loaded = True
        self.spoken.append(text)
        return np.ones(160, dtype=np.float32) * 0.1, 22050

    def unload(self) -> None:
        self.loaded = False


class FakeSpeaker:
    @property
    def is_loaded(self) -> bool:
        return False

    @property
    def last_used_at(self) -> float:
        return 0.0

    def extract_embedding(self, audio: np.ndarray, sample_rate: int = 16000) -> np.ndarray:  # noqa: ARG002
        return np.ones(8, dtype=np.float32)

    def enroll(self, samples: list[np.ndarray], sample_rate: int = 16000) -> np.ndarray:  # noqa: ARG002
        return np.ones(8, dtype=np.float32)

    def verify(
        self,
        audio: np.ndarray,  # noqa: ARG002
        reference_embedding: np.ndarray,  # noqa: ARG002
        threshold: float = 0.65,  # noqa: ARG002
        sample_rate: int = 16000,  # noqa: ARG002
    ) -> tuple[bool, float]:
        return True, 0.95

    def unload(self) -> None:
        pass


def _frame(val: float = 0.0) -> np.ndarray:
    return np.full(VAD_FRAME_SAMPLES, val, dtype=np.float32)


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


# ---------------------------------------------------------------------------
# parse_ipc_message tests
# ---------------------------------------------------------------------------


def test_parse_ipc_message_all_event_types():
    # state (normal + follow_up + confirming prompt)
    st_listen = parse_ipc_message(
        {"type": "state", "state": "listening", "payload": {"follow_up": True}}
    )
    assert st_listen.kind == "state"
    assert st_listen.state == AssistantState.LISTENING
    assert st_listen.follow_up is True
    assert st_listen.confirmation_prompt == ""

    st_confirm = parse_ipc_message(
        {
            "type": "state",
            "state": "confirming",
            "payload": {"intent": "system.power", "prompt": "Say yes to restart."},
        }
    )
    assert st_confirm.kind == "state"
    assert st_confirm.state == AssistantState.CONFIRMING
    assert st_confirm.confirmation_prompt == "Say yes to restart."

    # audio_level (normal + clamping + NaN)
    lvl = parse_ipc_message(
        {"type": "audio_level", "state": "listening", "payload": {"level": 0.42}}
    )
    assert lvl.kind == "audio_level"
    assert lvl.state == AssistantState.LISTENING
    assert lvl.audio_level == pytest.approx(0.42)

    lvl_hi = parse_ipc_message(
        {"type": "audio_level", "state": "speaking", "payload": {"level": 4.2}}
    )
    assert lvl_hi.audio_level == pytest.approx(1.0)

    lvl_lo = parse_ipc_message(
        {"type": "audio_level", "state": "listening", "payload": {"level": -0.5}}
    )
    assert lvl_lo.audio_level == pytest.approx(0.0)

    lvl_nan = parse_ipc_message(
        {"type": "audio_level", "state": "listening", "payload": {"level": float("nan")}}
    )
    assert lvl_nan.audio_level == pytest.approx(0.0)

    # transcript (populated + empty)
    tr = parse_ipc_message(
        {
            "type": "transcript",
            "state": "thinking",
            "payload": {"en": "Open Firefox", "ta": "பயர்பாக்ஸ் ஓபன் பண்ணு", "latency_s": 0.31},
        }
    )
    assert tr.kind == "transcript"
    assert tr.state == AssistantState.THINKING
    assert tr.transcript_en == "Open Firefox"
    assert tr.transcript_ta == "பயர்பாக்ஸ் ஓபன் பண்ணு"
    assert tr.transcript_empty is False

    tr_empty = parse_ipc_message(
        {"type": "transcript", "state": "listening", "payload": {"en": "", "ta": "", "empty": True}}
    )
    assert tr_empty.kind == "transcript"
    assert tr_empty.transcript_empty is True

    # reply
    rep = parse_ipc_message(
        {"type": "reply", "state": "speaking", "payload": {"text": "Opening Firefox."}}
    )
    assert rep.kind == "reply"
    assert rep.state == AssistantState.SPEAKING
    assert rep.reply_text == "Opening Firefox."

    # error (service payload & raw auth error)
    err = parse_ipc_message(
        {"type": "error", "state": "speaking", "payload": {"message": "Audio device busy"}}
    )
    assert err.kind == "error"
    assert err.error_message == "Audio device busy"

    auth_err = parse_ipc_message({"type": "error", "error": "unauthorized"})
    assert auth_err.kind == "error"
    assert auth_err.error_message == "unauthorized"

    # warning (e.g. muted mic while idle) routes to error_received on UI
    warn = parse_ipc_message(
        {
            "type": "warning",
            "state": "idle",
            "payload": {
                "code": "mic_muted",
                "message": (
                    "Your microphone appears muted. Unmute it so Vela can hear 'Hey Jarvis'."
                ),
            },
        }
    )
    assert warn.kind == "warning"
    assert warn.state == AssistantState.IDLE
    assert "muted" in warn.error_message
    assert ui_signal_actions(warn) == [("error_received", (warn.error_message,))]

    # unknown / malformed
    unk = parse_ipc_message({"type": "mystery", "state": "bogus"})
    assert unk.kind == "unknown"
    assert unk.state is None


def test_confirming_reply_routes_to_confirmation_requested_not_reply_received():
    # Speaking reply routes normally to reply_received.
    speaking_reply = parse_ipc_message(
        {"type": "reply", "state": "speaking", "payload": {"text": "Opening Firefox."}}
    )
    assert ui_signal_actions(speaking_reply) == [("reply_received", ("Opening Firefox.",))]

    # Confirming reply (emitted by _speak(..., set_speaking_state=False) right after
    # entering CONFIRMING) must route to confirmation_requested so it never clobbers
    # overlay.set_confirmation().
    confirming_reply = parse_ipc_message(
        {
            "type": "reply",
            "state": "confirming",
            "payload": {"text": "Say yes to restart the computer."},
        }
    )
    actions = ui_signal_actions(confirming_reply)
    assert actions == [("confirmation_requested", ("Say yes to restart the computer.",))]
    assert all(sig != "reply_received" for sig, _ in actions)

    # End-to-end check on real VoiceService events entering CONFIRMING:
    plat = FakePlatform()
    events: list[ServiceEvent] = []
    svc = VoiceService(
        platform=plat,
        wake=FakeWake([]),
        vad=FakeVad([]),
        stt=FakeStt(TranscriptPair(ta="", en="restart the computer")),
        tts=FakeTts(),
        play_audio=lambda w, s: None,
        router=CommandRouter(plat, languages=("ta", "en")),
        safety=SafetyGate(plat, languages=("ta", "en")),
        speaker=FakeSpeaker(),
        owner_voiceprint=np.ones(8, dtype=np.float32),
        on_event=events.append,
    )
    assert svc.trigger_wake()
    svc.process_audio(_frame(0.1))
    assert svc.state == AssistantState.CONFIRMING

    emitted_signals = [
        sig
        for ev in events
        for sig, _ in ui_signal_actions(
            parse_ipc_message({"type": ev.type, "state": ev.state.value, "payload": ev.payload})
        )
    ]
    assert "confirmation_requested" in emitted_signals
    assert "reply_received" not in emitted_signals


# ---------------------------------------------------------------------------
# ServiceConnectionWorker reconnect & command tests
# ---------------------------------------------------------------------------


def test_service_connection_worker_connects_sends_wake_and_reconnects(tmp_path: Path):
    conn_file = tmp_path / "service.json"
    received: list[UiUpdate] = []
    conn_states: list[bool] = []
    commands_seen: list[dict[str, Any]] = []
    lock = threading.Lock()

    def on_cmd(msg: dict[str, Any]) -> dict[str, Any]:
        with lock:
            commands_seen.append(msg)
        return {"type": "ack", "cmd": msg.get("cmd"), "ok": True, "state": "idle"}

    srv1 = IpcServer(conn_file, on_command=on_cmd)
    srv1.start()

    worker = ServiceConnectionWorker(
        connection_file=conn_file,
        on_update=lambda u: received.append(u),
        on_connected=lambda c: conn_states.append(c),
        reconnect_interval_s=0.1,
        socket_timeout_s=0.15,
    )
    worker.start()
    try:
        assert _wait_until(lambda: worker.is_connected)
        assert _wait_until(
            lambda: any(u.kind == "state" and u.state == AssistantState.IDLE for u in received)
        )

        srv1.broadcast(ServiceEvent("audio_level", AssistantState.LISTENING, {"level": 0.63}))
        assert _wait_until(
            lambda: any(
                u.kind == "audio_level" and abs(u.audio_level - 0.63) < 1e-4 for u in received
            )
        )

        assert worker.trigger_wake() is True
        assert _wait_until(lambda: any(c.get("cmd") == "trigger_wake" for c in commands_seen))

        # Stop server #1 -> worker detects disconnect; start server #2 -> worker auto-reconnects!
        srv1.stop()
        assert _wait_until(lambda: not worker.is_connected)

        srv2 = IpcServer(conn_file, on_command=on_cmd)
        srv2.start()
        try:
            assert _wait_until(lambda: worker.is_connected)
            # Wait for the new server's post-auth initial state before broadcasting.
            assert _wait_until(
                lambda: (
                    sum(1 for u in received if u.kind == "state" and u.state == AssistantState.IDLE)
                    >= 2
                )
            )
            srv2.broadcast(ServiceEvent("reply", AssistantState.SPEAKING, {"text": "Back online."}))
            assert _wait_until(
                lambda: any(u.kind == "reply" and u.reply_text == "Back online." for u in received)
            )
        finally:
            srv2.stop()
    finally:
        worker.stop()
        srv1.stop()

    assert True in conn_states
    assert False in conn_states


# ---------------------------------------------------------------------------
# save_user_config_overrides tests (Hard Rule #6 + roundtrip)
# ---------------------------------------------------------------------------


def test_save_user_config_overrides_roundtrips_and_strips_api_keys(tmp_path: Path):
    cfg_path = tmp_path / "config.toml"

    # Seed existing user override (including Tamil alias) + an accidental secret key.
    cfg_path.write_text(
        '[aliases]\n"வணக்கம்" = "firefox"\n\n[llm]\napi_key = "leaked-old-key"\n',
        encoding="utf-8",
    )

    overrides = {
        "audio": {
            "input_device": 2,
            "pause_media_while_listening": False,
        },
        "wake": {"threshold": 0.42},
        "vad": {"speech_threshold": 0.28, "follow_up_s": 8.5},
        "llm": {
            "backend": "ollama",
            "api_key": "sk-live-never-write-this",
            "openai_api_key": "sk-also-forbidden",
            "auth_token": "tok-forbidden",
            "client_secret": "sec-forbidden",
            "password": "pw-forbidden",
        },
        "top_secret_key": "must-never-appear",
    }

    written = save_user_config_overrides(cfg_path, overrides)
    assert written == cfg_path

    raw_text = cfg_path.read_text(encoding="utf-8")
    for forbidden in (
        "leaked-old-key",
        "sk-live-never-write-this",
        "sk-also-forbidden",
        "tok-forbidden",
        "sec-forbidden",
        "pw-forbidden",
        "must-never-appear",
        "api_key",
        "auth_token",
        "client_secret",
    ):
        assert forbidden not in raw_text

    # Roundtrip cleanly through Vela's load_config().
    loaded = load_config(cfg_path)
    assert loaded["audio"]["input_device"] == 2
    assert loaded["audio"]["pause_media_while_listening"] is False
    assert loaded["wake"]["threshold"] == pytest.approx(0.42)
    assert loaded["vad"]["speech_threshold"] == pytest.approx(0.28)
    assert loaded["vad"]["follow_up_s"] == pytest.approx(8.5)
    assert loaded["llm"]["backend"] == "ollama"
    assert loaded["aliases"]["வணக்கம்"] == "firefox"
    # Packaged defaults are still intact for untouched keys.
    assert loaded["speech"]["reply_language"] == "en"

    # strict=True explicitly rejects secret/API-key fields.
    with pytest.raises(ValueError, match="keyring"):
        save_user_config_overrides(cfg_path, {"llm": {"api_key": "sk-123"}}, strict=True)

    # Sanity check helper directly.
    assert is_forbidden_config_key("api_key")
    assert is_forbidden_config_key("OPENAI_API_KEY")
    assert is_forbidden_config_key("auth_token")
    assert not is_forbidden_config_key("wake_threshold")
    assert not is_forbidden_config_key("cloud_base_url")


# ---------------------------------------------------------------------------
# VoiceService IPC command & live audio_level event tests
# ---------------------------------------------------------------------------


def test_voice_service_handle_ipc_command_status_and_trigger_wake():
    plat = FakePlatform()
    events: list[ServiceEvent] = []
    svc = VoiceService(
        platform=plat,
        wake=FakeWake([0.0, 0.0]),
        vad=FakeVad([0.05, 0.05]),
        stt=FakeStt(TranscriptPair(ta="", en="Hello")),
        tts=FakeTts(),
        play_audio=lambda w, s: None,
        on_event=events.append,
    )

    status = svc.handle_ipc_command({"cmd": "status"})
    assert status["type"] == "status"
    assert status["ok"] is True
    assert status["state"] == "idle"
    assert status["in_follow_up"] is False

    # Queue trigger_wake from IPC thread -> consumed safely on audio loop thread.
    ack = svc.handle_ipc_command({"cmd": "trigger_wake"})
    assert ack["ok"] is True
    assert ack["queued"] is True
    assert svc.state == AssistantState.IDLE

    # Consumed automatically on next feed_frame() in IDLE (or via consume_pending_wake()).
    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.LISTENING

    # While already LISTENING, trigger_wake returns ok=False (not_idle).
    busy = svc.handle_ipc_command({"cmd": "trigger_wake"})
    assert busy["ok"] is False
    assert busy["queued"] is False
    assert busy["reason"] == "not_idle"

    status_listening = svc.handle_ipc_command({"cmd": "status"})
    assert status_listening["state"] == "listening"

    # Unknown command returns error.
    bad = svc.handle_ipc_command({"cmd": "self_destruct"})
    assert bad["type"] == "error"
    assert bad["ok"] is False


def test_voice_service_consume_pending_wake_respects_screen_lock():
    plat = FakePlatform()
    plat.locked = True
    svc = VoiceService(
        platform=plat,
        wake=FakeWake([]),
        vad=FakeVad([]),
        stt=FakeStt(TranscriptPair(ta="", en="")),
        tts=FakeTts(),
        play_audio=lambda w, s: None,
    )
    ack = svc.handle_ipc_command({"cmd": "trigger_wake"})
    assert ack["queued"] is True
    assert svc.consume_pending_wake() is False
    assert svc.state == AssistantState.IDLE
    # Pending flag was cleared so unlocking later doesn't fire a stale wake.
    plat.locked = False
    assert svc.consume_pending_wake() is False
    assert svc.state == AssistantState.IDLE


def test_voice_service_emits_throttled_audio_level_during_listening_and_speaking():
    plat = FakePlatform()
    events: list[ServiceEvent] = []
    # 6 listening frames: 2 speech + 4 end-of-speech silence -> triggers process_audio -> SPEAKING.
    vad = FakeVad([0.85, 0.85, 0.05, 0.05, 0.05, 0.05])
    svc = VoiceService(
        platform=plat,
        wake=FakeWake([0.9]),
        vad=vad,
        stt=FakeStt(TranscriptPair(ta="", en="Open Firefox")),
        tts=FakeTts(),
        play_audio=lambda w, s: None,
        config={"wake": {"threshold": 0.5}, "vad": {"end_of_speech_ms": 128}},
        on_event=events.append,
    )

    # Trigger wake -> LISTENING.
    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.LISTENING

    # Feed 6 frames with known amplitudes; throttled to every 2 frames (frames 0, 2, 4).
    amps = [0.05, 0.08, 0.02, 0.01, 0.25, 0.0]
    reply = None
    for amp in amps:
        reply = svc.feed_frame(_frame(amp))
        if reply is not None:
            break
    assert reply == "You said: Open Firefox"

    listening_levels = [
        e.payload["level"]
        for e in events
        if e.type == "audio_level" and e.state == AssistantState.LISTENING
    ]
    # 6 frames -> emitted on frames 0 (0.05*10=0.5), 2 (0.02*10=0.2), 4 (min(1.0, 0.25*10)=1.0).
    assert len(listening_levels) == 3
    assert listening_levels[0] == pytest.approx(0.5, abs=1e-3)
    assert listening_levels[1] == pytest.approx(0.2, abs=1e-3)
    assert listening_levels[2] == pytest.approx(1.0, abs=1e-3)

    speaking_levels = [
        e.payload["level"]
        for e in events
        if e.type == "audio_level" and e.state == AssistantState.SPEAKING
    ]
    assert speaking_levels == [pytest.approx(0.75), pytest.approx(0.0)]


def test_voice_service_emits_audio_level_in_confirming_and_resets_on_play_error():
    plat = FakePlatform()
    events: list[ServiceEvent] = []
    router = CommandRouter(plat, languages=("ta", "en"))
    safety = SafetyGate(plat, languages=("ta", "en"))
    vad = FakeVad([0.85, 0.05, 0.05, 0.05, 0.05])

    svc = VoiceService(
        platform=plat,
        wake=FakeWake([]),
        vad=vad,
        stt=FakeStt(TranscriptPair(ta="", en="restart the computer")),
        tts=FakeTts(),
        play_audio=lambda w, s: None,
        router=router,
        safety=safety,
        speaker=FakeSpeaker(),
        owner_voiceprint=np.ones(8, dtype=np.float32),
        config={"vad": {"end_of_speech_ms": 128}},
        on_event=events.append,
    )

    assert svc.trigger_wake()
    svc.process_audio(_frame(0.1))
    assert svc.state == AssistantState.CONFIRMING

    # Feed 2 frames in CONFIRMING -> emits at least one throttled audio_level in CONFIRMING.
    svc.feed_frame(_frame(0.04))
    svc.feed_frame(_frame(0.06))
    confirming_levels = [
        e.payload["level"]
        for e in events
        if e.type == "audio_level" and e.state == AssistantState.CONFIRMING
    ]
    assert any(abs(lv - 0.4) < 1e-3 for lv in confirming_levels)

    # Speaking playback error must still emit trailing audio_level=0.0 so orb settles cleanly.
    err_events: list[ServiceEvent] = []

    def failing_play(wav: np.ndarray, sr: int) -> None:  # noqa: ARG001
        raise RuntimeError("sink lost")

    svc_err = VoiceService(
        platform=FakePlatform(),
        wake=FakeWake([]),
        vad=FakeVad([]),
        stt=FakeStt(TranscriptPair(ta="", en="Hi")),
        tts=FakeTts(),
        play_audio=failing_play,
        on_event=err_events.append,
    )
    svc_err.process_audio(_frame(0.1))
    spk_levels = [
        e.payload["level"]
        for e in err_events
        if e.type == "audio_level" and e.state == AssistantState.SPEAKING
    ]
    assert spk_levels == [pytest.approx(0.75), pytest.approx(0.0)]


# ---------------------------------------------------------------------------
# CLI `vela ui` missing-PySide6 hint test
# ---------------------------------------------------------------------------


def test_vela_ui_prints_install_hint_when_pyside6_missing(monkeypatch, capsys):
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any):
        if name == "PySide6" or name.startswith("PySide6."):
            raise ImportError("No module named 'PySide6'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    rc = run_ui(demo=True)
    assert rc == 1
    captured = capsys.readouterr()
    assert 'pip install -e ".[ui]"' in captured.err
    assert PYSIDE6_INSTALL_HINT.splitlines()[0] in captured.err

    # Also verify CLI subcommand parsing routes `vela ui --demo` cleanly.
    rc_cli = cli_mod.main(["ui", "--demo"])
    assert rc_cli == 1


def test_cli_ui_tray_flag_and_manual_launch_orb_lifecycle(monkeypatch):
    ui_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(ui_app, "run_ui", lambda **kw: ui_calls.append(kw) or 0)

    assert cli_mod.main(["ui"]) == 0
    assert cli_mod.main(["ui", "--tray"]) == 0
    assert cli_mod.main(["ui", "--hidden"]) == 0
    assert cli_mod.main(["ui", "--demo"]) == 0
    assert cli_mod.main(["ui", "--wizard"]) == 0
    assert cli_mod.main(["ui", "--settings"]) == 0

    assert ui_calls == [
        {"demo": False, "open_wizard": False, "open_settings": False, "start_in_tray": False},
        {"demo": False, "open_wizard": False, "open_settings": False, "start_in_tray": True},
        {"demo": False, "open_wizard": False, "open_settings": False, "start_in_tray": True},
        {"demo": True, "open_wizard": False, "open_settings": False, "start_in_tray": False},
        {"demo": False, "open_wizard": True, "open_settings": False, "start_in_tray": False},
        {"demo": False, "open_wizard": False, "open_settings": True, "start_in_tray": False},
    ]

    # Manual launch lifecycle: opens orb visibly, sends trigger_wake on connect, ignores initial
    # IDLE snapshot, and dissolves on subsequent IDLE (or after 10s fallback timeout).
    class _FakeOverlay:
        def __init__(self) -> None:
            self.is_dissolving = False
            self.show_calls = 0
            self.hide_calls = 0
            self.dissolve_calls = 0

        def set_state(self, state: AssistantState, *, follow_up: bool = False) -> None:  # noqa: ARG002
            pass

        def show_orb(self) -> None:
            self.show_calls += 1
            self.is_dissolving = False

        def dissolve_and_hide(self) -> None:
            self.dissolve_calls += 1
            self.is_dissolving = True

        def hide_orb(self) -> None:
            self.hide_calls += 1
            self.is_dissolving = False

    class _FakeTray:
        def __init__(self) -> None:
            self.connected: list[bool] = []
            self.orb_visible: bool | None = None

        def set_connected(self, connected: bool) -> None:
            self.connected.append(connected)

        def set_orb_visible(self, visible: bool) -> None:
            self.orb_visible = visible

        def set_state(self, state: AssistantState, *, follow_up: bool = False) -> None:  # noqa: ARG002
            pass

    class _FakeBridge:
        def __init__(self) -> None:
            self.is_connected = True
            self.wake_calls = 0
            self.commands: list[dict[str, Any]] = []

        def trigger_wake(self) -> bool:
            self.wake_calls += 1
            return True

        def send_command(self, cmd: dict[str, Any]) -> bool:
            self.commands.append(cmd)
            return True

    ov = _FakeOverlay()
    tray = _FakeTray()
    bridge = _FakeBridge()
    ctrl = ui_app.OrbLifecycleController(
        overlay=ov,
        tray=tray,
        bridge=bridge,
        demo=False,
        start_visible=True,
    )
    ctrl.start()
    assert ctrl.orb_visible is True
    assert ov.show_calls == 1

    # Initial IDLE arriving on connect must NOT dissolve before wake activates.
    ctrl.on_state(AssistantState.IDLE, False)
    assert ov.dissolve_calls == 0

    # Connecting triggers wake exactly once.
    ctrl.on_connected(True)
    ctrl.on_connected(True)
    assert bridge.wake_calls == 1
    assert tray.connected == [True, True]

    # Service wakes -> LISTENING; later 10s silence -> IDLE dissolves orb cleanly.
    ctrl.on_state(AssistantState.LISTENING, False)
    assert ov.dissolve_calls == 0
    ctrl.on_state(AssistantState.IDLE, False)
    assert ov.dissolve_calls == 1

    # Fallback timeout: if service never leaves IDLE, 10s timer still dissolves the orb.
    ov2 = _FakeOverlay()
    tray2 = _FakeTray()
    ctrl2 = ui_app.OrbLifecycleController(
        overlay=ov2,
        tray=tray2,
        bridge=None,
        demo=False,
        start_visible=True,
    )
    ctrl2.start()
    assert ctrl2.orb_visible is True
    ctrl2.on_initial_wake_timeout()
    assert ov2.dissolve_calls == 1

    # Tray mode (start_visible=False): stays hidden and never sends trigger_wake on connect.
    ov3 = _FakeOverlay()
    tray3 = _FakeTray()
    bridge3 = _FakeBridge()
    ctrl3 = ui_app.OrbLifecycleController(
        overlay=ov3,
        tray=tray3,
        bridge=bridge3,
        demo=False,
        start_visible=False,
    )
    ctrl3.start()
    ctrl3.on_connected(True)
    assert ctrl3.orb_visible is False
    assert ov3.show_calls == 0
    assert bridge3.wake_calls == 0


def test_linux_xcb_cursor_preflight_check_and_friendly_error(monkeypatch, capsys, tmp_path: Path):
    # Platform / QT_QPA_PLATFORM matrix
    assert _needs_linux_xcb_cursor_check(platform="linux", env={}) is True
    assert _needs_linux_xcb_cursor_check(platform="linux", env={"QT_QPA_PLATFORM": ""}) is True
    assert _needs_linux_xcb_cursor_check(platform="linux", env={"QT_QPA_PLATFORM": "xcb"}) is True
    assert _needs_linux_xcb_cursor_check(platform="linux", env={"QT_QPA_PLATFORM": "XCB"}) is True
    assert (
        _needs_linux_xcb_cursor_check(platform="linux", env={"QT_QPA_PLATFORM": "offscreen"})
        is False
    )
    assert (
        _needs_linux_xcb_cursor_check(platform="linux", env={"QT_QPA_PLATFORM": "wayland"}) is False
    )
    assert _needs_linux_xcb_cursor_check(platform="win32", env={}) is False
    assert _needs_linux_xcb_cursor_check(platform="darwin", env={}) is False

    # Case 1: system libxcb-cursor.so.0 loads directly
    loaded_names: list[str] = []

    def cdll_system_ok(name: str):
        loaded_names.append(name)
        return object()

    monkeypatch.setattr(ctypes, "CDLL", cdll_system_ok)
    assert is_xcb_cursor_available() is True
    assert loaded_names == ["libxcb-cursor.so.0"]

    # Case 2: system load fails, bundled PySide6/Qt/lib/libxcb-cursor.so.0 succeeds
    fake_pyside_dir = tmp_path / "PySide6"
    bundled = fake_pyside_dir / "Qt" / "lib" / "libxcb-cursor.so.0"
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(b"")
    fake_pyside = types.ModuleType("PySide6")
    fake_pyside.__file__ = str(fake_pyside_dir / "__init__.py")
    monkeypatch.setitem(sys.modules, "PySide6", fake_pyside)

    def cdll_bundled_ok(name: str):
        if name == str(bundled):
            return object()
        raise OSError(f"cannot open {name}")

    monkeypatch.setattr(ctypes, "CDLL", cdll_bundled_ok)
    assert is_xcb_cursor_available() is True

    # Case 3: both system and bundled missing -> run_ui exits cleanly with code 1 & hint
    bundled.unlink()

    def cdll_always_fail(name: str):
        raise OSError(f"cannot open {name}")

    monkeypatch.setattr(ctypes, "CDLL", cdll_always_fail)
    assert is_xcb_cursor_available() is False

    monkeypatch.setattr(ui_app, "is_pyside6_available", lambda: True)
    monkeypatch.setattr(ui_app.sys, "platform", "linux")
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)

    rc = run_ui(demo=True)
    assert rc == 1
    err = capsys.readouterr().err
    assert XCB_CURSOR_INSTALL_HINT in err
    assert "sudo apt install libxcb-cursor0" in err

    # Also triggers when QT_QPA_PLATFORM=xcb explicitly
    monkeypatch.setenv("QT_QPA_PLATFORM", "xcb")
    rc_xcb = run_ui(demo=True)
    assert rc_xcb == 1
    assert XCB_CURSOR_INSTALL_HINT in capsys.readouterr().err
