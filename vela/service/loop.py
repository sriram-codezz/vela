"""Voice service loop (5-state machine: idle/listening/thinking/confirming/speaking).

Coordinates wake detection, VAD utterance capture, parallel dual-STT, Phase 3
command routing + SafetyGate + owner voiceprint verification, Piper English TTS,
media pause/resume, CPU priority scaling, idle model unloading, and local IPC
broadcasts — with zero audio or transcripts written to disk.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from typing import Any

import numpy as np

from vela.audio.playback import make_beep
from vela.audio.vad import UtteranceCollector, VadModel
from vela.audio.wake import WakeDetector
from vela.brain.router import CommandRouter
from vela.platform.base import Platform, Priority
from vela.safety import SafetyGate
from vela.speech.speaker import DEFAULT_VERIFY_THRESHOLD, SpeakerVerifier
from vela.speech.stt import SpeechRecognizer, TranscriptPair
from vela.speech.tts import SpeechSynthesizer

from .ipc import IpcServer
from .state import AssistantState, ServiceEvent

AudioPlayer = Callable[[np.ndarray, int], None]
UtteranceHandler = Callable[[TranscriptPair], str]

_NO_VOICEPRINT_REPLY = (
    "No owner voiceprint is enrolled. Run vela enroll before running risky commands."
)

MUTED_MIC_EPS = 1e-6
MUTED_MIC_DURATION_S = 3.0
MUTED_MIC_WARNING_MESSAGE = (
    "Your microphone appears muted. Unmute it so Vela can hear 'Hey Jarvis'."
)

_FOLLOW_UP_DISMISS_PHRASES = frozenset(
    {
        "stop",
        "stop it",
        "stop listening",
        "cancel",
        "cancel it",
        "cancel that",
        "never mind",
        "nevermind",
        "forget it",
        "abort",
        "that's all",
        "thats all",
        "that is all",
        "go to sleep",
        "bye",
        "bye bye",
        "goodbye",
        "thank you",
        "thanks",
        "thank you vela",
        "thanks vela",
        "no thanks",
        "no thank you",
        "nothing else",
        "all done",
        "done",
        "niruthu",
        "vendam",
        "venda",
        "venam",
        "நிறுத்து",
        "வேண்டாம்",
        "வேணாம்",
        "கேன்சல்",
    }
)
_DISMISS_CLEAN_RE = re.compile(r"[^\w\s'\u0b80-\u0bff]")


def _is_dismiss_utterance(pair: TranscriptPair) -> bool:
    """Return True if either transcript is a standalone stop/cancel/bye/thanks phrase."""
    for text in (pair.en, pair.ta):
        cleaned = " ".join(_DISMISS_CLEAN_RE.sub(" ", text.casefold()).split())
        if cleaned and cleaned in _FOLLOW_UP_DISMISS_PHRASES:
            return True
    return False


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
        router: CommandRouter | None = None,
        safety: SafetyGate | None = None,
        speaker: SpeakerVerifier | None = None,
        owner_voiceprint: np.ndarray | None = None,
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
        owner_cfg = cfg.get("owner", {})
        llm_cfg = cfg.get("llm", {})

        self._router = router
        if safety is not None:
            self._safety: SafetyGate | None = safety
        elif router is not None:
            langs = tuple(speech_cfg.get("languages", ("ta", "en")))
            self._safety = SafetyGate(
                platform,
                shell_enabled=bool(llm_cfg.get("shell_commands", False)),
                languages=langs,
                clock=clock,
            )
        else:
            self._safety = None
        self._speaker = speaker
        self._owner_voiceprint = owner_voiceprint
        self.speaker_threshold = float(
            owner_cfg.get("voiceprint_threshold", DEFAULT_VERIFY_THRESHOLD)
        )

        self.wake_threshold = float(wake_cfg.get("threshold", 0.35))
        self.pause_media = bool(audio_cfg.get("pause_media_while_listening", True))
        self.muted_mic_warn_s = max(
            0.0, float(audio_cfg.get("muted_mic_warn_s", MUTED_MIC_DURATION_S))
        )
        self.unload_after_idle_s = float(speech_cfg.get("unload_after_idle_s", 180))
        self.follow_up_s = max(0.0, float(vad_cfg.get("follow_up_s", 0.0)))
        self.no_speech_timeout_s = max(0.0, float(vad_cfg.get("no_speech_timeout_s", 5.0)))
        self._collector = UtteranceCollector(
            vad,
            speech_threshold=float(vad_cfg.get("speech_threshold", 0.30)),
            end_of_speech_ms=int(vad_cfg.get("end_of_speech_ms", 700)),
            max_command_s=float(vad_cfg.get("max_command_s", 15)),
            no_speech_timeout_s=self.no_speech_timeout_s,
        )

        self.state = AssistantState.IDLE
        self.in_follow_up: bool = False
        self.last_wake_score = 0.0
        self.last_vad_prob = 0.0
        self._paused_players: list[str] = []
        self._last_activity = self._clock()
        self._wake_beep = make_beep()
        self._audio_level_frame_counter = 0
        self._dead_silent_s: float = 0.0
        self._mic_muted_warned: bool = False
        self._pending_wake = threading.Event()
        self._pending_dismiss = threading.Event()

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

    def _speak(self, text: str | None, *, set_speaking_state: bool = True) -> None:
        if not text:
            return
        if set_speaking_state:
            self._set_state(AssistantState.SPEAKING)
        self._emit("reply", text=text)
        wav, sr = self._tts.synthesize(text)
        if wav.size == 0:
            self._emit("error", message="TTS produced empty audio; nothing to play.")
            return
        self._emit("audio_level", level=0.75)
        try:
            self._play(wav, sr)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if not msg.lower().startswith("audio playback failed"):
                msg = f"Audio playback failed: {msg}"
            self._emit("error", message=msg)
        finally:
            self._emit("audio_level", level=0.0)

    def handle_ipc_command(self, cmd: dict[str, Any]) -> dict[str, Any]:
        """Handle a command sent by a local UI client over IPC (runs on IPC thread)."""
        action = str(cmd.get("cmd", "")).strip().lower()
        if action == "status":
            return {
                "type": "status",
                "ok": True,
                "state": self.state.value,
                "in_follow_up": self.in_follow_up,
                "clients": self._ipc.client_count if self._ipc is not None else 0,
            }
        if action == "trigger_wake":
            if self.state != AssistantState.IDLE:
                return {
                    "type": "ack",
                    "cmd": "trigger_wake",
                    "ok": False,
                    "queued": False,
                    "reason": "not_idle",
                    "state": self.state.value,
                }
            self._pending_wake.set()
            return {
                "type": "ack",
                "cmd": "trigger_wake",
                "ok": True,
                "queued": True,
                "state": self.state.value,
            }
        if action == "dismiss":
            self._pending_wake.clear()
            if self.state == AssistantState.IDLE:
                return {
                    "type": "ack",
                    "cmd": "dismiss",
                    "ok": True,
                    "queued": False,
                    "state": self.state.value,
                }
            self._pending_dismiss.set()
            return {
                "type": "ack",
                "cmd": "dismiss",
                "ok": True,
                "queued": True,
                "state": self.state.value,
            }
        return {
            "type": "error",
            "ok": False,
            "error": f"unknown command: {action or '<empty>'}",
            "state": self.state.value,
        }

    def consume_pending_wake(self) -> bool:
        """Consume a queued IPC wake request on the main audio loop thread."""
        if not self._pending_wake.is_set():
            return False
        self._pending_wake.clear()
        return self.trigger_wake()

    def consume_pending_dismiss(self) -> bool:
        """Consume a queued IPC dismiss request on the main audio loop thread."""
        if not self._pending_dismiss.is_set():
            return False
        self._pending_dismiss.clear()
        return self.dismiss()

    def dismiss(self) -> bool:
        """Abort active listening/follow-up/confirmation and return cleanly to IDLE."""
        self._pending_wake.clear()
        self._pending_dismiss.clear()
        if self.state == AssistantState.IDLE:
            return False
        self._collector.reset()
        self._finish_turn()
        return True

    def trigger_wake(self) -> bool:
        """Transition IDLE -> LISTENING unless screen is locked."""
        if self.state != AssistantState.IDLE:
            return False
        if self._platform.is_screen_locked():
            self._emit("ignored", reason="screen_locked")
            return False

        self._pending_dismiss.clear()
        self._last_activity = self._clock()
        self._platform.set_self_priority(Priority.ACTIVE)
        if self.pause_media:
            self._paused_players = self._platform.pause_media_for_listening()
        else:
            self._paused_players = []
        self._stt.preload_async()
        self.in_follow_up = False
        self._collector.reset()
        self._audio_level_frame_counter = 0
        self.last_vad_prob = 0.0
        self._set_state(AssistantState.LISTENING)
        try:
            self._play(*self._wake_beep)
        except Exception as exc:  # noqa: BLE001
            self._emit("error", message=f"Wake chime playback failed: {exc}")
        return True

    def _enter_follow_up(self) -> None:
        """Stay in LISTENING for a quiet follow-up window without replaying the wake chime."""
        self.in_follow_up = True
        self._collector.reset(no_speech_timeout_s=self.follow_up_s)
        self._audio_level_frame_counter = 0
        self.last_vad_prob = 0.0
        self._last_activity = self._clock()
        self._set_state(AssistantState.LISTENING, follow_up=True)

    def _finish_turn(self) -> None:
        try:
            if self._safety is not None:
                self._safety.cancel_pending()
            if self._paused_players:
                self._platform.resume_media(self._paused_players)
                self._paused_players = []
        finally:
            self.in_follow_up = False
            self._pending_dismiss.clear()
            self._platform.set_self_priority(Priority.BACKGROUND)
            self._wake.reset()
            self._audio_level_frame_counter = 0
            self.last_vad_prob = 0.0
            self._last_activity = self._clock()
            self._set_state(AssistantState.IDLE)

    def _process_confirmation(self, audio: np.ndarray | None) -> str | None:
        """Verify owner voiceprint and resolve a pending risky/shell action."""
        reply: str | None = None
        try:
            assert self._safety is not None
            if self._owner_voiceprint is None or self._speaker is None:
                self._safety.cancel_pending()
                reply = _NO_VOICEPRINT_REPLY
                self._speak(reply)
                return reply

            if audio is None or audio.size == 0:
                self._emit("transcript", ta="", en="", empty=True)
                outcome = self._safety.confirm("", "", is_owner_voice=False)
                self._emit(
                    "confirmation",
                    approved=outcome.approved,
                    executed=outcome.executed,
                    reason=outcome.reason,
                    is_owner_voice=False,
                    speaker_score=0.0,
                )
                reply = outcome.reply
                self._speak(reply)
                return reply

            self._set_state(AssistantState.THINKING)
            pair = self._stt.transcribe(audio, 16000)
            self._emit("transcript", ta=pair.ta, en=pair.en, latency_s=round(pair.latency_s, 3))

            is_owner, score = self._speaker.verify(
                audio,
                self._owner_voiceprint,
                threshold=self.speaker_threshold,
                sample_rate=16000,
            )
            outcome = self._safety.confirm(pair.en, pair.ta, is_owner_voice=is_owner)
            self._emit(
                "confirmation",
                approved=outcome.approved,
                executed=outcome.executed,
                reason=outcome.reason,
                is_owner_voice=is_owner,
                speaker_score=round(score, 4),
            )
            reply = outcome.reply
            self._speak(reply)
        except Exception as exc:  # noqa: BLE001
            if self._safety is not None:
                self._safety.cancel_pending()
            self._emit("error", message=str(exc))
        finally:
            self._finish_turn()
        return reply

    def process_audio(self, audio: np.ndarray | None) -> str | None:
        """Run THINKING -> (CONFIRMING | SPEAKING -> (LISTENING follow-up | IDLE)) for a turn."""
        if self.state == AssistantState.CONFIRMING and self._safety is not None:
            return self._process_confirmation(audio)

        reply: str | None = None
        was_follow_up = self.in_follow_up
        self.in_follow_up = False
        stay_active = False
        try:
            if audio is None or audio.size == 0:
                if was_follow_up:
                    self._emit("transcript", ta="", en="", empty=True, follow_up=True)
                else:
                    self._emit("transcript", ta="", en="", empty=True)
                return None

            self._set_state(AssistantState.THINKING)
            pair = self._stt.transcribe(audio, 16000)
            self._emit("transcript", ta=pair.ta, en=pair.en, latency_s=round(pair.latency_s, 3))

            has_transcript = bool(pair.en.strip() or pair.ta.strip())
            dismissed = False
            entering_confirming = False

            if self._router is not None and self._safety is not None:
                route = self._router.route(pair)
                self._emit(
                    "route",
                    intent=route.intent,
                    risk=route.risk.value,
                    matched=route.matched,
                )
                if not route.matched and _is_dismiss_utterance(pair):
                    dismissed = True
                    reply = "Okay."
                    self._speak(reply)
                else:
                    outcome = self._safety.evaluate(route)
                    if outcome.needs_confirmation:
                        if self._owner_voiceprint is None or self._speaker is None:
                            self._safety.cancel_pending()
                            reply = _NO_VOICEPRINT_REPLY
                            self._speak(reply)
                            dismissed = True
                        else:
                            reply = outcome.reply
                            entering_confirming = True
                            self._set_state(
                                AssistantState.CONFIRMING,
                                intent=route.intent,
                                description=route.description,
                                prompt=reply,
                            )
                            self._speak(reply, set_speaking_state=False)
                            self._collector.reset()
                            self._audio_level_frame_counter = 0
                            self.last_vad_prob = 0.0
                            self._last_activity = self._clock()
                    else:
                        reply = outcome.reply
                        self._speak(reply)
                        if route.intent in ("control.cancel", "system.power") or outcome.blocked:
                            dismissed = True
            else:
                reply = self._handler(pair)
                self._speak(reply)
                if _is_dismiss_utterance(pair):
                    dismissed = True

            if self._pending_dismiss.is_set():
                self._pending_dismiss.clear()
                dismissed = True
                if entering_confirming:
                    entering_confirming = False
                    if self._safety is not None:
                        self._safety.cancel_pending()

            if entering_confirming:
                stay_active = True
            elif (
                self.follow_up_s > 0.0
                and has_transcript
                and bool(reply)
                and not dismissed
                and not self._platform.is_screen_locked()
            ):
                self._enter_follow_up()
                stay_active = True
        except Exception as exc:  # noqa: BLE001
            if self._safety is not None:
                self._safety.cancel_pending()
            stay_active = False
            self._emit("error", message=str(exc))
        finally:
            if not stay_active:
                self._finish_turn()
        return reply

    def _track_muted_mic(self, frame_512: np.ndarray, *, allow_warn: bool) -> None:
        """Detect continuously dead-silent mic frames while idle (warn once per mute episode)."""
        arr = np.asarray(frame_512, dtype=np.float32)
        max_abs = float(np.max(np.abs(arr))) if arr.size else 0.0
        if max_abs < MUTED_MIC_EPS:
            if not allow_warn or self.muted_mic_warn_s <= 0.0:
                return
            frame_dur_s = (arr.size / 16000.0) if arr.size else (512 / 16000.0)
            self._dead_silent_s += frame_dur_s
            if not self._mic_muted_warned and self._dead_silent_s >= self.muted_mic_warn_s:
                self._mic_muted_warned = True
                self._emit(
                    "warning",
                    code="mic_muted",
                    message=MUTED_MIC_WARNING_MESSAGE,
                )
                try:
                    self._platform.notify("Vela", MUTED_MIC_WARNING_MESSAGE)
                except Exception:  # noqa: BLE001
                    pass
        else:
            self._dead_silent_s = 0.0
            self._mic_muted_warned = False

    def feed_frame(self, frame_512: np.ndarray) -> str | None:
        """Process one 512-sample (32 ms) 16 kHz float32 mic frame.

        Returns the spoken reply string whenever a full turn finishes, else None.
        """
        if self.state == AssistantState.IDLE:
            self._pending_dismiss.clear()
            if self.consume_pending_wake():
                return None
            if self._router is not None:
                self._router.timer_manager.poll()
            score = self._wake.feed(frame_512)
            self.last_wake_score = score
            if score >= self.wake_threshold:
                self._track_muted_mic(frame_512, allow_warn=False)
                self.trigger_wake()
                return None
            self._track_muted_mic(frame_512, allow_warn=True)
            self.maybe_unload_idle()
            return None

        if self.state in (AssistantState.LISTENING, AssistantState.CONFIRMING):
            if self.consume_pending_dismiss():
                return None
            self._track_muted_mic(frame_512, allow_warn=False)
            if self._audio_level_frame_counter % 2 == 0:
                rms = float(np.sqrt(np.mean(np.square(np.asarray(frame_512, dtype=np.float32)))))
                level = min(1.0, max(0.0, rms * 10.0))
                self._emit("audio_level", level=round(level, 4))
            self._audio_level_frame_counter += 1
            done = self._collector.feed_frame(frame_512)
            self.last_vad_prob = self._collector.last_prob
            if done:
                audio = self._collector.get_audio()
                return self.process_audio(audio)
        return None

    def maybe_unload_idle(self) -> bool:
        """Free STT/TTS/speaker RAM back to <= 150 MB after unload_after_idle_s in IDLE."""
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
        if self._speaker is not None and self._speaker.is_loaded:
            self._speaker.unload()
            unloaded = True
        return unloaded
