"""Phase 3 end-to-end integration tests: VoiceService + Router + SafetyGate + SpeakerVerifier.

All tests run completely offline using FakePlatform and fake wake/VAD/STT/TTS/speaker
components (zero hardware access, zero real OS mutations, zero audio written to disk).
"""

from __future__ import annotations

import builtins
import json
from pathlib import Path

import numpy as np
import pytest

from vela import __main__ as cli_mod
from vela.audio.vad import VAD_FRAME_SAMPLES
from vela.brain.router import CommandRouter
from vela.platform.base import PowerAction, Priority
from vela.platform.fake import FakePlatform
from vela.safety import SafetyGate
from vela.service.loop import VoiceService
from vela.service.state import AssistantState, ServiceEvent
from vela.speech.speaker import load_voiceprint
from vela.speech.stt import TranscriptPair


class FakeWake:
    def __init__(self, scores: list[float]) -> None:
        self._scores = list(scores)
        self.calls = 0
        self.reset_count = 0

    def feed(self, pcm_float32: np.ndarray) -> float:  # noqa: ARG002
        self.calls += 1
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


class SequenceStt:
    def __init__(self, pairs: list[TranscriptPair]) -> None:
        self._pairs = list(pairs)
        self.calls = 0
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
        self.loaded = True

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> TranscriptPair:  # noqa: ARG002
        self.calls += 1
        self.loaded = True
        return self._pairs.pop(0) if self._pairs else TranscriptPair(ta="", en="")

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


class FakeSpeaker:
    """Deterministic SpeakerVerifier matching owner vs non-owner by signal amplitude."""

    def __init__(self, *, owner_amplitude: float = 0.25) -> None:
        self._owner_amp = owner_amplitude
        self.loaded = False
        self.unloaded = 0
        self.last_used = 0.0
        self.verify_calls: list[tuple[int, float]] = []

    @property
    def is_loaded(self) -> bool:
        return self.loaded

    @property
    def last_used_at(self) -> float:
        return self.last_used

    def extract_embedding(self, audio: np.ndarray, sample_rate: int = 16000) -> np.ndarray:  # noqa: ARG002
        self.loaded = True
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if abs(peak - self._owner_amp) < 0.05:
            return np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        return np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)

    def enroll(self, samples, sample_rate: int = 16000) -> np.ndarray:  # noqa: ARG002
        self.loaded = True
        return np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)

    def verify(
        self,
        audio: np.ndarray,
        reference_embedding: np.ndarray,
        threshold: float = 0.65,
        sample_rate: int = 16000,  # noqa: ARG002
    ) -> tuple[bool, float]:
        self.loaded = True
        emb = self.extract_embedding(audio)
        score = float(np.dot(emb, reference_embedding))
        self.verify_calls.append((audio.size, score))
        return score >= threshold, score

    def unload(self) -> None:
        self.loaded = False
        self.unloaded += 1


class TempFolderPlatform(FakePlatform):
    """FakePlatform whose known folders point to a test-owned tmp_path."""

    def __init__(self, root: Path) -> None:
        super().__init__()
        self._folders = {
            "home": root,
            "downloads": root / "Downloads",
            "documents": root / "Documents",
        }
        for folder in self._folders.values():
            folder.mkdir(parents=True, exist_ok=True)

    def known_folders(self) -> dict[str, Path]:
        return dict(self._folders)


def _frame(amp: float = 0.0) -> np.ndarray:
    return np.full(VAD_FRAME_SAMPLES, amp, dtype=np.float32)


def _owner_vp() -> np.ndarray:
    return np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)


def _feed_until_reply(svc: VoiceService, amp: float, max_frames: int = 12) -> str | None:
    for _ in range(max_frames):
        reply = svc.feed_frame(_frame(amp))
        if reply is not None:
            return reply
    return None


def _base_config() -> dict:
    return {
        "wake": {"threshold": 0.35},
        "vad": {
            "speech_threshold": 0.30,
            "end_of_speech_ms": 128,
            "no_speech_timeout_s": 0.16,
        },
        "speech": {"languages": ["ta", "en"], "unload_after_idle_s": 60},
    }


def test_safe_english_and_tanglish_commands_execute_and_speak_english():
    plat = FakePlatform()
    # Two wake triggers, two utterances (each: 2 speech frames + 4 silence frames).
    wake = FakeWake([0.85, 0.90])
    vad = FakeVad(
        [
            0.8,
            0.8,
            0.05,
            0.05,
            0.05,
            0.05,
            0.7,
            0.7,
            0.05,
            0.05,
            0.05,
            0.05,
        ]
    )
    stt = SequenceStt(
        [
            TranscriptPair(ta="", en="Open Firefox", latency_s=0.25),
            TranscriptPair(ta="குரோம் ஓபன் பண்ணு", en="Chrome open pannu", latency_s=0.31),
        ]
    )
    tts = FakeTts()
    router = CommandRouter(plat)
    safety = SafetyGate(plat)
    events: list[ServiceEvent] = []

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=lambda _w, _s: None,
        router=router,
        safety=safety,
        speaker=FakeSpeaker(),
        owner_voiceprint=_owner_vp(),
        config=_base_config(),
        on_event=events.append,
    )

    # Turn 1: English safe command -> opens firefox and speaks English reply.
    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.LISTENING
    reply1 = _feed_until_reply(svc, amp=0.25)
    assert reply1 is not None
    assert "firefox" in reply1.lower()
    assert ("open_app", ("firefox",)) in plat.calls
    assert svc.state == AssistantState.IDLE

    # Turn 2: Tanglish safe command -> opens chrome and speaks English reply.
    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.LISTENING
    reply2 = _feed_until_reply(svc, amp=0.25)
    assert reply2 is not None
    assert "chrome" in reply2.lower()
    assert reply2.isascii()
    assert ("open_app", ("chrome",)) in plat.calls
    assert svc.state == AssistantState.IDLE
    assert tts.spoken == [reply1, reply2]


def test_risky_move_to_trash_confirming_owner_yes_executes_without_second_wake(tmp_path: Path):
    plat = TempFolderPlatform(tmp_path)
    target = plat.known_folders()["documents"] / "old-report.pdf"
    target.write_text("dummy", encoding="utf-8")

    # Only ONE wake score; confirmation must NOT require a second wake word.
    wake = FakeWake([0.85])
    vad = FakeVad(
        [
            0.8,
            0.8,
            0.05,
            0.05,
            0.05,
            0.05,  # Turn 1: delete command
            0.8,
            0.8,
            0.05,
            0.05,
            0.05,
            0.05,  # Turn 2: confirmation "yes"
        ]
    )
    stt = SequenceStt(
        [
            TranscriptPair(ta="", en="Delete old-report.pdf", latency_s=0.3),
            TranscriptPair(ta="", en="yes", latency_s=0.2),
        ]
    )
    tts = FakeTts()
    speaker = FakeSpeaker(owner_amplitude=0.25)
    events: list[ServiceEvent] = []

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat),
        safety=SafetyGate(plat),
        speaker=speaker,
        owner_voiceprint=_owner_vp(),
        config=_base_config(),
        on_event=events.append,
    )

    # Wake + risky command -> enters CONFIRMING, has NOT moved file yet.
    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.LISTENING
    prompt = _feed_until_reply(svc, amp=0.25)
    assert prompt is not None
    assert "old-report.pdf" in prompt
    assert svc.state == AssistantState.CONFIRMING
    assert not any(name == "move_to_trash" for name, _ in plat.calls)
    assert wake.calls == 1

    # Owner voice says "yes" directly (no wake word) -> executes move_to_trash.
    result_reply = _feed_until_reply(svc, amp=0.25)
    assert result_reply is not None
    assert "trash" in result_reply.lower()
    assert ("move_to_trash", (target,)) in plat.calls
    assert wake.calls == 1
    assert len(speaker.verify_calls) == 1
    assert svc.state == AssistantState.IDLE
    assert ("resume_media", (("spotify",),)) in plat.calls
    assert plat.calls[-1] == ("set_self_priority", (Priority.BACKGROUND,))

    states = [e.state for e in events if e.type == "state"]
    assert states == [
        AssistantState.LISTENING,
        AssistantState.THINKING,
        AssistantState.CONFIRMING,
        AssistantState.THINKING,
        AssistantState.SPEAKING,
        AssistantState.IDLE,
    ]


def test_risky_power_shutdown_confirming_owner_yes_executes():
    plat = FakePlatform()
    wake = FakeWake([0.90])
    vad = FakeVad([0.8, 0.8, 0.05, 0.05, 0.05, 0.05, 0.8, 0.8, 0.05, 0.05, 0.05, 0.05])
    stt = SequenceStt(
        [
            TranscriptPair(ta="", en="Shut down the computer"),
            TranscriptPair(ta="ஆமாம்", en="yes"),
        ]
    )
    tts = FakeTts()

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat),
        safety=SafetyGate(plat),
        speaker=FakeSpeaker(owner_amplitude=0.25),
        owner_voiceprint=_owner_vp(),
        config=_base_config(),
    )

    svc.feed_frame(_frame())
    prompt = _feed_until_reply(svc, amp=0.25)
    assert prompt is not None
    assert svc.state == AssistantState.CONFIRMING
    assert not any(name == "power" for name, _ in plat.calls)

    reply = _feed_until_reply(svc, amp=0.25)
    assert reply is not None
    assert ("power", (PowerAction.SHUTDOWN,)) in plat.calls
    assert svc.state == AssistantState.IDLE


def test_risky_confirming_non_owner_yes_is_rejected_with_no_platform_call():
    plat = FakePlatform()
    wake = FakeWake([0.90])
    vad = FakeVad([0.8, 0.8, 0.05, 0.05, 0.05, 0.05, 0.8, 0.8, 0.05, 0.05, 0.05, 0.05])
    stt = SequenceStt(
        [
            TranscriptPair(ta="", en="Restart the computer"),
            TranscriptPair(ta="", en="yes"),
        ]
    )
    tts = FakeTts()
    safety = SafetyGate(plat)
    speaker = FakeSpeaker(owner_amplitude=0.25)

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat),
        safety=safety,
        speaker=speaker,
        owner_voiceprint=_owner_vp(),
        config=_base_config(),
    )

    svc.feed_frame(_frame())
    _feed_until_reply(svc, amp=0.25)
    assert svc.state == AssistantState.CONFIRMING

    # Different amplitude (0.75 != 0.25) simulates a non-owner voice saying "yes".
    reply = _feed_until_reply(svc, amp=0.75)
    assert reply is not None
    assert "owner" in reply.lower() or "cancelled" in reply.lower()
    assert not any(name == "power" for name, _ in plat.calls)
    assert not safety.has_pending
    assert svc.state == AssistantState.IDLE
    assert ("resume_media", (("spotify",),)) in plat.calls


def test_risky_confirming_owner_silent_or_no_is_rejected(tmp_path: Path):
    # Case 1: Owner stays silent during confirmation -> VAD no-speech timeout -> REJECTED.
    plat_silent = TempFolderPlatform(tmp_path / "silent")
    f1 = plat_silent.known_folders()["documents"] / "notes.txt"
    f1.write_text("keep me", encoding="utf-8")

    wake1 = FakeWake([0.85])
    vad1 = FakeVad(
        [
            0.8,
            0.8,
            0.05,
            0.05,
            0.05,
            0.05,  # Turn 1: risky command
            0.01,
            0.01,
            0.01,
            0.01,
            0.01,
            0.01,  # Turn 2: silence timeout (0.16s = 5 frames)
        ]
    )
    stt1 = SequenceStt([TranscriptPair(ta="", en="Delete notes.txt")])
    tts1 = FakeTts()
    safety1 = SafetyGate(plat_silent)

    svc1 = VoiceService(
        platform=plat_silent,
        wake=wake1,
        vad=vad1,
        stt=stt1,
        tts=tts1,
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat_silent),
        safety=safety1,
        speaker=FakeSpeaker(owner_amplitude=0.25),
        owner_voiceprint=_owner_vp(),
        config=_base_config(),
    )

    svc1.feed_frame(_frame())
    _feed_until_reply(svc1, amp=0.25)
    assert svc1.state == AssistantState.CONFIRMING

    silence_reply = _feed_until_reply(svc1, amp=0.0, max_frames=10)
    assert silence_reply is not None
    assert "cancelled" in silence_reply.lower()
    assert not any(name == "move_to_trash" for name, _ in plat_silent.calls)
    assert not safety1.has_pending
    assert svc1.state == AssistantState.IDLE

    # Case 2: Owner explicitly says "no" -> REJECTED.
    plat_no = FakePlatform()
    wake2 = FakeWake([0.85])
    vad2 = FakeVad([0.8, 0.8, 0.05, 0.05, 0.05, 0.05, 0.8, 0.8, 0.05, 0.05, 0.05, 0.05])
    stt2 = SequenceStt(
        [
            TranscriptPair(ta="", en="Shutdown"),
            TranscriptPair(ta="", en="no"),
        ]
    )
    tts2 = FakeTts()
    safety2 = SafetyGate(plat_no)

    svc2 = VoiceService(
        platform=plat_no,
        wake=wake2,
        vad=vad2,
        stt=stt2,
        tts=tts2,
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat_no),
        safety=safety2,
        speaker=FakeSpeaker(owner_amplitude=0.25),
        owner_voiceprint=_owner_vp(),
        config=_base_config(),
    )

    svc2.feed_frame(_frame())
    _feed_until_reply(svc2, amp=0.25)
    assert svc2.state == AssistantState.CONFIRMING

    no_reply = _feed_until_reply(svc2, amp=0.25)
    assert no_reply is not None
    assert "cancelled" in no_reply.lower()
    assert not any(name == "power" for name, _ in plat_no.calls)
    assert not safety2.has_pending
    assert svc2.state == AssistantState.IDLE


def test_risky_command_without_enrolled_owner_voiceprint_is_rejected_cleanly():
    plat = FakePlatform()
    wake = FakeWake([0.88])
    vad = FakeVad([0.8, 0.8, 0.05, 0.05, 0.05, 0.05])
    stt = SequenceStt([TranscriptPair(ta="", en="Shutdown the computer")])
    tts = FakeTts()
    safety = SafetyGate(plat)

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat),
        safety=safety,
        speaker=FakeSpeaker(),
        owner_voiceprint=None,  # Not enrolled yet!
        config=_base_config(),
    )

    svc.feed_frame(_frame())
    reply = _feed_until_reply(svc, amp=0.25)
    assert reply is not None
    assert "vela enroll" in reply.lower()
    assert not any(name == "power" for name, _ in plat.calls)
    assert not safety.has_pending
    assert svc.state == AssistantState.IDLE
    assert tts.spoken == [reply]


def test_idle_unload_also_unloads_speaker_verifier():
    now = [10.0]
    plat = FakePlatform()
    stt = SequenceStt([TranscriptPair(ta="", en="Shutdown"), TranscriptPair(ta="", en="yes")])
    tts = FakeTts()
    speaker = FakeSpeaker(owner_amplitude=0.25)

    svc = VoiceService(
        platform=plat,
        wake=FakeWake([0.9]),
        vad=FakeVad([0.8, 0.8, 0.05, 0.05, 0.05, 0.05, 0.8, 0.8, 0.05, 0.05, 0.05, 0.05]),
        stt=stt,
        tts=tts,
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat),
        safety=SafetyGate(plat),
        speaker=speaker,
        owner_voiceprint=_owner_vp(),
        config=_base_config(),
        clock=lambda: now[0],
    )

    svc.feed_frame(_frame())
    _feed_until_reply(svc, amp=0.25)
    _feed_until_reply(svc, amp=0.25)
    assert stt.is_loaded and tts.is_loaded and speaker.is_loaded

    now[0] += 61.0
    assert svc.maybe_unload_idle()
    assert stt.unloaded == 1 and tts.unloaded == 1 and speaker.unloaded == 1


def test_cli_enroll_saves_compact_voiceprint_and_never_writes_audio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from vela import config as config_mod
    from vela.audio import capture as capture_mod
    from vela.audio import vad as vad_mod
    from vela.speech import speaker as speaker_mod

    # Redirect user_config_dir to tmp_path so no user config is touched.
    monkeypatch.setattr(config_mod, "user_config_dir", lambda: tmp_path)

    # Fake SileroVad that marks 2 speech frames then 16 silence frames per utterance.
    class _FakeEnrollVad:
        def __init__(self, _path: Path) -> None:
            self._step = 0

        def reset(self) -> None:
            self._step = 0

        def probability(self, _frame: np.ndarray) -> float:
            self._step += 1
            return 0.85 if self._step <= 10 else 0.02

    class _FakeMic:
        def __init__(self, device=None) -> None:  # noqa: ARG002
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            return None

        def drain(self) -> None:
            return None

        def read_frame(self, timeout: float = 0.25) -> np.ndarray:  # noqa: ARG002
            return _frame(0.25)

    class _FakeWeSpeaker(FakeSpeaker):
        def __init__(self, _models_dir: Path) -> None:
            super().__init__(owner_amplitude=0.25)
            self.enrolled_count = 0

        def load(self) -> None:
            self.loaded = True

        def enroll(self, samples, sample_rate: int = 16000) -> np.ndarray:
            self.enrolled_count = len(samples)
            return super().enroll(samples, sample_rate=sample_rate)

    created_verifiers: list[_FakeWeSpeaker] = []

    def _make_verifier(models_dir: Path) -> _FakeWeSpeaker:
        v = _FakeWeSpeaker(models_dir)
        created_verifiers.append(v)
        return v

    monkeypatch.setattr(vad_mod, "SileroVad", _FakeEnrollVad)
    monkeypatch.setattr(capture_mod, "MicStream", _FakeMic)
    monkeypatch.setattr(speaker_mod, "WeSpeakerVerifier", _make_verifier)
    monkeypatch.setattr(builtins, "input", lambda _prompt="": "")

    rc = cli_mod.main(["enroll", "--device", "0", "--samples", "3", "--models-dir", str(tmp_path)])
    assert rc == 0
    assert len(created_verifiers) == 1
    assert created_verifiers[0].enrolled_count == 3
    assert created_verifiers[0].unloaded == 1

    # Only owner_voiceprint.json exists; no .wav/.raw/.pcm audio files written!
    files = list(tmp_path.rglob("*"))
    assert files == [tmp_path / "owner_voiceprint.json"]
    raw_json = json.loads((tmp_path / "owner_voiceprint.json").read_text(encoding="utf-8"))
    assert set(raw_json.keys()) == {"version", "model", "dim", "dtype", "embedding"}
    loaded = load_voiceprint(tmp_path / "owner_voiceprint.json")
    assert loaded is not None
    assert np.allclose(loaded, _owner_vp())


def test_cli_run_defaults_to_phase3_and_supports_echo_flag(monkeypatch: pytest.MonkeyPatch):
    captured: list[dict] = []

    def fake_cmd_run(**kwargs) -> int:
        captured.append(kwargs)
        return 0

    monkeypatch.setattr(cli_mod, "cmd_run", fake_cmd_run)

    assert cli_mod.main(["run"]) == 0
    assert captured[-1]["echo"] is False
    assert captured[-1]["follow_up"] is None

    assert (
        cli_mod.main(
            ["run", "--echo", "--no-wake", "--vad-threshold", "0.28", "--follow-up", "4.5"]
        )
        == 0
    )
    assert captured[-1]["echo"] is True
    assert captured[-1]["no_wake"] is True
    assert captured[-1]["vad_threshold"] == pytest.approx(0.28)
    assert captured[-1]["follow_up"] == pytest.approx(4.5)

    assert cli_mod.main(["run", "--follow-up", "0"]) == 0
    assert captured[-1]["follow_up"] == pytest.approx(0.0)


def test_follow_up_chains_two_commands_after_single_wake():
    plat = FakePlatform()
    # Only ONE wake word trigger for two chained commands!
    wake = FakeWake([0.88])
    vad = FakeVad(
        [
            0.8,
            0.8,
            0.05,
            0.05,
            0.05,
            0.05,  # Turn 1: "Open Firefox"
            0.8,
            0.8,
            0.05,
            0.05,
            0.05,
            0.05,  # Turn 2 (in follow-up): "Turn volume up"
        ]
    )
    stt = SequenceStt(
        [
            TranscriptPair(ta="", en="Open Firefox", latency_s=0.2),
            TranscriptPair(ta="", en="Turn volume up", latency_s=0.2),
        ]
    )
    tts = FakeTts()
    played: list[tuple[int, int]] = []
    events: list[ServiceEvent] = []
    cfg = _base_config()
    cfg["vad"]["follow_up_s"] = 0.32  # 10 frames (distinct from 0.16s / 5 frames normal timeout)

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=lambda wav, sr: played.append((len(wav), sr)),
        router=CommandRouter(plat),
        safety=SafetyGate(plat),
        speaker=FakeSpeaker(),
        owner_voiceprint=_owner_vp(),
        config=cfg,
        on_event=events.append,
    )

    # Wake once -> LISTENING (normal, not follow-up) + 1 wake beep.
    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.LISTENING
    assert not svc.in_follow_up
    assert len(played) == 1

    # Turn 1 completes -> stays in LISTENING with in_follow_up=True, NO second wake beep.
    reply1 = _feed_until_reply(svc, amp=0.25)
    assert reply1 is not None
    assert "firefox" in reply1.lower()
    assert ("open_app", ("firefox",)) in plat.calls
    assert svc.state == AssistantState.LISTENING
    assert svc.in_follow_up is True
    assert svc.listening_countdown_s == pytest.approx(10 * (VAD_FRAME_SAMPLES / 16000.0))
    assert len(played) == 2  # 1 wake beep + 1 TTS reply (no second chime)
    assert not any(name == "resume_media" for name, _ in plat.calls)

    # Turn 2 executes immediately without a second wake word!
    reply2 = _feed_until_reply(svc, amp=0.25)
    assert reply2 is not None
    assert any(name == "set_volume" for name, _ in plat.calls)
    assert wake.calls == 1
    assert svc.state == AssistantState.LISTENING
    assert svc.in_follow_up is True
    assert len(played) == 3  # 1 wake beep + 2 TTS replies
    assert tts.spoken == [reply1, reply2]

    follow_up_events = [
        e for e in events if e.type == "state" and e.payload.get("follow_up") is True
    ]
    assert len(follow_up_events) == 2
    assert all(e.state == AssistantState.LISTENING for e in follow_up_events)


def test_follow_up_silence_quietly_returns_to_idle_and_resumes_media():
    plat = FakePlatform()
    wake = FakeWake([0.85])
    # Turn 1: 2 speech + 4 silence. Follow-up: 10 frames (0.32s) of silence.
    vad = FakeVad([0.8, 0.8, 0.05, 0.05, 0.05, 0.05] + [0.02] * 10)
    stt = SequenceStt([TranscriptPair(ta="", en="Open Firefox", latency_s=0.2)])
    tts = FakeTts()
    cfg = _base_config()
    cfg["vad"]["follow_up_s"] = 0.32  # 10 frames

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat),
        safety=SafetyGate(plat),
        speaker=FakeSpeaker(),
        owner_voiceprint=_owner_vp(),
        config=cfg,
    )

    svc.feed_frame(_frame())
    reply1 = _feed_until_reply(svc, amp=0.25)
    assert reply1 is not None
    assert svc.state == AssistantState.LISTENING
    assert svc.in_follow_up is True

    # 9 silence frames -> still waiting in follow-up.
    for _ in range(9):
        assert svc.feed_frame(_frame(0.0)) is None
        assert svc.state == AssistantState.LISTENING
        assert svc.in_follow_up is True

    # 10th silence frame hits follow_up_s timeout -> quietly returns to IDLE.
    assert svc.feed_frame(_frame(0.0)) is None
    assert svc.state == AssistantState.IDLE
    assert svc.in_follow_up is False
    assert tts.spoken == [reply1]  # quiet exit: no extra TTS spoken
    assert ("resume_media", (("spotify",),)) in plat.calls
    assert plat.calls[-1] == ("set_self_priority", (Priority.BACKGROUND,))


@pytest.mark.parametrize(
    "dismiss_phrase",
    ["stop", "cancel", "that's all", "bye", "thank you"],
)
def test_follow_up_dismiss_phrases_immediately_return_to_idle(dismiss_phrase: str):
    plat = FakePlatform()
    wake = FakeWake([0.85])
    vad = FakeVad(
        [
            0.8,
            0.8,
            0.05,
            0.05,
            0.05,
            0.05,  # Turn 1: real command
            0.8,
            0.8,
            0.05,
            0.05,
            0.05,
            0.05,  # Turn 2: dismiss phrase during follow-up
        ]
    )
    stt = SequenceStt(
        [
            TranscriptPair(ta="", en="Open Firefox"),
            TranscriptPair(ta="", en=dismiss_phrase),
        ]
    )
    tts = FakeTts()
    cfg = _base_config()
    cfg["vad"]["follow_up_s"] = 6.0

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat),
        safety=SafetyGate(plat),
        speaker=FakeSpeaker(),
        owner_voiceprint=_owner_vp(),
        config=cfg,
    )

    svc.feed_frame(_frame())
    reply1 = _feed_until_reply(svc, amp=0.25)
    assert reply1 is not None
    assert svc.state == AssistantState.LISTENING
    assert svc.in_follow_up is True

    reply2 = _feed_until_reply(svc, amp=0.25)
    assert reply2 is not None
    assert svc.state == AssistantState.IDLE
    assert svc.in_follow_up is False
    assert ("resume_media", (("spotify",),)) in plat.calls
    assert plat.calls[-1] == ("set_self_priority", (Priority.BACKGROUND,))


def test_follow_up_zero_returns_straight_to_idle_after_one_turn():
    plat = FakePlatform()
    wake = FakeWake([0.85])
    vad = FakeVad([0.8, 0.8, 0.05, 0.05, 0.05, 0.05])
    stt = SequenceStt([TranscriptPair(ta="", en="Open Firefox")])
    tts = FakeTts()
    events: list[ServiceEvent] = []
    cfg = _base_config()
    cfg["vad"]["follow_up_s"] = 0.0

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat),
        safety=SafetyGate(plat),
        speaker=FakeSpeaker(),
        owner_voiceprint=_owner_vp(),
        config=cfg,
        on_event=events.append,
    )

    svc.feed_frame(_frame())
    reply = _feed_until_reply(svc, amp=0.25)
    assert reply is not None
    assert svc.state == AssistantState.IDLE
    assert svc.in_follow_up is False
    assert not any(e.payload.get("follow_up") for e in events)
    assert ("resume_media", (("spotify",),)) in plat.calls
    assert plat.calls[-1] == ("set_self_priority", (Priority.BACKGROUND,))


def test_follow_up_cleans_up_on_exception_and_does_not_follow_confirmation():
    # 1. Exception during follow-up turn must clean up via _finish_turn() -> IDLE.
    plat = FakePlatform()
    events: list[ServiceEvent] = []

    class BoomOnSecondStt(SequenceStt):
        def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> TranscriptPair:
            if self.calls >= 1:
                raise RuntimeError("stt boom")
            return super().transcribe(audio, sample_rate)

    cfg = _base_config()
    cfg["vad"]["follow_up_s"] = 6.0
    svc = VoiceService(
        platform=plat,
        wake=FakeWake([0.85]),
        vad=FakeVad([0.8, 0.8, 0.05, 0.05, 0.05, 0.05, 0.8, 0.8, 0.05, 0.05, 0.05, 0.05]),
        stt=BoomOnSecondStt([TranscriptPair(ta="", en="Open Firefox")]),
        tts=FakeTts(),
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat),
        safety=SafetyGate(plat),
        speaker=FakeSpeaker(),
        owner_voiceprint=_owner_vp(),
        config=cfg,
        on_event=events.append,
    )

    svc.feed_frame(_frame())
    assert _feed_until_reply(svc, amp=0.25) is not None
    assert svc.in_follow_up is True

    # Second turn raises inside STT -> recovers cleanly to IDLE.
    for _ in range(6):
        svc.feed_frame(_frame(0.25))
    assert svc.state == AssistantState.IDLE
    assert svc.in_follow_up is False
    assert any(e.type == "error" and "stt boom" in e.payload.get("message", "") for e in events)
    assert ("resume_media", (("spotify",),)) in plat.calls
    assert plat.calls[-1] == ("set_self_priority", (Priority.BACKGROUND,))

    # 2. Confirmation turn always finishes to IDLE even when follow_up_s > 0.
    plat2 = FakePlatform()
    svc2 = VoiceService(
        platform=plat2,
        wake=FakeWake([0.90]),
        vad=FakeVad([0.8, 0.8, 0.05, 0.05, 0.05, 0.05, 0.8, 0.8, 0.05, 0.05, 0.05, 0.05]),
        stt=SequenceStt(
            [
                TranscriptPair(ta="", en="Restart the computer"),
                TranscriptPair(ta="", en="no"),
            ]
        ),
        tts=FakeTts(),
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat2),
        safety=SafetyGate(plat2),
        speaker=FakeSpeaker(owner_amplitude=0.25),
        owner_voiceprint=_owner_vp(),
        config=cfg,
    )
    svc2.feed_frame(_frame())
    assert _feed_until_reply(svc2, amp=0.25) is not None
    assert svc2.state == AssistantState.CONFIRMING
    assert svc2.in_follow_up is False
    assert _feed_until_reply(svc2, amp=0.25) is not None
    assert svc2.state == AssistantState.IDLE
    assert svc2.in_follow_up is False


def test_follow_up_tamil_command_with_english_thank_you_is_not_dismissed():
    plat = FakePlatform()
    wake = FakeWake([0.85])
    vad = FakeVad([0.8, 0.8, 0.05, 0.05, 0.05, 0.05, 0.8, 0.8, 0.05, 0.05, 0.05, 0.05])
    stt = SequenceStt(
        [
            TranscriptPair(ta="", en="Open Firefox"),
            TranscriptPair(ta="குரோம் ஓபன் பண்ணு", en="thank you"),
        ]
    )
    cfg = _base_config()
    cfg["vad"]["follow_up_s"] = 6.0

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=FakeTts(),
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat),
        safety=SafetyGate(plat),
        speaker=FakeSpeaker(),
        owner_voiceprint=_owner_vp(),
        config=cfg,
    )

    svc.feed_frame(_frame())
    assert _feed_until_reply(svc, amp=0.25) is not None
    assert svc.in_follow_up is True

    reply2 = _feed_until_reply(svc, amp=0.25)
    assert reply2 is not None
    assert ("open_app", ("chrome",)) in plat.calls
    assert svc.state == AssistantState.LISTENING
    assert svc.in_follow_up is True


def test_cmd_run_drains_mic_on_wake_and_each_follow_up_turn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    from vela import config as config_mod
    from vela import platform as platform_mod
    from vela.audio import capture as capture_mod
    from vela.audio import playback as playback_mod
    from vela.audio import vad as vad_mod
    from vela.audio import wake as wake_mod
    from vela.service import ipc as ipc_mod
    from vela.speech import speaker as speaker_mod
    from vela.speech import stt as stt_mod
    from vela.speech import tts as tts_mod

    plat = FakePlatform()
    # 1 wake frame + 6 frames (Turn 1) + 6 frames (Turn 2) + 1 follow-up frame, then Ctrl+C.
    wake_inst = FakeWake([0.90])
    vad_inst = FakeVad(
        [
            0.8,
            0.8,
            0.05,
            0.05,
            0.05,
            0.05,
            0.8,
            0.8,
            0.05,
            0.05,
            0.05,
            0.05,
            0.02,
        ]
    )
    stt_inst = SequenceStt(
        [
            TranscriptPair(ta="", en="Open Firefox"),
            TranscriptPair(ta="", en="Turn volume up"),
        ]
    )
    tts_inst = FakeTts()

    class _FakeIpc:
        def __init__(self, _path: Path) -> None:
            pass

        def start(self) -> int:
            return 45678

        def broadcast(self, _ev: ServiceEvent) -> None:
            return None

        def stop(self) -> None:
            return None

    class _FakeMic:
        def __init__(self, device=None) -> None:  # noqa: ARG002
            self.drain_calls: list[int] = []
            self.frames_read = 0

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            return None

        def drain(self) -> None:
            self.drain_calls.append(self.frames_read)

        def read_frame(self, timeout: float = 0.25) -> np.ndarray:  # noqa: ARG002
            if self.frames_read >= 14:
                raise KeyboardInterrupt
            self.frames_read += 1
            return _frame(0.1)

    mic_holder: list[_FakeMic] = []

    def _make_mic(device=None) -> _FakeMic:
        m = _FakeMic(device=device)
        mic_holder.append(m)
        return m

    cfg = _base_config()
    cfg["audio"] = {"input_device": "", "output_device": "", "pause_media_while_listening": True}
    cfg["speech"]["tts_voice"] = "en_US-lessac-medium"
    cfg["vad"]["follow_up_s"] = 6.0

    monkeypatch.setattr(config_mod, "load_config", lambda: cfg)
    monkeypatch.setattr(config_mod, "user_config_dir", lambda: tmp_path)
    monkeypatch.setattr(platform_mod, "get_platform", lambda: plat)
    monkeypatch.setattr(capture_mod, "MicStream", _make_mic)
    monkeypatch.setattr(playback_mod, "play_audio", lambda *_a, **_kw: None)
    monkeypatch.setattr(wake_mod, "OnnxWakeWordDetector", lambda *_a, **_kw: wake_inst)
    monkeypatch.setattr(vad_mod, "SileroVad", lambda *_a, **_kw: vad_inst)
    monkeypatch.setattr(stt_mod, "DualRecognizer", lambda *_a, **_kw: stt_inst)
    monkeypatch.setattr(tts_mod, "EnglishTts", lambda *_a, **_kw: tts_inst)
    monkeypatch.setattr(speaker_mod, "WeSpeakerVerifier", lambda *_a, **_kw: FakeSpeaker())
    monkeypatch.setattr(ipc_mod, "IpcServer", _FakeIpc)

    rc = cli_mod.main(["run", "--models-dir", str(tmp_path)])
    assert rc == 0
    assert len(mic_holder) == 1
    # Drained exactly 3 times: frame 1 (IDLE->LISTENING chime), frame 7 (Turn 1 TTS->follow-up),
    # frame 13 (Turn 2 TTS->follow-up). Never drained during mid-utterance listening frames!
    assert mic_holder[0].drain_calls == [1, 7, 13]
    out = capsys.readouterr().out
    assert "follow_up=6.0s" in out
    assert "[follow-up]" in out


def test_default_config_sets_10s_no_speech_and_follow_up_timeouts():
    from vela.config import load_config

    cfg = load_config()
    assert cfg["vad"]["no_speech_timeout_s"] == pytest.approx(10.0)
    assert cfg["vad"]["follow_up_s"] == pytest.approx(10.0)


def test_voice_service_no_speech_10s_timeout_returns_cleanly_to_idle():
    from vela.config import load_config

    cfg = load_config()
    plat = FakePlatform()
    wake = FakeWake([0.90])
    # 312 frames at 32 ms/frame = 9.984 s (~10.0 s no-speech timeout)
    expected_frames = round((10.0 * 1000.0) / ((VAD_FRAME_SAMPLES * 1000.0) / 16000.0))
    vad = FakeVad([0.02] * (expected_frames + 5))
    stt = SequenceStt([])
    tts = FakeTts()
    events: list[ServiceEvent] = []

    svc = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat),
        safety=SafetyGate(plat),
        speaker=FakeSpeaker(),
        owner_voiceprint=_owner_vp(),
        config=cfg,
        on_event=events.append,
    )
    assert svc.no_speech_timeout_s == pytest.approx(10.0)
    assert svc.follow_up_s == pytest.approx(10.0)

    # Wake -> enters LISTENING with ~10s countdown.
    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.LISTENING
    assert svc.listening_countdown_s == pytest.approx(
        expected_frames * (VAD_FRAME_SAMPLES / 16000.0)
    )

    # First (expected_frames - 1) silence frames stay in LISTENING.
    for _ in range(expected_frames - 1):
        assert svc.feed_frame(_frame(0.0)) is None
        assert svc.state == AssistantState.LISTENING

    # Final silence frame hits 10s no_speech_timeout_s -> cleanly returns to IDLE.
    assert svc.feed_frame(_frame(0.0)) is None
    assert svc.state == AssistantState.IDLE
    assert svc.in_follow_up is False
    assert stt.calls == 0
    assert tts.spoken == []
    assert ("resume_media", (("spotify",),)) in plat.calls
    assert plat.calls[-1] == ("set_self_priority", (Priority.BACKGROUND,))
    assert any(e.type == "transcript" and e.payload.get("empty") is True for e in events)
    assert events[-1].type == "state" and events[-1].state == AssistantState.IDLE

    # Omitting no_speech_timeout_s from config preserves the 5.0 s fallback.
    svc_fallback = VoiceService(
        platform=FakePlatform(),
        wake=FakeWake([]),
        vad=FakeVad([]),
        stt=SequenceStt([]),
        tts=FakeTts(),
        play_audio=lambda _w, _s: None,
        config={"vad": {}},
    )
    assert svc_fallback.no_speech_timeout_s == pytest.approx(5.0)


def test_handle_ipc_command_dismiss_exits_listening_follow_up_and_confirming_to_idle():
    # 1. Dismiss during initial post-wake LISTENING aborts cleanly to IDLE.
    plat = FakePlatform()
    events: list[ServiceEvent] = []
    stt = SequenceStt([TranscriptPair(ta="", en="Open Firefox")])
    tts = FakeTts()
    cfg = _base_config()
    cfg["vad"]["no_speech_timeout_s"] = 10.0
    cfg["vad"]["follow_up_s"] = 10.0

    svc = VoiceService(
        platform=plat,
        wake=FakeWake([0.90]),
        vad=FakeVad([0.02] * 20),
        stt=stt,
        tts=tts,
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat),
        safety=SafetyGate(plat),
        speaker=FakeSpeaker(),
        owner_voiceprint=_owner_vp(),
        config=cfg,
        on_event=events.append,
    )

    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.LISTENING

    ack = svc.handle_ipc_command({"cmd": "dismiss"})
    assert ack["type"] == "ack"
    assert ack["cmd"] == "dismiss"
    assert ack["ok"] is True
    assert ack["queued"] is True

    # Consumed on next audio frame -> cleanly returns to IDLE without calling STT/TTS.
    assert svc.feed_frame(_frame()) is None
    assert svc.state == AssistantState.IDLE
    assert svc.in_follow_up is False
    assert stt.calls == 0
    assert tts.spoken == []
    assert ("resume_media", (("spotify",),)) in plat.calls
    assert plat.calls[-1] == ("set_self_priority", (Priority.BACKGROUND,))

    # Dismissing when already IDLE is an idempotent no-op and clears any queued wake.
    svc.handle_ipc_command({"cmd": "trigger_wake"})
    idle_ack = svc.handle_ipc_command({"cmd": "dismiss"})
    assert idle_ack["ok"] is True
    assert idle_ack["queued"] is False
    assert idle_ack["state"] == "idle"
    assert svc.consume_pending_wake() is False
    assert svc.state == AssistantState.IDLE

    # 2. Dismiss during post-reply follow-up exits LISTENING(follow_up) back to IDLE.
    plat2 = FakePlatform()
    svc2 = VoiceService(
        platform=plat2,
        wake=FakeWake([0.90]),
        vad=FakeVad([0.8, 0.8, 0.05, 0.05, 0.05, 0.05, 0.02, 0.02]),
        stt=SequenceStt([TranscriptPair(ta="", en="Open Firefox")]),
        tts=FakeTts(),
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat2),
        safety=SafetyGate(plat2),
        speaker=FakeSpeaker(),
        owner_voiceprint=_owner_vp(),
        config=cfg,
    )
    assert svc2.feed_frame(_frame()) is None
    assert _feed_until_reply(svc2, amp=0.25) is not None
    assert svc2.state == AssistantState.LISTENING
    assert svc2.in_follow_up is True

    fu_ack = svc2.handle_ipc_command({"cmd": "dismiss"})
    assert fu_ack["ok"] is True
    assert fu_ack["queued"] is True
    assert svc2.feed_frame(_frame()) is None
    assert svc2.state == AssistantState.IDLE
    assert svc2.in_follow_up is False
    assert ("resume_media", (("spotify",),)) in plat2.calls
    assert plat2.calls[-1] == ("set_self_priority", (Priority.BACKGROUND,))

    # 3. Dismiss during CONFIRMING cancels pending risky action and returns to IDLE.
    plat3 = FakePlatform()
    safety3 = SafetyGate(plat3)
    svc3 = VoiceService(
        platform=plat3,
        wake=FakeWake([0.90]),
        vad=FakeVad([0.8, 0.8, 0.05, 0.05, 0.05, 0.05, 0.02]),
        stt=SequenceStt([TranscriptPair(ta="", en="Restart the computer")]),
        tts=FakeTts(),
        play_audio=lambda _w, _s: None,
        router=CommandRouter(plat3),
        safety=safety3,
        speaker=FakeSpeaker(),
        owner_voiceprint=_owner_vp(),
        config=cfg,
    )
    assert svc3.feed_frame(_frame()) is None
    assert _feed_until_reply(svc3, amp=0.25) is not None
    assert svc3.state == AssistantState.CONFIRMING
    assert safety3.has_pending is True

    conf_ack = svc3.handle_ipc_command({"cmd": "dismiss"})
    assert conf_ack["ok"] is True
    assert conf_ack["queued"] is True
    assert svc3.feed_frame(_frame()) is None
    assert svc3.state == AssistantState.IDLE
    assert safety3.has_pending is False
    assert not any(name == "power" for name, _ in plat3.calls)


def test_muted_mic_dead_silence_emits_warning_and_notifies_once_per_episode():
    from vela.service.loop import MUTED_MIC_WARNING_MESSAGE

    plat = FakePlatform()
    events: list[ServiceEvent] = []
    svc = VoiceService(
        platform=plat,
        wake=FakeWake([]),
        vad=FakeVad([]),
        stt=SequenceStt([]),
        tts=FakeTts(),
        play_audio=lambda _w, _s: None,
        config=_base_config(),
        on_event=events.append,
    )

    # Normal room noise (even very quiet, > 1e-6) must NEVER trigger a muted-mic warning.
    for _ in range(120):
        assert svc.feed_frame(_frame(2e-6)) is None
    assert not any(e.type == "warning" for e in events)
    assert not any(name == "notify" for name, _ in plat.calls)

    # 93 dead-silent frames = 2.976 s (< 3.0 s) -> still no warning.
    for _ in range(93):
        assert svc.feed_frame(_frame(0.0)) is None
    assert not any(e.type == "warning" for e in events)
    assert not any(name == "notify" for name, _ in plat.calls)

    # 94th dead-silent frame = 3.008 s (>= 3.0 s) -> emits IPC warning AND desktop notification.
    assert svc.feed_frame(_frame(0.0)) is None
    warn_events = [e for e in events if e.type == "warning"]
    notify_calls = [args for name, args in plat.calls if name == "notify"]
    assert len(warn_events) == 1
    assert warn_events[0].state == AssistantState.IDLE
    assert warn_events[0].payload["code"] == "mic_muted"
    assert warn_events[0].payload["message"] == MUTED_MIC_WARNING_MESSAGE
    assert notify_calls == [("Vela", MUTED_MIC_WARNING_MESSAGE)]

    # Continued dead silence during the same mute episode is throttled (no repeated spam).
    for _ in range(150):
        assert svc.feed_frame(_frame(0.0)) is None
    assert len([e for e in events if e.type == "warning"]) == 1
    assert len([args for name, args in plat.calls if name == "notify"]) == 1

    # Unmuting (any frame with max_abs >= 1e-6) resets the episode.
    assert svc.feed_frame(_frame(1e-4)) is None

    # A brand-new mute episode (>= 3.0 s of dead silence) warns once again.
    for _ in range(94):
        assert svc.feed_frame(_frame(0.0)) is None
    assert len([e for e in events if e.type == "warning"]) == 2
    assert len([args for name, args in plat.calls if name == "notify"]) == 2
