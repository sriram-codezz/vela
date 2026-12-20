"""Streaming wake-word detection using pure onnxruntime (openWakeWord ONNX models).

Runs melspectrogram.onnx -> embedding_model.onnx -> hey_jarvis_v0.1.onnx on
16 kHz mono audio with zero dependency on tflite-runtime or openwakeword.
Single-threaded by default so idle CPU stays <= 3% of one core.
"""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Protocol

import numpy as np

CHUNK_SAMPLES = 1280  # 80 ms at 16 kHz
MEL_WINDOW = 76
MEL_STEP = 8
EMB_WINDOW = 16


class WakeDetector(Protocol):
    """Minimal interface so VoiceService can inject a fake detector in tests."""

    def feed(self, pcm_float32: np.ndarray) -> float: ...
    def reset(self) -> None: ...


class OnnxWakeWordDetector:
    """Streaming openWakeWord detector powered by onnxruntime."""

    def __init__(
        self,
        models_dir: Path,
        *,
        wake_model_rel: str = "wake/hey_jarvis_v0.1.onnx",
        threshold: float = 0.5,
        cooldown_chunks: int = 18,  # ~1.44 s after trigger
    ) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1

        def _load(rel: str):
            p = models_dir / rel
            if not p.is_file():
                raise FileNotFoundError(
                    f"Missing wake model: {p}. Run: python scripts/download_models.py"
                )
            return ort.InferenceSession(str(p), opts, providers=["CPUExecutionProvider"])

        self._mel = _load("wake/melspectrogram.onnx")
        self._emb = _load("wake/embedding_model.onnx")
        self._ww = _load(wake_model_rel)
        self._mel_in = self._mel.get_inputs()[0].name
        self._emb_in = self._emb.get_inputs()[0].name
        self._ww_in = self._ww.get_inputs()[0].name

        self.threshold = float(threshold)
        self._cooldown_chunks = int(cooldown_chunks)
        self._cooldown = 0
        self._audio_buf = np.zeros(0, dtype=np.float32)
        self._audio_tail = np.zeros(160 * 3, dtype=np.float32)
        self._mel_buf: deque[np.ndarray] = deque(maxlen=MEL_WINDOW + 32)
        self._mel_pending = 0
        self._emb_buf: deque[np.ndarray] = deque(maxlen=EMB_WINDOW)

    def reset(self) -> None:
        self._cooldown = 0
        self._audio_buf = np.zeros(0, dtype=np.float32)
        self._audio_tail = np.zeros(160 * 3, dtype=np.float32)
        self._mel_buf.clear()
        self._mel_pending = 0
        self._emb_buf.clear()

    def _step_80ms(self, chunk_1280: np.ndarray) -> float:
        # openWakeWord expects int16-scaled float32 samples with 480-sample overlap.
        scaled = np.clip(chunk_1280, -1.0, 1.0) * 32767.0
        window = np.concatenate([self._audio_tail, scaled])[None, :].astype(np.float32)
        self._audio_tail = scaled[-480:].copy()

        mel_out = self._mel.run(None, {self._mel_in: window})[0]
        mel_frames = np.squeeze(mel_out)
        if mel_frames.ndim == 1:
            mel_frames = mel_frames[None, :]
        mel_frames = mel_frames / 10.0 + 2.0
        # Take the newest 8 frames corresponding to the 1280 new samples.
        new_frames = mel_frames[-MEL_STEP:]
        for frame in new_frames:
            self._mel_buf.append(frame)
        self._mel_pending += len(new_frames)

        score = 0.0
        if len(self._mel_buf) >= MEL_WINDOW and self._mel_pending >= MEL_STEP:
            self._mel_pending = 0
            mel_win = np.array(list(self._mel_buf)[-MEL_WINDOW:], dtype=np.float32)
            emb = self._emb.run(None, {self._emb_in: mel_win[None, :, :, None]})[0]
            self._emb_buf.append(np.squeeze(emb).astype(np.float32))
            if len(self._emb_buf) == EMB_WINDOW:
                emb_seq = np.stack(list(self._emb_buf), axis=0)[None, :, :]
                raw = self._ww.run(None, {self._ww_in: emb_seq})[0]
                score = float(raw.ravel()[0])

        if self._cooldown > 0:
            self._cooldown -= 1
            return 0.0
        if score >= self.threshold:
            self._cooldown = self._cooldown_chunks
        return score

    def feed(self, pcm_float32: np.ndarray) -> float:
        """Feed arbitrary-length 16 kHz float32 audio in [-1, 1]; return max wake score."""
        arr = np.asarray(pcm_float32, dtype=np.float32).ravel()
        if arr.size == 0:
            return 0.0
        self._audio_buf = np.concatenate([self._audio_buf, arr])
        best = 0.0
        while self._audio_buf.size >= CHUNK_SAMPLES:
            chunk = self._audio_buf[:CHUNK_SAMPLES]
            self._audio_buf = self._audio_buf[CHUNK_SAMPLES:]
            score = self._step_80ms(chunk)
            if score > best:
                best = score
        return best
