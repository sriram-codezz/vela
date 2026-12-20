"""Declarative ONNX model registry and downloader.

Shared by scripts/download_models.py (Phase 1) and the Qt first-run wizard (Phase 4).
All models run via sherpa-onnx or onnxruntime — never PyTorch at runtime (AGENTS.md).
"""

from __future__ import annotations

import os
import sys
import tarfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

_INDIC_BASE = (
    "https://huggingface.co/parismitaglobalsolutions/indicconformer-sherpa-onnx/resolve/main"
)
_WHISPER_BASE_EN = "https://huggingface.co/csukuangfj/sherpa-onnx-whisper-base.en/resolve/main"
_SHERPA_REL = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
_OWW_REL = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1"


@dataclass(frozen=True)
class ModelFile:
    """Single downloadable artifact inside a ModelSpec."""

    url: str
    rel_path: str  # relative to models_dir; for archives, the extracted directory marker
    archive_format: str | None = None  # e.g. "tar.bz2"


@dataclass(frozen=True)
class ModelSpec:
    id: str
    group: str  # "wake" | "vad" | "stt" | "tts" | "speaker"
    description: str
    approx_mb: int
    license: str
    commercial_safe: bool
    files: tuple[ModelFile, ...]


MODELS: dict[str, ModelSpec] = {
    "stt_ta": ModelSpec(
        id="stt_ta",
        group="stt",
        description="Tamil IndicConformer CTC (int8 ONNX, AI4Bharat)",
        approx_mb=198,
        license="MIT (weights) / Apache-2.0 (export)",
        commercial_safe=True,
        files=(
            ModelFile(f"{_INDIC_BASE}/ta/model.int8.onnx", "stt/ta/model.int8.onnx"),
            ModelFile(f"{_INDIC_BASE}/tokens.txt", "stt/ta/tokens.txt"),
        ),
    ),
    "stt_en": ModelSpec(
        id="stt_en",
        group="stt",
        description="English Whisper-base.en (int8 ONNX, OpenAI/sherpa-onnx)",
        approx_mb=154,
        license="MIT",
        commercial_safe=True,
        files=(
            ModelFile(
                f"{_WHISPER_BASE_EN}/base.en-encoder.int8.onnx",
                "stt/en_whisper/encoder.int8.onnx",
            ),
            ModelFile(
                f"{_WHISPER_BASE_EN}/base.en-decoder.int8.onnx",
                "stt/en_whisper/decoder.int8.onnx",
            ),
            ModelFile(
                f"{_WHISPER_BASE_EN}/base.en-tokens.txt",
                "stt/en_whisper/tokens.txt",
            ),
        ),
    ),
    "vad": ModelSpec(
        id="vad",
        group="vad",
        description="Silero VAD (ONNX)",
        approx_mb=1,
        license="MIT",
        commercial_safe=True,
        files=(ModelFile(f"{_SHERPA_REL}/asr-models/silero_vad.onnx", "vad/silero_vad.onnx"),),
    ),
    "wake_hey_jarvis": ModelSpec(
        id="wake_hey_jarvis",
        group="wake",
        description="openWakeWord hey_jarvis (temporary until v1.1 custom hey_vela)",
        approx_mb=4,
        license="CC BY-NC-SA 4.0 (hey_jarvis) / Apache-2.0 (feature models)",
        commercial_safe=False,
        files=(
            ModelFile(f"{_OWW_REL}/melspectrogram.onnx", "wake/melspectrogram.onnx"),
            ModelFile(f"{_OWW_REL}/embedding_model.onnx", "wake/embedding_model.onnx"),
            ModelFile(f"{_OWW_REL}/hey_jarvis_v0.1.onnx", "wake/hey_jarvis_v0.1.onnx"),
        ),
    ),
    "tts_en": ModelSpec(
        id="tts_en",
        group="tts",
        description="English Piper TTS en_US-lessac-medium (ONNX)",
        approx_mb=65,
        license="MIT",
        commercial_safe=True,
        files=(
            ModelFile(
                f"{_SHERPA_REL}/tts-models/vits-piper-en_US-lessac-medium.tar.bz2",
                "tts/vits-piper-en_US-lessac-medium",
                archive_format="tar.bz2",
            ),
        ),
    ),
    "speaker": ModelSpec(
        id="speaker",
        group="speaker",
        description="WeSpeaker ResNet34-LM speaker embedding (ONNX)",
        approx_mb=26,
        license="Apache-2.0",
        commercial_safe=True,
        files=(
            ModelFile(
                f"{_SHERPA_REL}/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx",
                "speaker/wespeaker_en_voxceleb_resnet34_LM.onnx",
            ),
        ),
    ),
}

PRESETS: dict[str, tuple[str, ...]] = {
    "benchmark": ("stt_ta", "stt_en", "vad", "wake_hey_jarvis"),
    "stt": ("stt_ta", "stt_en"),
    "all": tuple(MODELS.keys()),
}


def default_models_dir() -> Path:
    """Default directory for downloaded ONNX models."""
    override = os.environ.get("VELA_MODELS_DIR")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        return base / "vela" / "models"
    base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return base / "vela" / "models"


def is_model_installed(spec: ModelSpec, models_dir: Path) -> bool:
    for mf in spec.files:
        target = models_dir / mf.rel_path
        if mf.archive_format:
            if not target.is_dir() or not any(target.iterdir()):
                return False
        else:
            if not target.is_file() or target.stat().st_size == 0:
                return False
    return True


ProgressCallback = Callable[[str, int, int], None]
Fetcher = Callable[[str, Path, ProgressCallback | None], None]


def _default_fetch(url: str, dest: Path, progress: ProgressCallback | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "vela-downloader/0.1"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(part, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while chunk := resp.read(1024 * 256):
            out.write(chunk)
            done += len(chunk)
            if progress:
                progress(dest.name, done, total)
    part.replace(dest)


def _safe_extract_tar(archive: Path, dest_parent: Path) -> None:
    dest_parent_resolved = dest_parent.resolve()
    with tarfile.open(archive, "r:*") as tf:
        for member in tf.getmembers():
            target = (dest_parent / member.name).resolve()
            if not str(target).startswith(str(dest_parent_resolved)):
                raise ValueError(f"Unsafe path in archive: {member.name}")
        tf.extractall(dest_parent, filter="data")


def ensure_model(
    model_id: str,
    models_dir: Path,
    *,
    force: bool = False,
    fetcher: Fetcher = _default_fetch,
    progress: ProgressCallback | None = None,
) -> Path:
    if model_id not in MODELS:
        raise KeyError(f"Unknown model id: {model_id}")
    spec = MODELS[model_id]
    if not force and is_model_installed(spec, models_dir):
        return models_dir / spec.files[0].rel_path

    for mf in spec.files:
        target = models_dir / mf.rel_path
        if mf.archive_format:
            if not force and target.is_dir() and any(target.iterdir()):
                continue
            archive_path = target.parent / f".{target.name}.{mf.archive_format}"
            fetcher(mf.url, archive_path, progress)
            _safe_extract_tar(archive_path, target.parent)
            archive_path.unlink(missing_ok=True)
        else:
            if not force and target.is_file() and target.stat().st_size > 0:
                continue
            fetcher(mf.url, target, progress)
    return models_dir / spec.files[0].rel_path


def resolve_model_ids(selection: list[str]) -> list[str]:
    ids: list[str] = []
    for item in selection:
        if item in PRESETS:
            for mid in PRESETS[item]:
                if mid not in ids:
                    ids.append(mid)
        elif item in MODELS:
            if item not in ids:
                ids.append(item)
        else:
            valid = ", ".join(sorted([*PRESETS.keys(), *MODELS.keys()]))
            raise ValueError(f"Unknown model or preset '{item}'. Valid: {valid}")
    return ids
