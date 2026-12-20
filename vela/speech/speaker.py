"""Owner voiceprint extraction, enrollment, verification, and compact persistence.

Uses the WeSpeaker ResNet34-LM ONNX model via sherpa-onnx (no PyTorch at runtime).
Applies clean_speech_audio() before extracting embeddings so laptop microphone
DC offset and fan hum do not distort voiceprints.

Privacy (AGENTS.md hard rule 5):
- Never saves raw audio or transcripts to disk.
- Only persists the compact L2-normalized float32 embedding vector (0600 on POSIX).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

import numpy as np

from vela.audio.preprocess import clean_speech_audio
from vela.config import user_config_dir
from vela.speech.models import default_models_dir
from vela.speech.stt import release_freed_memory

DEFAULT_MODEL_REL_PATH = Path("speaker/wespeaker_en_voxceleb_resnet34_LM.onnx")
DEFAULT_VERIFY_THRESHOLD = 0.65
MIN_AUDIO_DURATION_S = 0.3
MIN_SIGNAL_PEAK = 1e-4
VOICEPRINT_SCHEMA_VERSION = 1
VOICEPRINT_MODEL_NAME = "wespeaker_en_voxceleb_resnet34_LM"


class _EmbeddingStream(Protocol):
    def accept_waveform(self, sample_rate: int, samples: np.ndarray) -> None: ...
    def input_finished(self) -> None: ...


class _EmbeddingExtractor(Protocol):
    @property
    def dim(self) -> int: ...
    def create_stream(self) -> _EmbeddingStream: ...
    def is_ready(self, stream: _EmbeddingStream) -> bool: ...
    def compute(self, stream: _EmbeddingStream) -> Sequence[float]: ...


ExtractorFactory = Callable[[Path, int], _EmbeddingExtractor]


class SpeakerVerifier(Protocol):
    """Protocol implemented by owner voiceprint verifiers."""

    def extract_embedding(self, audio: np.ndarray, sample_rate: int = 16000) -> np.ndarray: ...

    def enroll(self, samples: Sequence[np.ndarray], sample_rate: int = 16000) -> np.ndarray: ...

    def verify(
        self,
        audio: np.ndarray,
        reference_embedding: np.ndarray,
        threshold: float = DEFAULT_VERIFY_THRESHOLD,
        sample_rate: int = 16000,
    ) -> tuple[bool, float]: ...

    def unload(self) -> None: ...

    @property
    def is_loaded(self) -> bool: ...

    @property
    def last_used_at(self) -> float: ...


def l2_normalize(vector: np.ndarray) -> np.ndarray:
    """Return a 1D float32 L2-normalized copy of ``vector``."""
    arr = np.asarray(vector, dtype=np.float32)
    if arr.ndim != 1 or arr.size == 0:
        raise ValueError("Embedding must be a non-empty 1D array")
    if not np.all(np.isfinite(arr)):
        raise ValueError("Embedding contains non-finite values")
    norm = float(np.linalg.norm(arr))
    if norm <= 0.0:
        raise ValueError("Embedding has zero L2 norm")
    return (arr / norm).astype(np.float32)


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Compute cosine similarity between two 1D embedding vectors."""
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    if va.ndim != 1 or vb.ndim != 1 or va.size == 0 or va.shape != vb.shape:
        return 0.0
    if not (np.all(np.isfinite(va)) and np.all(np.isfinite(vb))):
        return 0.0
    norm_a = float(np.linalg.norm(va))
    norm_b = float(np.linalg.norm(vb))
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    score = float(np.dot(va, vb) / (norm_a * norm_b))
    return max(-1.0, min(1.0, score))


def default_voiceprint_path() -> Path:
    """Default location for the compact owner voiceprint vector."""
    return user_config_dir() / "owner_voiceprint.json"


def save_voiceprint(path: str | Path, embedding: np.ndarray) -> Path:
    """Persist ONLY the L2-normalized float32 voiceprint vector (never raw audio).

    Uses an atomic write and sets ``0600`` permissions on POSIX systems.
    """
    target = Path(path)
    vec = l2_normalize(embedding)
    payload = json.dumps(
        {
            "version": VOICEPRINT_SCHEMA_VERSION,
            "model": VOICEPRINT_MODEL_NAME,
            "dim": int(vec.size),
            "dtype": "float32",
            "embedding": [float(x) for x in vec.tolist()],
        },
        separators=(",", ":"),
    )

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        if sys.platform != "win32":
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{target.name}.",
                suffix=".tmp",
                dir=str(target.parent),
            )
            tmp_path = Path(tmp_name)
            os.chmod(tmp_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp_path, 0o600)
        else:
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{target.name}.",
                suffix=".tmp",
                dir=str(target.parent),
            )
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
                f.flush()
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return target


def load_voiceprint(path: str | Path) -> np.ndarray | None:
    """Load the persisted L2-normalized float32 voiceprint, or ``None`` if absent/invalid."""
    target = Path(path)
    if not target.is_file():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    if raw.get("version") != VOICEPRINT_SCHEMA_VERSION:
        return None
    values = raw.get("embedding")
    if not isinstance(values, list) or not values:
        return None
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
        return None
    dim = raw.get("dim")
    if dim is not None and dim != len(values):
        return None
    try:
        return l2_normalize(np.asarray(values, dtype=np.float32))
    except ValueError:
        return None


def _default_extractor_factory(model_path: Path, num_threads: int) -> _EmbeddingExtractor:
    import sherpa_onnx

    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=str(model_path),
        num_threads=num_threads,
    )
    return sherpa_onnx.SpeakerEmbeddingExtractor(config)


def _sample_count(audio: np.ndarray) -> int:
    arr = np.asarray(audio)
    if arr.ndim == 0:
        return 0
    return int(arr.shape[0]) if arr.ndim > 1 else int(arr.size)


class WeSpeakerVerifier:
    """Lazy-loading WeSpeaker ResNet34-LM ONNX verifier via sherpa-onnx."""

    def __init__(
        self,
        models_dir: Path | None = None,
        *,
        model_path: Path | None = None,
        num_threads: int = 2,
        min_duration_s: float = MIN_AUDIO_DURATION_S,
        extractor_factory: ExtractorFactory | None = None,
    ) -> None:
        base_dir = models_dir if models_dir is not None else default_models_dir()
        self._model_path = (
            Path(model_path) if model_path is not None else Path(base_dir) / DEFAULT_MODEL_REL_PATH
        )
        self._num_threads = int(num_threads)
        self._min_duration_s = float(min_duration_s)
        self._extractor_factory = extractor_factory
        self._lock = threading.Lock()
        self._extractor: _EmbeddingExtractor | None = None
        self._last_used = 0.0

    @property
    def model_path(self) -> Path:
        return self._model_path

    @property
    def is_loaded(self) -> bool:
        return self._extractor is not None

    @property
    def last_used_at(self) -> float:
        return self._last_used

    def load(self) -> None:
        """Load the WeSpeaker ONNX model if not already loaded."""
        with self._lock:
            if self._extractor is not None:
                return
            if self._extractor_factory is None:
                if not self._model_path.is_file():
                    raise FileNotFoundError(
                        f"Missing speaker model file: {self._model_path}. "
                        "Run: python scripts/download_models.py speaker"
                    )
                self._extractor = _default_extractor_factory(self._model_path, self._num_threads)
            else:
                self._extractor = self._extractor_factory(self._model_path, self._num_threads)
            self._last_used = time.monotonic()

    def _is_too_short(self, audio: np.ndarray, sample_rate: int) -> bool:
        if sample_rate <= 0:
            return True
        min_samples = int(round(self._min_duration_s * sample_rate))
        return _sample_count(audio) < max(1, min_samples)

    def extract_embedding(self, audio: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
        """Clean audio and extract an L2-normalized float32 speaker embedding."""
        if sample_rate <= 0:
            raise ValueError(f"sample_rate must be positive, got {sample_rate}")
        arr = np.asarray(audio, dtype=np.float32)
        if self._is_too_short(arr, sample_rate):
            dur = _sample_count(arr) / float(sample_rate)
            raise ValueError(
                f"Audio too short for speaker embedding ({dur:.3f}s < {self._min_duration_s:.3f}s)"
            )
        if not np.all(np.isfinite(arr)):
            raise ValueError("Audio contains non-finite values")

        cleaned = clean_speech_audio(arr, sample_rate)
        if cleaned.size == 0 or not np.all(np.isfinite(cleaned)):
            raise ValueError("Cleaned audio is empty or non-finite")
        if float(np.max(np.abs(cleaned))) < MIN_SIGNAL_PEAK:
            raise ValueError("Audio is silent after preprocessing")

        self.load()
        with self._lock:
            assert self._extractor is not None
            stream = self._extractor.create_stream()
            stream.accept_waveform(sample_rate, cleaned)
            stream.input_finished()
            if not self._extractor.is_ready(stream):
                raise ValueError("Speaker embedding extractor stream is not ready")
            raw = self._extractor.compute(stream)
            self._last_used = time.monotonic()

        return l2_normalize(np.asarray(raw, dtype=np.float32))

    def enroll(self, samples: Sequence[np.ndarray], sample_rate: int = 16000) -> np.ndarray:
        """Compute an L2-normalized centroid embedding from multiple enrollment utterances."""
        if not samples:
            raise ValueError("At least one audio sample is required for enrollment")
        embeddings = [self.extract_embedding(sample, sample_rate=sample_rate) for sample in samples]
        dims = {emb.shape for emb in embeddings}
        if len(dims) != 1:
            raise ValueError(f"Inconsistent embedding dimensions during enrollment: {dims}")
        centroid = np.mean(np.stack(embeddings, axis=0), axis=0, dtype=np.float64).astype(
            np.float32
        )
        return l2_normalize(centroid)

    def verify(
        self,
        audio: np.ndarray,
        reference_embedding: np.ndarray,
        threshold: float = DEFAULT_VERIFY_THRESHOLD,
        sample_rate: int = 16000,
    ) -> tuple[bool, float]:
        """Verify whether ``audio`` matches ``reference_embedding`` using cosine similarity.

        Rejects empty, too-short (< 0.3 s), silent, or invalid inputs cleanly with ``(False, 0.0)``.
        """
        if sample_rate <= 0:
            return False, 0.0
        try:
            ref = l2_normalize(reference_embedding)
        except ValueError:
            return False, 0.0

        arr = np.asarray(audio, dtype=np.float32)
        if self._is_too_short(arr, sample_rate):
            return False, 0.0

        try:
            emb = self.extract_embedding(arr, sample_rate=sample_rate)
        except ValueError:
            return False, 0.0

        if emb.shape != ref.shape:
            return False, 0.0
        score = cosine_similarity(emb, ref)
        return score >= threshold, score

    def unload(self) -> None:
        """Release the ONNX extractor and return freed C/C++ heap pages to the OS."""
        with self._lock:
            if self._extractor is None:
                return
            self._extractor = None
            release_freed_memory()
