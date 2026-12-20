"""Voice Activity Detection (Silero VAD ONNX) and end-of-speech utterance collector."""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Protocol

import numpy as np

VAD_FRAME_SAMPLES = 512  # 32 ms at 16 kHz
SAMPLE_RATE = 16000


class VadModel(Protocol):
    """Minimal frame-level VAD interface (easy to fake in unit tests)."""

    def probability(self, frame_512: np.ndarray) -> float: ...
    def reset(self) -> None: ...


class SileroVad:
    """Silero VAD running directly via onnxruntime (1 CPU thread)."""

    def __init__(self, model_path: Path) -> None:
        import onnxruntime as ort

        if not model_path.is_file():
            raise FileNotFoundError(
                f"Missing Silero VAD model: {model_path}. Run: python scripts/download_models.py"
            )
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self._sess = ort.InferenceSession(str(model_path), opts, providers=["CPUExecutionProvider"])
        self._h = np.zeros((2, 1, 64), dtype=np.float32)
        self._c = np.zeros((2, 1, 64), dtype=np.float32)

    def reset(self) -> None:
        self._h.fill(0.0)
        self._c.fill(0.0)

    def probability(self, frame_512: np.ndarray) -> float:
        x = np.asarray(frame_512, dtype=np.float32).ravel()
        if x.size < VAD_FRAME_SAMPLES:
            x = np.pad(x, (0, VAD_FRAME_SAMPLES - x.size))
        elif x.size > VAD_FRAME_SAMPLES:
            x = x[:VAD_FRAME_SAMPLES]
        prob, self._h, self._c = self._sess.run(None, {"x": x[None, :], "h": self._h, "c": self._c})
        return float(prob.ravel()[0])


class UtteranceCollector:
    """Collects 16 kHz audio frames after wake until end-of-speech silence or timeout."""

    def __init__(
        self,
        vad: VadModel,
        *,
        speech_threshold: float = 0.30,
        end_of_speech_ms: int = 700,
        max_command_s: float = 15.0,
        no_speech_timeout_s: float = 5.0,
        pre_roll_ms: int = 256,
    ) -> None:
        self._vad = vad
        self.speech_threshold = float(speech_threshold)
        frame_ms = (VAD_FRAME_SAMPLES * 1000.0) / SAMPLE_RATE
        self._frame_ms = frame_ms
        self._frame_s = VAD_FRAME_SAMPLES / SAMPLE_RATE
        self._end_frames = max(1, round(end_of_speech_ms / frame_ms))
        self._max_frames = max(1, round((max_command_s * 1000.0) / frame_ms))
        self._default_no_speech_frames = max(1, round((no_speech_timeout_s * 1000.0) / frame_ms))
        self._no_speech_frames = self._default_no_speech_frames
        self._pre_roll: deque[np.ndarray] = deque(maxlen=max(1, round(pre_roll_ms / frame_ms)))
        self._chunks: list[np.ndarray] = []
        self._speaking = False
        self._silence_frames = 0
        self._total_frames = 0
        self._last_prob = 0.0
        self._done = False
        self._timed_out_empty = False

    def reset(self, no_speech_timeout_s: float | None = None) -> None:
        self._vad.reset()
        self._pre_roll.clear()
        self._chunks.clear()
        self._speaking = False
        self._silence_frames = 0
        self._total_frames = 0
        self._last_prob = 0.0
        self._done = False
        self._timed_out_empty = False
        if no_speech_timeout_s is None:
            self._no_speech_frames = self._default_no_speech_frames
        else:
            self._no_speech_frames = max(1, round((no_speech_timeout_s * 1000.0) / self._frame_ms))

    @property
    def done(self) -> bool:
        return self._done

    @property
    def heard_speech(self) -> bool:
        return self._speaking

    @property
    def last_prob(self) -> float:
        return self._last_prob

    @property
    def end_of_speech_remaining_s(self) -> float:
        return max(0, self._end_frames - self._silence_frames) * self._frame_s

    @property
    def no_speech_remaining_s(self) -> float:
        return max(0, self._no_speech_frames - self._total_frames) * self._frame_s

    def feed_frame(self, frame_512: np.ndarray) -> bool:
        """Feed one 512-sample (32 ms) float32 frame. Returns True once collection ends."""
        if self._done:
            return True
        frame = np.asarray(frame_512, dtype=np.float32).ravel()
        self._total_frames += 1
        prob = self._vad.probability(frame)
        self._last_prob = float(prob)
        is_speech = prob >= self.speech_threshold

        if not self._speaking:
            self._pre_roll.append(frame.copy())
            if is_speech:
                self._speaking = True
                self._chunks.extend(self._pre_roll)
                self._pre_roll.clear()
                self._silence_frames = 0
            elif self._total_frames >= self._no_speech_frames:
                self._done = True
                self._timed_out_empty = True
        else:
            self._chunks.append(frame.copy())
            if is_speech:
                self._silence_frames = 0
            else:
                self._silence_frames += 1
                if self._silence_frames >= self._end_frames:
                    self._done = True

        if self._total_frames >= self._max_frames:
            self._done = True
            if not self._speaking:
                self._timed_out_empty = True

        return self._done

    def get_audio(self) -> np.ndarray | None:
        """Return captured float32 audio, or None if no speech was detected."""
        if self._timed_out_empty or not self._chunks:
            return None
        return np.concatenate(self._chunks).astype(np.float32)
