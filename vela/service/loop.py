"""Phase 2 voice service loop (5-state machine: idle/listening/thinking/confirming/speaking).

Coordinates wake detection, VAD utterance capture, parallel dual-STT, Piper
English TTS, media pause/resume, CPU priority scaling, idle model unloading,
and local IPC broadcasts — with zero audio or transcripts written to disk.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import numpy as np

from vela.audio.playback import make_beep
from vela.audio.vad import UtteranceCollector, VadModel
from vela.audio.wake import WakeDetector
from vela.platform.base import Platform, Priority
from vela.speech.stt import SpeechRecognizer, TranscriptPair
from vela.speech.tts import SpeechSynthesizer

from .ipc import IpcServer
from .state import AssistantState, ServiceEvent

AudioPlayer = Callable[[np.ndarray, int], None]
UtteranceHandler = Callable[[TranscriptPair], str]


def echo_handler(pair: TranscriptPair) -> str:
    """Phase 2 default handler: repeat back what Vela understood, in English."""
    if pair.best_english:
        return f"You said: {pair.best_english}"
    if pair.ta.strip():
        return "I heard Tamil speech, but could not transcribe it in English."
    return "I didn't catch that."


class VoiceService:
    """Core background voice loop. Purely injectable for deterministic tests."""

    def __init__(
        self,
        *,
        platform: Platform,
        wake: WakeDetector,
        vad: VadModel,
        stt: SpeechRecognizer,
        tts: SpeechSynthesizer,
        play_audio: AudioPlayer,
        handler: UtteranceHandler = echo_handler,
        ipc: IpcServer | None = None,
        config: dict[str, Any] | None = None,
        on_event: Callable[[ServiceEvent], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._platform = platform
        self._wake = wake
        self._vad = vad
        self._stt = stt
        self._tts = tts
        self._play = play_audio
        self._handler = handler
        self._ipc = ipc
        self._on_event = on_event
        self._clock = clock

        cfg = config or {}
        wake_cfg = cfg.get("wake", {})
        vad_cfg = cfg.get("vad", {})
        speech_cfg = cfg.get("speech", {})
        audio_cfg = cfg.get("audio", {})

        self.wake_threshold = float(wake_cfg.get("threshold", 0.35))
        self.pause_media = bool(audio_cfg.get("pause_media_while_listening", True))
        self.unload_after_idle_s = float(speech_cfg.get("unload_after_idle_s", 180))
        self._collector = UtteranceCollector(
            vad,
            speech_threshold=float(vad_cfg.get("speech_threshold", 0.30)),
            end_of_speech_ms=int(vad_cfg.get("end_of_speech_ms", 700)),
            max_command_s=float(vad_cfg.get("max_command_s", 15)),
        )

        self.state = AssistantState.IDLE
        self.last_wake_score = 0.0
        self.last_vad_prob = 0.0
        self._paused_players: list[str] = []
        self._last_activity = self._clock()
        self._wake_beep = make_beep()

    @property
    def vad_threshold(self) -> float:
        return self._collector.speech_threshold

    @property
    def heard_speech(self) -> bool:
        return self._collector.heard_speech

    @property
    def listening_countdown_s(self) -> float:
        if self._collector.heard_speech:
            return self._collector.end_of_speech_remaining_s
        return self._collector.no_speech_remaining_s

    def _emit(self, event_type: str, **payload: Any) -> None:
        ev = ServiceEvent(type=event_type, state=self.state, payload=payload)
        if self._ipc is not None:
            self._ipc.broadcast(ev)
        if self._on_event is not None:
            self._on_event(ev)

    def _set_state(self, new_state: AssistantState, **payload: Any) -> None:
        self.state = new_state
        self._emit("state", **payload)

    def trigger_wake(self) -> bool:
        """Transition IDLE -> LISTENING unless screen is locked."""
        if self.state != AssistantState.IDLE:
            return False
        if self._platform.is_screen_locked():
            self._emit("ignored", reason="screen_locked")
            return False

        self._last_activity = self._clock()
        self._platform.set_self_priority(Priority.ACTIVE)
        if self.pause_media:
            self._paused_players = self._platform.pause_media_for_listening()
        else:
            self._paused_players = []
        self._stt.preload_async()
        self._collector.reset()
        self.last_vad_prob = 0.0
        self._set_state(AssistantState.LISTENING)
        try:
            self._play(*self._wake_beep)
        except Exception as exc:  # noqa: BLE001
            self._emit("error", message=f"Wake chime playback failed: {exc}")
        return True

    def _finish_turn(self) -> None:
        try:
            if self._paused_players:
                self._platform.resume_media(self._paused_players)
                self._paused_players = []
        finally:
            self._platform.set_self_priority(Priority.BACKGROUND)
            self._wake.reset()
            self.last_vad_prob = 0.0
            self._last_activity = self._clock()
            self._set_state(AssistantState.IDLE)

    def process_audio(self, audio: np.ndarray | None) -> str | None:
        """Run THINKING -> SPEAKING -> IDLE for a captured utterance."""
        reply: str | None = None
        try:
            if audio is None or audio.size == 0:
                self._emit("transcript", ta="", en="", empty=True)
                return None

            self._set_state(AssistantState.THINKING)
            pair = self._stt.transcribe(audio, 16000)
            self._emit("transcript", ta=pair.ta, en=pair.en, latency_s=round(pair.latency_s, 3))
            reply = self._handler(pair)
            if reply:
                self._set_state(AssistantState.SPEAKING)
                self._emit("reply", text=reply)
                wav, sr = self._tts.synthesize(reply)
                if wav.size == 0:
                    self._emit("error", message="TTS produced empty audio; nothing to play.")
                else:
                    try:
                        self._play(wav, sr)
                    except Exception as exc:  # noqa: BLE001
                        msg = str(exc)
                        if not msg.lower().startswith("audio playback failed"):
                            msg = f"Audio playback failed: {msg}"
                        self._emit("error", message=msg)
        except Exception as exc:  # noqa: BLE001
            self._emit("error", message=str(exc))
        finally:
            self._finish_turn()
        return reply

    def feed_frame(self, frame_512: np.ndarray) -> str | None:
        """Process one 512-sample (32 ms) 16 kHz float32 mic frame.

        Returns the spoken reply string whenever a full turn finishes, else None.
        """
        if self.state == AssistantState.IDLE:
            score = self._wake.feed(frame_512)
            self.last_wake_score = score
            if score >= self.wake_threshold:
                self.trigger_wake()
                return None
            self.maybe_unload_idle()
            return None

        if self.state == AssistantState.LISTENING:
            done = self._collector.feed_frame(frame_512)
            self.last_vad_prob = self._collector.last_prob
            if done:
                audio = self._collector.get_audio()
                return self.process_audio(audio)
        return None

    def maybe_unload_idle(self) -> bool:
        """Free STT/TTS RAM back to <= 150 MB after unload_after_idle_s in IDLE."""
        if self.state != AssistantState.IDLE:
            return False
        if (self._clock() - self._last_activity) < self.unload_after_idle_s:
            return False
        unloaded = False
        if self._stt.is_loaded:
            self._stt.unload()
            unloaded = True
        if self._tts.is_loaded:
            self._tts.unload()
            unloaded = True
        return unloaded
