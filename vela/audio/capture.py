"""16 kHz mono microphone capture stream with warmup, resampling, and streaming HPF."""

from __future__ import annotations

import queue
from collections.abc import Iterator

import numpy as np

from .preprocess import StreamingHighPass, resample_mono
from .vad import SAMPLE_RATE, VAD_FRAME_SAMPLES


class MicStream:
    """Context manager yielding 512-sample (32 ms) cleaned float32 frames at 16 kHz."""

    def __init__(
        self,
        device: int | str | None = None,
        *,
        sample_rate: int = SAMPLE_RATE,
        frame_samples: int = VAD_FRAME_SAMPLES,
        warmup_frames: int = 7,  # ~224 ms skipped on open to drop hardware click pop
        highpass_alpha: float = 0.95,
        max_queue: int = 200,
    ) -> None:
        self._device = device if device != "" else None
        self._target_rate = sample_rate
        self._capture_rate = sample_rate
        self._capture_channels = 1
        self._frame_samples = frame_samples
        self._warmup_frames = warmup_frames
        self._hpf = StreamingHighPass(alpha=highpass_alpha) if highpass_alpha > 0 else None
        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=max_queue)
        self._pending = np.zeros(0, dtype=np.float32)
        self._stream = None
        self._seen = 0

    def _pick_capture_settings(self, sd) -> tuple[int, int]:
        candidates: list[tuple[int, int]] = [(self._target_rate, 1)]
        try:
            info = sd.query_devices(self._device, "input")
            nat_rate = int(round(float(info["default_samplerate"])))
            nat_ch = max(1, min(2, int(info["max_input_channels"])))
            candidates.extend([(nat_rate, 1), (nat_rate, nat_ch)])
        except Exception:  # noqa: BLE001
            pass
        for rate, ch in candidates:
            try:
                sd.check_input_settings(
                    device=self._device, channels=ch, samplerate=rate, dtype="float32"
                )
                return rate, ch
            except Exception:  # noqa: BLE001
                continue
        return self._target_rate, 1

    def __enter__(self) -> MicStream:
        import sounddevice as sd

        self._capture_rate, self._capture_channels = self._pick_capture_settings(sd)
        cap_block = max(1, round(self._frame_samples * self._capture_rate / self._target_rate))
        if self._hpf is not None:
            self._hpf.reset()
        self._pending = np.zeros(0, dtype=np.float32)
        self._seen = 0

        def callback(indata, frames, time_info, status):  # noqa: ARG001
            self._seen += 1
            if self._seen <= self._warmup_frames:
                return
            mono = indata.mean(axis=1) if indata.ndim > 1 and indata.shape[1] > 1 else indata[:, 0]
            mono = np.asarray(mono, dtype=np.float32).copy()
            if self._capture_rate != self._target_rate:
                mono = resample_mono(mono, self._capture_rate, self._target_rate)
            self._pending = np.concatenate([self._pending, mono])
            while self._pending.size >= self._frame_samples:
                chunk = self._pending[: self._frame_samples]
                self._pending = self._pending[self._frame_samples :]
                if self._hpf is not None:
                    chunk = self._hpf.process(chunk)
                try:
                    self._queue.put_nowait(chunk)
                except queue.Full:
                    pass  # drop oldest lag rather than growing memory

        self._stream = sd.InputStream(
            samplerate=self._capture_rate,
            channels=self._capture_channels,
            dtype="float32",
            blocksize=cap_block,
            device=self._device,
            callback=callback,
        )
        self._stream.start()
        return self

    def __exit__(self, *exc) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def drain(self) -> None:
        """Discard any buffered frames (e.g. audio captured while TTS was speaking)."""
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    def read_frame(self, timeout: float = 0.5) -> np.ndarray | None:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def frames(self) -> Iterator[np.ndarray]:
        while self._stream is not None:
            frame = self.read_frame(timeout=0.25)
            if frame is not None:
                yield frame
