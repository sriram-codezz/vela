"""English Piper TTS (en_US-lessac-medium ONNX via piper_tts).

Decision Q3: Vela always replies in English.
Never writes spoken audio to disk (AGENTS.md hard rule 5).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Protocol

import numpy as np

from .stt import release_freed_memory


class SpeechSynthesizer(Protocol):
    def synthesize(self, text: str) -> tuple[np.ndarray, int]: ...
    def unload(self) -> None: ...
    @property
    def is_loaded(self) -> bool: ...
    @property
    def last_used_at(self) -> float: ...


class EnglishTts:
    """Lazy-loading Piper ONNX voice wrapper."""

    def __init__(self, models_dir: Path, *, voice: str = "en_US-lessac-medium") -> None:
        self._voice_dir = models_dir / "tts" / f"vits-piper-{voice}"
        self._onnx_path = self._voice_dir / f"{voice}.onnx"
        self._json_path = self._voice_dir / f"{voice}.onnx.json"
        self._lock = threading.Lock()
        self._voice = None
        self._last_used = 0.0

    @property
    def is_loaded(self) -> bool:
        return self._voice is not None

    @property
    def last_used_at(self) -> float:
        return self._last_used

    def load(self) -> None:
        with self._lock:
            if self._voice is not None:
                return
            for p in (self._onnx_path, self._json_path):
                if not p.is_file():
                    raise FileNotFoundError(
                        f"Missing Piper TTS file: {p}. Run: python scripts/download_models.py all"
                    )
            from piper_tts import PiperVoice

            self._voice = PiperVoice.load(str(self._onnx_path), str(self._json_path))
            self._last_used = time.monotonic()

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        cleaned = text.strip()
        if not cleaned:
            return np.zeros(0, dtype=np.float32), 22050
        self.load()
        with self._lock:
            assert self._voice is not None
            chunks = list(self._voice.synthesize(cleaned))
            self._last_used = time.monotonic()
        if not chunks:
            return np.zeros(0, dtype=np.float32), 22050
        sample_rate = int(chunks[0].sample_rate)
        audio = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32)
        return audio, sample_rate

    def unload(self) -> None:
        with self._lock:
            if self._voice is None:
                return
            self._voice = None
            release_freed_memory()
