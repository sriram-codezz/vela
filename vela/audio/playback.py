"""Audio playback and synthesized wake/confirm chimes."""

from __future__ import annotations

from typing import Any

import numpy as np

from .preprocess import resample_mono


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


def _pick_output_settings(
    sd: Any,
    sample_rate: int,
    channels: int,
    device: int | str | None,
) -> tuple[int, int]:
    """Choose a (sample_rate, channels) pair supported by the target output device."""
    candidates: list[tuple[int, int]] = [(sample_rate, channels)]
    try:
        info = sd.query_devices(device, "output")
        max_ch = int(info.get("max_output_channels", 0))
        if max_ch <= 0:
            name = info.get("name", device)
            raise RuntimeError(f"Audio output device has no output channels: {name}")
        nat_rate = int(round(float(info.get("default_samplerate", 0) or 0)))
        if nat_rate > 0:
            candidates.append((nat_rate, channels))
            if channels == 1 and max_ch >= 2:
                candidates.append((nat_rate, 2))
        if channels == 1 and max_ch >= 2:
            candidates.append((sample_rate, 2))
        for fallback_rate in (48000, 44100):
            candidates.append((fallback_rate, channels))
            if channels == 1 and max_ch >= 2:
                candidates.append((fallback_rate, 2))
    except RuntimeError:
        raise
    except Exception:  # noqa: BLE001
        pass

    seen: set[tuple[int, int]] = set()
    for rate, ch in candidates:
        if (rate, ch) in seen or rate <= 0 or ch <= 0:
            continue
        seen.add((rate, ch))
        try:
            sd.check_output_settings(device=device, channels=ch, samplerate=rate, dtype="float32")
            return rate, ch
        except Exception:  # noqa: BLE001
            continue
    return sample_rate, channels


def play_audio(
    audio: np.ndarray,
    sample_rate: int,
    *,
    blocking: bool = True,
    device: int | str | None = None,
) -> None:
    """Play float32 audio via sounddevice, adapting sample rate/channels if needed."""
    import sounddevice as sd

    if sample_rate <= 0:
        raise ValueError(f"Invalid playback sample_rate: {sample_rate}")
    arr = np.asarray(audio, dtype=np.float32)
    if arr.size == 0:
        return
    if not np.all(np.isfinite(arr)):
        arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)
    arr = np.clip(arr, -1.0, 1.0)

    dev = None if device == "" else device
    in_channels = 1 if arr.ndim == 1 else int(arr.shape[1])
    target_rate, target_ch = _pick_output_settings(sd, int(sample_rate), in_channels, dev)

    if target_rate != sample_rate:
        if arr.ndim == 1:
            arr = resample_mono(arr, int(sample_rate), target_rate)
        else:
            cols = [
                resample_mono(arr[:, c], int(sample_rate), target_rate) for c in range(in_channels)
            ]
            arr = np.column_stack(cols)
    if in_channels == 1 and target_ch == 2 and arr.ndim == 1:
        arr = np.column_stack([arr, arr])

    try:
        sd.play(arr, samplerate=target_rate, device=dev, blocking=blocking)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"Audio playback failed (device={dev!r}, rate={target_rate}, ch={target_ch}): {exc}"
        ) from exc


def stop_playback() -> None:
    import sounddevice as sd

    sd.stop()
