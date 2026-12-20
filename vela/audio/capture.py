"""16 kHz mono microphone capture stream with hardware click-pop warmup."""

from __future__ import annotations

import queue
from collections.abc import Iterator

import numpy as np

from .vad import SAMPLE_RATE, VAD_FRAME_SAMPLES


class MicStream:
    """Context manager yielding 512-sample (32 ms) float32 frames at 16 kHz."""

    def __init__(
        self,
        device: int | str | None = None,
        *,
        sample_rate: int = SAMPLE_RATE,
        frame_samples: int = VAD_FRAME_SAMPLES,
        warmup_frames: int = 7,  # ~224 ms skipped on open to drop hardware click pop
        max_queue: int = 200,
    ) -> None:
        self._device = device if device != "" else None
        self._sample_rate = sample_rate
        self._frame_samples = frame_samples
        self._warmup_frames = warmup_frames
        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=max_queue)
        self._stream = None
        self._seen = 0

    def __enter__(self) -> MicStream:
        import sounddevice as sd

        def callback(indata, frames, time_info, status):  # noqa: ARG001
            self._seen += 1
            if self._seen <= self._warmup_frames:
                return
            frame = indata[:, 0].copy() if indata.ndim > 1 else indata.copy()
            try:
                self._queue.put_nowait(frame)
            except queue.Full:
                pass  # drop oldest lag rather than growing memory

        self._stream = sd.InputStream(
            samplerate=self._sample_rate,
            channels=1,
            dtype="float32",
            blocksize=self._frame_samples,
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
