"""Unit tests for Phase 1 model registry, corpus, and benchmark scoring (no network/models)."""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

import numpy as np
import pytest

from vela.audio.preprocess import clean_speech_audio
from vela.speech.benchmark import (
    BenchmarkSummary,
    BudgetSpec,
    ResourceMetrics,
    UtteranceResult,
    format_markdown_report,
    score_transcripts,
)
from vela.speech.models import (
    MODELS,
    PRESETS,
    ensure_model,
    is_model_installed,
    resolve_model_ids,
)

SENTENCES_PATH = Path(__file__).resolve().parent.parent / "scripts" / "sentences.json"


def test_model_registry_has_expected_models():
    assert {"stt_ta", "stt_en", "vad", "wake_hey_jarvis", "tts_en", "speaker"} <= set(MODELS)
    assert MODELS["wake_hey_jarvis"].commercial_safe is False
    assert MODELS["stt_ta"].commercial_safe is True
    assert MODELS["stt_en"].commercial_safe is True


def test_resolve_model_ids_presets_and_dedup():
    ids = resolve_model_ids(["stt", "stt_ta", "vad"])
    assert ids == ["stt_ta", "stt_en", "vad"]
    assert resolve_model_ids(["all"]) == list(PRESETS["all"])
    with pytest.raises(ValueError):
        resolve_model_ids(["does_not_exist"])


def test_ensure_model_downloads_and_skips_when_present(tmp_path: Path):
    fetched: list[str] = []

    def fake_fetch(url: str, dest: Path, progress=None) -> None:  # noqa: ARG001
        fetched.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"fake-onnx")

    assert not is_model_installed(MODELS["vad"], tmp_path)
    out = ensure_model("vad", tmp_path, fetcher=fake_fetch)
    assert out.is_file()
    assert is_model_installed(MODELS["vad"], tmp_path)
    assert len(fetched) == 1

    # Second call should skip without fetching.
    ensure_model("vad", tmp_path, fetcher=fake_fetch)
    assert len(fetched) == 1


def test_ensure_model_extracts_archive(tmp_path: Path):
    def fake_fetch(url: str, dest: Path, progress=None) -> None:  # noqa: ARG001
        dest.parent.mkdir(parents=True, exist_ok=True)
        payload = tmp_path / "payload.txt"
        payload.write_text("voice", encoding="utf-8")
        with tarfile.open(dest, "w:bz2") as tf:
            tf.add(payload, arcname="vits-piper-en_US-lessac-medium/model.onnx")

    ensure_model("tts_en", tmp_path, fetcher=fake_fetch)
    assert is_model_installed(MODELS["tts_en"], tmp_path)
    assert (tmp_path / "tts/vits-piper-en_US-lessac-medium/model.onnx").is_file()


def test_benchmark_sentences_schema():
    data = json.loads(SENTENCES_PATH.read_text(encoding="utf-8"))
    assert len(data) == 20
    categories = [item["category"] for item in data]
    assert categories.count("mixed") == 10
    assert categories.count("en") == 10
    ids = [item["id"] for item in data]
    assert len(set(ids)) == 20
    for item in data:
        assert item["prompt"].strip()
        assert item["expected_intent"].strip()
        assert isinstance(item["keywords"], list) and len(item["keywords"]) >= 1


def test_clean_speech_audio_removes_dc_hum_and_initial_click():
    sr = 16000
    t = np.arange(sr, dtype=np.float32) / sr
    # 50 Hz hum + DC offset + 1 kHz speech-band tone + loud t=0 hardware click
    signal = 0.05 + 0.15 * np.sin(2 * np.pi * 50 * t) + 0.05 * np.sin(2 * np.pi * 1000 * t)
    signal[:32] = 1.0
    cleaned = clean_speech_audio(signal, sr)
    assert len(cleaned) < len(signal)  # trimmed initial click
    assert abs(float(np.mean(cleaned))) < 1e-3  # DC removed
    # 1 kHz energy should now dominate 50 Hz energy
    spec = np.abs(np.fft.rfft(cleaned))
    freqs = np.fft.rfftfreq(len(cleaned), 1.0 / sr)
    e_50 = float(np.max(spec[(freqs > 40) & (freqs < 60)]))
    e_1000 = float(np.max(spec[(freqs > 950) & (freqs < 1050)]))
    assert e_1000 > 10 * e_50


def test_score_transcripts_tamil_english_and_mixed():
    assert score_transcripts("குரோம் ஓப்பன் பண்ணு", "chrome open pan", ["chrome", "குரோம்"]) == (
        True,
        "both",
    )
    assert score_transcripts("குரோம் திற", "garbled", ["chrome", "குரோம்"]) == (True, "ta")
    assert score_transcripts("வெறும்", "Open Firefox please!", ["firefox"]) == (True, "en")
    assert score_transcripts("எதுவும் இல்லை", "nothing here", ["firefox"]) == (False, "none")


def test_budget_checks_and_markdown_report():
    results = [
        UtteranceResult(
            "mix_01",
            "mixed",
            "Chrome open pannu",
            "open_app:chrome",
            "குரோம்",
            "chrome",
            0.6,
            True,
            "both",
        ),
        UtteranceResult(
            "en_01", "en", "Open Firefox", "open_app:firefox", "", "open firefox", 0.8, True, "en"
        ),
        UtteranceResult(
            "ta_01", "ta", "சத்தத்தை குறை", "volume_down", "சத்தத்தை குறை", "", 1.0, True, "ta"
        ),
        UtteranceResult(
            "ta_02", "ta", "அடுத்த பாட்டு", "media_next", "தவறு", "wrong", 1.2, False, "none"
        ),
    ]
    summary = BenchmarkSummary(
        results=results,
        resources=ResourceMetrics(idle_ram_mb=95.0, active_extra_ram_mb=520.0, stt_load_s=1.4),
        budget=BudgetSpec(
            idle_ram_mb=150.0,
            active_extra_ram_mb=800.0,
            simple_command_latency_s=2.0,
            min_accuracy=0.75,
        ),
    )
    checks = summary.budget_checks()
    assert all(checks.values())
    assert summary.median_latency_s == pytest.approx(0.9)
    md = format_markdown_report(summary, "recorded")
    assert "PASS" in md
    assert "mix_01" in md
