"""Phase 2 unit tests: VAD collector, beep, IPC, and VoiceService 5-state loop.

All unit tests run offline with fakes (no mic, no models, no real OS actions).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from vela.audio.playback import make_beep
from vela.audio.preprocess import StreamingHighPass, resample_mono
from vela.audio.vad import VAD_FRAME_SAMPLES, UtteranceCollector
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
