"""Audio playback and synthesized wake/confirm chimes."""

from __future__ import annotations

import numpy as np


def make_beep(
    freq_hz: float = 880.0,
    duration_s: float = 0.11,
    sample_rate: int = 22050,
    amplitude: float = 0.22,
) -> tuple[np.ndarray, int]:
    """Generate a soft fade-in/fade-out chime (no external WAV assets needed)."""
    n = max(1, int(duration_s * sample_rate))
    t = np.arange(n, dtype=np.float32) / sample_rate
    wave = np.sin(2.0 * np.pi * freq_hz * t).astype(np.float32) * amplitude
    fade = min(n // 4, int(0.015 * sample_rate))
    if fade > 0:
        ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
        wave[:fade] *= ramp
        wave[-fade:] *= ramp[::-1]
    return wave, sample_rate


def play_audio(audio: np.ndarray, sample_rate: int, *, blocking: bool = True) -> None:
    """Play float32 mono audio via sounddevice."""
    import sounddevice as sd

    arr = np.asarray(audio, dtype=np.float32)
    if arr.size == 0:
        return
    sd.play(arr, samplerate=sample_rate, blocking=blocking)


def stop_playback() -> None:
    import sounddevice as sd

    sd.stop()
