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
