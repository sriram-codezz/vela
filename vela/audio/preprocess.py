"""Pure-NumPy audio cleanup for laptop microphones.

Phase 1 recordings on AMD Mendocino DMIC / analog headset mics showed:
- +0.03 constant DC offset
- 60-90% of signal energy below 100 Hz (fan / AC hum)
- ~33-sample clipping click at t=0 when opening the capture stream

Cleaning these before STT improves accuracy without adding runtime dependencies.
"""

from __future__ import annotations

import numpy as np


def clean_speech_audio(
    audio: np.ndarray,
    sample_rate: int = 16000,
    *,
    highpass_hz: float = 120.0,
    target_peak: float = 0.85,
    max_gain: float = 10.0,
) -> np.ndarray:
    """Trim hardware open-stream click, strip DC/sub-120 Hz rumble, and normalize."""
    x = np.asarray(audio, dtype=np.float32)
    if x.ndim > 1:
        x = x.mean(axis=1)
    if x.size == 0:
        return x

    # Trim initial 40 ms if a hardware open-stream click clipped in the first 30 ms.
    click_window = int(0.03 * sample_rate)
    trim_samples = int(0.04 * sample_rate)
    if x.size > trim_samples * 2 and float(np.max(np.abs(x[:click_window]))) > 0.9:
        x = x[trim_samples:]

    # Remove DC offset.
    x = x - float(np.mean(x))

    # Zero-phase 4th-order Butterworth-like high-pass filter via real FFT.
    if highpass_hz > 0 and x.size >= 32:
        spec = np.fft.rfft(x)
        freqs = np.fft.rfftfreq(x.size, d=1.0 / sample_rate)
        hp = 1.0 / np.sqrt(1.0 + (highpass_hz / np.maximum(freqs, 1e-6)) ** 8)
        hp[0] = 0.0
        x = np.fft.irfft(spec * hp, n=x.size).astype(np.float32)

    # Gentle peak normalization for quiet microphones without boosting silence.
    peak = float(np.max(np.abs(x)))
    if peak > 1e-3:
        gain = min(max_gain, target_peak / peak)
        if gain > 1.0 or peak > target_peak:
            x = (x * gain).astype(np.float32)

    return np.ascontiguousarray(x, dtype=np.float32)


class StreamingHighPass:
    """First-order streaming high-pass filter (~130 Hz at 16 kHz for alpha=0.95).

    Strips hardware DC offset and fan hum frame-by-frame before Silero VAD and
    wake-word detection so room silence does not false-trigger VAD.
    """

    def __init__(self, alpha: float = 0.95) -> None:
        self._alpha = float(alpha)
        self._prev_x = 0.0
        self._prev_y = 0.0

    def reset(self) -> None:
        self._prev_x = 0.0
        self._prev_y = 0.0

    def process(self, frame: np.ndarray) -> np.ndarray:
        x = np.asarray(frame, dtype=np.float32).ravel()
        if x.size == 0:
            return x
        out = np.empty_like(x)
        a = self._alpha
        px = self._prev_x
        py = self._prev_y
        for i in range(x.size):
            xi = float(x[i])
            py = a * (py + xi - px)
            px = xi
            out[i] = py
        self._prev_x = px
        self._prev_y = py
        return out


def resample_mono(audio: np.ndarray, src_rate: int, dst_rate: int = 16000) -> np.ndarray:
    """Lightweight linear resampling for hardware mics that reject native 16 kHz."""
    x = np.asarray(audio, dtype=np.float32).ravel()
    if src_rate == dst_rate or x.size == 0:
        return x
    n_out = max(1, round(x.size * dst_rate / src_rate))
    src_idx = np.linspace(0.0, max(0, x.size - 1), n_out, dtype=np.float32)
    return np.interp(src_idx, np.arange(x.size, dtype=np.float32), x).astype(np.float32)
