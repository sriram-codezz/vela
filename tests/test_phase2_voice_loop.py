"""Phase 2 unit tests: VAD collector, beep, IPC, and VoiceService 5-state loop.

All unit tests run offline with fakes (no mic, no models, no real OS actions).
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import numpy as np
import pytest

from vela.__main__ import _format_listening_meter
from vela.audio.playback import make_beep, play_audio
from vela.audio.preprocess import StreamingHighPass, resample_mono
from vela.audio.vad import VAD_FRAME_SAMPLES, UtteranceCollector
from vela.config import load_config
from vela.platform.base import Priority
from vela.platform.fake import FakePlatform
from vela.service.ipc import IpcClient, IpcServer
from vela.service.loop import VoiceService, echo_handler
from vela.service.state import AssistantState, ServiceEvent
from vela.speech.stt import TranscriptPair


class FakeWake:
    def __init__(self, scores: list[float]) -> None:
        self._scores = list(scores)
        self.reset_count = 0

    def feed(self, pcm_float32: np.ndarray) -> float:  # noqa: ARG002
        return self._scores.pop(0) if self._scores else 0.0

    def reset(self) -> None:
        self.reset_count += 1


class FakeVad:
    def __init__(self, probs: list[float]) -> None:
        self._probs = list(probs)
        self.reset_count = 0

    def probability(self, frame_512: np.ndarray) -> float:  # noqa: ARG002
        return self._probs.pop(0) if self._probs else 0.0

    def reset(self) -> None:
        self.reset_count += 1


class FakeStt:
    def __init__(self, pair: TranscriptPair) -> None:
        self._pair = pair
        self.preloaded = False
        self.loaded = False
        self.unloaded = 0
        self.last_used = 0.0

    @property
    def is_loaded(self) -> bool:
        return self.loaded

    @property
    def last_used_at(self) -> float:
        return self.last_used

    def preload_async(self) -> None:
        self.preloaded = True
        self.loaded = True

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> TranscriptPair:  # noqa: ARG002
        self.loaded = True
        return self._pair

    def unload(self) -> None:
        self.loaded = False
        self.unloaded += 1


class FakeTts:
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.loaded = False
        self.unloaded = 0
        self.last_used = 0.0

    @property
    def is_loaded(self) -> bool:
        return self.loaded

    @property
    def last_used_at(self) -> float:
        return self.last_used

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        self.loaded = True
        self.spoken.append(text)
        return np.ones(160, dtype=np.float32) * 0.1, 22050

    def unload(self) -> None:
        self.loaded = False
        self.unloaded += 1


def _frame(val: float = 0.0) -> np.ndarray:
    return np.full(VAD_FRAME_SAMPLES, val, dtype=np.float32)


def test_make_beep_returns_non_empty_faded_wave():
    wave, sr = make_beep(880.0, 0.1, 22050)
    assert sr == 22050
    assert len(wave) == 2205
    assert abs(float(wave[0])) < 1e-4
    assert abs(float(wave[-1])) < 1e-4
    assert float(np.max(np.abs(wave))) > 0.1


def test_utterance_collector_stops_after_end_silence():
    # 2 silence pre-roll, 3 speech frames, then 4 silence frames (>= 128 ms)
    vad = FakeVad([0.1, 0.1, 0.9, 0.9, 0.8, 0.1, 0.1, 0.1, 0.1])
    col = UtteranceCollector(vad, end_of_speech_ms=128, no_speech_timeout_s=5.0)
    for _ in range(9):
        if col.feed_frame(_frame(0.2)):
            break
    assert col.done
    assert col.heard_speech
    audio = col.get_audio()
    assert audio is not None
    assert len(audio) == 9 * VAD_FRAME_SAMPLES


def test_utterance_collector_returns_none_on_no_speech_timeout():
    vad = FakeVad([0.05] * 20)
    col = UtteranceCollector(vad, end_of_speech_ms=128, no_speech_timeout_s=0.16)
    for _ in range(10):
        if col.feed_frame(_frame()):
            break
    assert col.done
    assert not col.heard_speech
    assert col.get_audio() is None


def test_utterance_collector_reset_overrides_and_restores_no_speech_timeout():
    # 0.16s = 5 frames default; 0.32s = 10 frames override.
    vad = FakeVad([0.05] * 40)
    col = UtteranceCollector(vad, end_of_speech_ms=128, no_speech_timeout_s=0.16)
    assert col.no_speech_remaining_s == pytest.approx(5 * (VAD_FRAME_SAMPLES / 16000.0))

    col.reset(no_speech_timeout_s=0.32)
    assert col.no_speech_remaining_s == pytest.approx(10 * (VAD_FRAME_SAMPLES / 16000.0))
    for _ in range(9):
        assert not col.feed_frame(_frame())
    assert col.feed_frame(_frame())
    assert col.done
    assert col.get_audio() is None

    # Default reset restores original 0.16s (5 frames).
    col.reset()
    assert col.no_speech_remaining_s == pytest.approx(5 * (VAD_FRAME_SAMPLES / 16000.0))
    for _ in range(4):
        assert not col.feed_frame(_frame())
    assert col.feed_frame(_frame())
    assert col.done


def test_ipc_auth_broadcast_and_command(tmp_path: Path):
    conn_file = tmp_path / "service.json"
    srv = IpcServer(conn_file, on_command=lambda msg: {"type": "pong", "echo": msg.get("cmd")})
    port = srv.start()
    try:
        # Bad token gets rejected.
        bad = IpcClient(port, "wrong-token")
        assert bad.read_message()["type"] == "error"
        bad.close()

        # Good token from connection file gets initial state + broadcasts + command replies.
        cli = IpcClient.from_connection_file(conn_file)
        initial = cli.read_message()
        assert initial["type"] == "state" and initial["state"] == "idle"

        srv.broadcast(ServiceEvent("state", AssistantState.LISTENING))
        ev = cli.read_message()
        assert ev["state"] == "listening"

        cli.send_command({"cmd": "ping"})
        resp = cli.read_message()
        assert resp == {"type": "pong", "echo": "ping"}
        cli.close()
    finally:
        srv.stop()
    assert not conn_file.exists()


def test_voice_service_full_turn_and_resource_lifecycle():
    plat = FakePlatform()
    wake = FakeWake([0.1, 0.92])
    vad = FakeVad([0.8, 0.8, 0.1, 0.1, 0.1, 0.1])
    stt = FakeStt(TranscriptPair(ta="ஓபன் பயர்பாக்ஸ்", en="Open Firefox", latency_s=0.4))
    tts = FakeTts()
    played: list[tuple[int, int]] = []
    events: list[ServiceEvent] = []
    now = [100.0]

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=lambda wav, sr: played.append((len(wav), sr)),
        config={
            "wake": {"threshold": 0.5},
            "vad": {"end_of_speech_ms": 128},
            "speech": {"unload_after_idle_s": 60},
        },
        on_event=events.append,
        clock=lambda: now[0],
    )

    # Frame 1: no wake.
    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.IDLE

    # Frame 2: wake triggers -> LISTENING, priority ACTIVE, media paused, STT preloaded, beep.
    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.LISTENING
    assert stt.preloaded
    assert ("set_self_priority", (Priority.ACTIVE,)) in plat.calls
    assert ("pause_media_for_listening", ()) in plat.calls
    assert len(played) == 1

    # Speech + end silence completes turn -> THINKING -> SPEAKING -> IDLE.
    reply = None
    for _ in range(6):
        reply = svc.feed_frame(_frame(0.1))
        if reply is not None:
            break
    assert reply == "You said: Open Firefox"
    assert svc.state == AssistantState.IDLE
    assert tts.spoken == ["You said: Open Firefox"]
    assert len(played) == 2  # wake beep + TTS audio
    assert ("resume_media", (("spotify",),)) in plat.calls
    assert plat.calls[-1] == ("set_self_priority", (Priority.BACKGROUND,))

    states = [e.state for e in events if e.type == "state"]
    assert states == [
        AssistantState.LISTENING,
        AssistantState.THINKING,
        AssistantState.SPEAKING,
        AssistantState.IDLE,
    ]

    # Advancing clock past unload_after_idle_s frees STT + TTS memory.
    assert not svc.maybe_unload_idle()
    now[0] += 61.0
    assert svc.maybe_unload_idle()
    assert stt.unloaded == 1 and tts.unloaded == 1


def test_voice_service_ignores_wake_when_screen_locked():
    plat = FakePlatform()
    plat.locked = True
    wake = FakeWake([0.99])
    stt = FakeStt(TranscriptPair(ta="", en=""))
    tts = FakeTts()

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=FakeVad([]),
        stt=stt,
        tts=tts,
        play_audio=lambda w, s: None,
    )
    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.IDLE
    assert not stt.preloaded
    assert plat.calls == []


def test_streaming_highpass_and_resample():
    hpf = StreamingHighPass(alpha=0.95)
    # Constant DC offset decays to ~0 across 2 frames.
    _ = hpf.process(np.full(512, 0.05, dtype=np.float32))
    second = hpf.process(np.full(512, 0.05, dtype=np.float32))
    assert abs(float(np.mean(second))) < 1e-4

    # 48 kHz -> 16 kHz resampling produces 1/3 sample count.
    x48 = np.linspace(-1.0, 1.0, 1536, dtype=np.float32)
    x16 = resample_mono(x48, 48000, 16000)
    assert len(x16) == 512


def test_echo_handler_fallbacks():
    assert echo_handler(TranscriptPair(ta="x", en="Hello world")) == "You said: Hello world"
    assert "Tamil" in echo_handler(TranscriptPair(ta="குரோம்", en=""))
    assert "didn't catch" in echo_handler(TranscriptPair(ta="", en=""))


def test_utterance_collector_default_threshold_captures_quiet_speech():
    # Quiet speech peaking around 0.41 (like real HPF-cleaned mic audio) must be captured at 0.30.
    vad = FakeVad([0.04, 0.35, 0.41, 0.32, 0.04, 0.03, 0.02, 0.01])
    col = UtteranceCollector(vad, end_of_speech_ms=128, no_speech_timeout_s=5.0)
    assert col.speech_threshold == pytest.approx(0.30)

    assert not col.feed_frame(_frame(0.01))
    assert not col.heard_speech
    assert col.last_prob == pytest.approx(0.04)

    assert not col.feed_frame(_frame(0.1))
    assert col.heard_speech
    assert col.last_prob == pytest.approx(0.35)
    initial_end_s = col.end_of_speech_remaining_s
    assert initial_end_s > 0.0

    for _ in range(6):
        if col.feed_frame(_frame(0.05)):
            break
    assert col.done
    assert col.end_of_speech_remaining_s == pytest.approx(0.0)
    assert col.get_audio() is not None


def test_voice_service_vad_config_and_live_vad_prob():
    cfg = load_config()
    assert cfg["vad"]["speech_threshold"] == pytest.approx(0.30)
    assert cfg["vad"]["no_speech_timeout_s"] == pytest.approx(10.0)
    assert cfg["vad"]["follow_up_s"] == pytest.approx(10.0)

    plat = FakePlatform()
    wake = FakeWake([0.40])
    vad = FakeVad([0.04, 0.38, 0.02, 0.02, 0.02, 0.02])
    stt = FakeStt(TranscriptPair(ta="", en="Open calculator", latency_s=0.2))
    tts = FakeTts()

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=lambda w, s: None,
        config={
            "wake": {"threshold": 0.35},
            "vad": {"speech_threshold": 0.30, "end_of_speech_ms": 128},
        },
    )
    assert svc.vad_threshold == pytest.approx(0.30)

    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.LISTENING
    assert svc.last_vad_prob == pytest.approx(0.0)

    # First listening frame: silence -> still waiting, last_vad_prob updated.
    assert svc.feed_frame(_frame()) is None
    assert svc.last_vad_prob == pytest.approx(0.04)
    assert not svc.heard_speech
    assert svc.listening_countdown_s > 0.0

    # Second listening frame: speech at 0.38 >= 0.30 -> heard_speech True.
    assert svc.feed_frame(_frame(0.1)) is None
    assert svc.last_vad_prob == pytest.approx(0.38)
    assert svc.heard_speech
    end_before = svc.listening_countdown_s

    # Next silence frame counts down end-of-speech timer.
    assert svc.feed_frame(_frame()) is None
    assert svc.listening_countdown_s < end_before

    reply = None
    for _ in range(3):
        reply = svc.feed_frame(_frame())
        if reply is not None:
            break
    assert reply == "You said: Open calculator"
    assert svc.state == AssistantState.IDLE
    assert svc.last_vad_prob == pytest.approx(0.0)


def test_voice_service_surfaces_playback_and_empty_tts_errors():
    plat = FakePlatform()
    events: list[ServiceEvent] = []
    calls = {"n": 0}

    def flaky_play(wav: np.ndarray, sr: int) -> None:  # noqa: ARG001
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("device busy on beep")
        raise RuntimeError("sink disconnected on tts")

    svc = VoiceService(
        platform=plat,
        wake=FakeWake([]),
        vad=FakeVad([]),
        stt=FakeStt(TranscriptPair(ta="", en="Hello")),
        tts=FakeTts(),
        play_audio=flaky_play,
        on_event=events.append,
    )

    # Wake chime failure must emit an error event but still enter LISTENING.
    assert svc.trigger_wake()
    assert svc.state == AssistantState.LISTENING
    err_msgs = [e.payload["message"] for e in events if e.type == "error"]
    assert any("Wake chime playback failed" in m and "device busy" in m for m in err_msgs)

    # TTS playback failure must emit an error event and cleanly recover to IDLE + resume media.
    reply = svc.process_audio(np.ones(VAD_FRAME_SAMPLES, dtype=np.float32) * 0.1)
    assert reply == "You said: Hello"
    assert svc.state == AssistantState.IDLE
    assert ("resume_media", (("spotify",),)) in plat.calls
    assert plat.calls[-1] == ("set_self_priority", (Priority.BACKGROUND,))
    err_msgs = [e.payload["message"] for e in events if e.type == "error"]
    assert any("Audio playback failed" in m and "sink disconnected" in m for m in err_msgs)

    # Empty TTS audio must emit an error instead of failing silently.
    class EmptyTts(FakeTts):
        def synthesize(self, text: str) -> tuple[np.ndarray, int]:  # noqa: ARG002
            return np.zeros(0, dtype=np.float32), 22050

    events.clear()
    svc_empty = VoiceService(
        platform=FakePlatform(),
        wake=FakeWake([]),
        vad=FakeVad([]),
        stt=FakeStt(TranscriptPair(ta="", en="Hi")),
        tts=EmptyTts(),
        play_audio=lambda w, s: None,
        on_event=events.append,
    )
    svc_empty.process_audio(np.ones(VAD_FRAME_SAMPLES, dtype=np.float32) * 0.1)
    err_msgs = [e.payload["message"] for e in events if e.type == "error"]
    assert any("empty audio" in m.lower() for m in err_msgs)


def test_play_audio_adapts_sample_rate_and_surfaces_errors(monkeypatch):
    played: list[tuple[np.ndarray, int, object, bool]] = []
    fake_sd = types.ModuleType("sounddevice")
    fake_sd.query_devices = lambda dev=None, kind=None: {  # noqa: ARG005
        "name": "Strict ALSA",
        "max_output_channels": 2,
        "default_samplerate": 48000.0,
    }

    def check_out(*, device=None, channels=1, samplerate=48000, dtype="float32"):  # noqa: ARG001
        if samplerate != 48000 or channels != 2:
            raise ValueError("Invalid sample rate or channel count")

    def fake_play(arr, *, samplerate, device=None, blocking=True):
        played.append((arr, samplerate, device, blocking))

    fake_sd.check_output_settings = check_out
    fake_sd.play = fake_play
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    # Mono 22050 Hz audio gets resampled to 48000 Hz stereo for strict output devices.
    wav, sr = make_beep(880.0, 0.1, 22050)
    play_audio(wav, sr, blocking=True, device=1)
    assert len(played) == 1
    out_arr, out_sr, out_dev, out_blocking = played[0]
    assert out_sr == 48000
    assert out_dev == 1
    assert out_blocking is True
    assert out_arr.ndim == 2 and out_arr.shape[1] == 2
    assert abs(out_arr.shape[0] - 4800) <= 2

    # Invalid sample rate raises ValueError.
    with pytest.raises(ValueError, match="sample_rate"):
        play_audio(wav, 0)

    # Device with no output channels surfaces RuntimeError.
    fake_sd.query_devices = lambda dev=None, kind=None: {  # noqa: ARG005
        "name": "Mic Only",
        "max_output_channels": 0,
        "default_samplerate": 48000.0,
    }
    with pytest.raises(RuntimeError, match="no output channels"):
        play_audio(wav, sr)

    # Underlying sd.play errors are wrapped with context.
    fake_sd.query_devices = lambda dev=None, kind=None: {  # noqa: ARG005
        "name": "Default",
        "max_output_channels": 2,
        "default_samplerate": 48000.0,
    }

    def broken_play(*args, **kwargs):  # noqa: ARG001
        raise OSError("PortAudio host error")

    fake_sd.play = broken_play
    with pytest.raises(RuntimeError, match="Audio playback failed.*PortAudio host error"):
        play_audio(wav, sr)


def test_format_listening_meter():
    waiting = _format_listening_meter(0.02, 0.04, 0.30, False, 4.2)
    assert "[listening]" in waiting
    assert "vad=0.04/0.30" in waiting
    assert "waiting (4.2s)" in waiting

    speaking = _format_listening_meter(0.06, 0.41, 0.30, True, 0.6)
    assert "[listening]" in speaking
    assert "vad=0.41/0.30" in speaking
    assert "SPEECH (end in 0.6s)" in speaking

    follow_up = _format_listening_meter(0.01, 0.03, 0.30, False, 5.2, label="follow-up")
    assert "[follow-up]" in follow_up
    assert "vad=0.03/0.30" in follow_up
    assert "waiting (5.2s)" in follow_up


@pytest.mark.live
def test_live_onnx_tts_and_wake_roundtrip():
    """Live local check (never run in CI): Piper 'Hey Jarvis' triggers OnnxWakeWordDetector."""
    from vela.audio.wake import OnnxWakeWordDetector
    from vela.speech.models import default_models_dir
    from vela.speech.tts import EnglishTts

    d = default_models_dir()
    tts = EnglishTts(d)
    wav, sr = tts.synthesize("Hey Jarvis")
    n16 = int(len(wav) * 16000 / sr)
    w16 = np.interp(np.linspace(0, len(wav) - 1, n16), np.arange(len(wav)), wav).astype(np.float32)
    w16 = np.concatenate(
        [np.zeros(16000, dtype=np.float32), w16, np.zeros(24000, dtype=np.float32)]
    )

    wake = OnnxWakeWordDetector(d, threshold=0.5)
    best = max(wake.feed(w16[i : i + 512]) for i in range(0, len(w16), 512))
    assert best >= 0.5
