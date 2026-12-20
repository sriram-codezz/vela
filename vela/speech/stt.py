"""Dual speech-to-text: IndicConformer (Tamil/Tanglish) + Whisper-base.en (English).

Locked in after Phase 1 benchmark:
- Both recognizers run in parallel on cleaned audio (~0.48 s on minimum-spec CPU).
- Lazy-loaded on wake (can preload asynchronously while the user speaks).
- Unloaded after idle timeout with Linux malloc_trim(0) so idle RAM returns <= 150 MB.
"""

from __future__ import annotations

import ctypes
import gc
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from vela.audio.preprocess import clean_speech_audio


@dataclass(frozen=True)
class TranscriptPair:
    ta: str
    en: str
    latency_s: float = 0.0

    @property
    def best_english(self) -> str:
        return self.en.strip()

    @property
    def is_empty(self) -> bool:
        return not (self.ta.strip() or self.en.strip())


class SpeechRecognizer(Protocol):
    def preload_async(self) -> None: ...
    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> TranscriptPair: ...
    def unload(self) -> None: ...
    @property
    def is_loaded(self) -> bool: ...
    @property
    def last_used_at(self) -> float: ...


def release_freed_memory() -> None:
    """Return freed C/C++ heap pages to the OS (glibc needs malloc_trim on Linux)."""
    gc.collect()
    if sys.platform.startswith("linux"):
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except OSError:
            pass


def _decode(recognizer, audio: np.ndarray, sample_rate: int) -> str:
    stream = recognizer.create_stream()
    stream.accept_waveform(sample_rate, audio)
    recognizer.decode_stream(stream)
    return stream.result.text.strip()


class DualRecognizer:
    """Runs Tamil IndicConformer + English Whisper-base.en in parallel via sherpa-onnx."""

    def __init__(
        self,
        models_dir: Path,
        *,
        ta_threads: int = 2,
        en_threads: int = 4,
    ) -> None:
        self._models_dir = models_dir
        self._ta_threads = ta_threads
        self._en_threads = en_threads
        self._lock = threading.Lock()
        self._rec_ta = None
        self._rec_en = None
        self._pool: ThreadPoolExecutor | None = None
        self._last_used = 0.0

    @property
    def is_loaded(self) -> bool:
        return self._rec_ta is not None and self._rec_en is not None

    @property
    def last_used_at(self) -> float:
        return self._last_used

    def load(self) -> None:
        with self._lock:
            if self.is_loaded:
                return
            import sherpa_onnx

            ta_model = self._models_dir / "stt/ta/model.int8.onnx"
            ta_tokens = self._models_dir / "stt/ta/tokens.txt"
            en_enc = self._models_dir / "stt/en_whisper/encoder.int8.onnx"
            en_dec = self._models_dir / "stt/en_whisper/decoder.int8.onnx"
            en_tok = self._models_dir / "stt/en_whisper/tokens.txt"
            for p in (ta_model, ta_tokens, en_enc, en_dec, en_tok):
                if not p.is_file():
                    raise FileNotFoundError(
                        f"Missing STT model file: {p}. Run: python scripts/download_models.py"
                    )

            self._rec_ta = sherpa_onnx.OfflineRecognizer.from_nemo_ctc(
                model=str(ta_model),
                tokens=str(ta_tokens),
                num_threads=self._ta_threads,
                decoding_method="greedy_search",
            )
            self._rec_en = sherpa_onnx.OfflineRecognizer.from_whisper(
                encoder=str(en_enc),
                decoder=str(en_dec),
                tokens=str(en_tok),
                language="en",
                task="transcribe",
                num_threads=self._en_threads,
                decoding_method="greedy_search",
            )
            self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="vela-stt")
            self._last_used = time.monotonic()

    def preload_async(self) -> None:
        """Start loading STT models on a background thread while the user speaks."""
        if self.is_loaded:
            return
        threading.Thread(target=self.load, name="vela-stt-load", daemon=True).start()

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> TranscriptPair:
        self.load()
        cleaned = clean_speech_audio(audio, sample_rate)
        t0 = time.perf_counter()
        with self._lock:
            assert self._pool is not None and self._rec_ta is not None and self._rec_en is not None
            f_ta = self._pool.submit(_decode, self._rec_ta, cleaned, sample_rate)
            f_en = self._pool.submit(_decode, self._rec_en, cleaned, sample_rate)
            ta_text, en_text = f_ta.result(), f_en.result()
            self._last_used = time.monotonic()
        return TranscriptPair(ta=ta_text, en=en_text, latency_s=time.perf_counter() - t0)

    def unload(self) -> None:
        with self._lock:
            if not self.is_loaded:
                return
            if self._pool is not None:
                self._pool.shutdown(wait=True)
                self._pool = None
            self._rec_ta = None
            self._rec_en = None
            release_freed_memory()
