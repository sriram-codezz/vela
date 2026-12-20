"""Phase 3 unit tests for owner voiceprint extraction, enrollment, verification, and storage.

All unit tests run offline using a fake extractor (no ONNX models required in CI).
The single `@pytest.mark.live` test verifies real WeSpeaker ONNX cosine similarity locally.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import numpy as np
import pytest

from vela.speech import speaker as speaker_mod
from vela.speech.speaker import (
    SpeakerVerifier,
    WeSpeakerVerifier,
    cosine_similarity,
    l2_normalize,
    load_voiceprint,
    save_voiceprint,
)


def _tone(
    freq_hz: float = 440.0,
    duration_s: float = 0.6,
    sample_rate: int = 16000,
    amp: float = 0.3,
) -> np.ndarray:
    n = int(round(duration_s * sample_rate))
    t = np.arange(n, dtype=np.float32) / float(sample_rate)
    return (amp * np.sin(2.0 * np.pi * freq_hz * t)).astype(np.float32)


class FakeStream:
    def __init__(self) -> None:
        self.sample_rate: int | None = None
        self.samples: np.ndarray | None = None
        self.finished = False

    def accept_waveform(self, sample_rate: int, samples: np.ndarray) -> None:
        self.sample_rate = sample_rate
        self.samples = np.array(samples, dtype=np.float32, copy=True)

    def input_finished(self) -> None:
        self.finished = True


class FakeExtractor:
    """Deterministic fake sherpa-onnx SpeakerEmbeddingExtractor for offline tests."""

    def __init__(
        self,
        *,
        dim: int = 4,
        ready: bool = True,
        fn=None,
    ) -> None:
        self._dim = dim
        self._ready = ready
        self._fn = fn
        self.streams: list[FakeStream] = []

    @property
    def dim(self) -> int:
        return self._dim

    def create_stream(self) -> FakeStream:
        s = FakeStream()
        self.streams.append(s)
        return s

    def is_ready(self, stream: FakeStream) -> bool:
        return self._ready and stream.finished and stream.samples is not None

    def compute(self, stream: FakeStream) -> list[float]:
        assert stream.samples is not None
        if self._fn is not None:
            return list(self._fn(stream.samples, stream.sample_rate))
        # Map dominant frequency band to a deterministic 4D embedding.
        spec = np.abs(np.fft.rfft(stream.samples))
        freqs = np.fft.rfftfreq(stream.samples.size, d=1.0 / float(stream.sample_rate or 16000))
        peak_hz = float(freqs[int(np.argmax(spec))])
        if peak_hz < 350.0:
            return [3.0, 4.0, 0.0, 0.0]
        if peak_hz < 700.0:
            return [0.0, 0.0, 5.0, 0.0]
        return [0.0, 0.0, 0.0, 2.0]


def test_lazy_load_and_unload_calls_release_freed_memory(monkeypatch: pytest.MonkeyPatch):
    factory_calls: list[tuple[Path, int]] = []
    release_calls = 0

    def fake_factory(path: Path, threads: int) -> FakeExtractor:
        factory_calls.append((path, threads))
        return FakeExtractor()

    def fake_release() -> None:
        nonlocal release_calls
        release_calls += 1

    monkeypatch.setattr(speaker_mod, "release_freed_memory", fake_release)

    verifier = WeSpeakerVerifier(
        Path("/nonexistent/models"),
        num_threads=2,
        extractor_factory=fake_factory,
    )
    assert not verifier.is_loaded
    assert verifier.last_used_at == 0.0
    assert factory_calls == []

    # First call lazy-loads extractor; second call reuses it.
    emb1 = verifier.extract_embedding(_tone(250.0))
    emb2 = verifier.extract_embedding(_tone(250.0))
    assert verifier.is_loaded
    assert verifier.last_used_at > 0.0
    assert len(factory_calls) == 1
    assert factory_calls[0][1] == 2
    assert np.allclose(emb1, emb2)

    # Unload releases memory once; repeated unload is a no-op.
    verifier.unload()
    assert not verifier.is_loaded
    assert release_calls == 1
    verifier.unload()
    assert release_calls == 1


def test_missing_model_file_raises_helpful_error(tmp_path: Path):
    verifier = WeSpeakerVerifier(tmp_path)
    assert not verifier.is_loaded
    with pytest.raises(FileNotFoundError, match="download_models.py"):
        verifier.load()


def test_clean_speech_audio_applied_before_extraction():
    fake = FakeExtractor()
    verifier = WeSpeakerVerifier(extractor_factory=lambda _p, _t: fake)

    # Combine 440 Hz speech-band tone with strong +0.25 DC offset and 50 Hz fan hum.
    sr = 16000
    t = np.arange(sr, dtype=np.float32) / float(sr)
    dirty = (
        0.25 + 0.35 * np.sin(2.0 * np.pi * 50.0 * t) + 0.15 * np.sin(2.0 * np.pi * 440.0 * t)
    ).astype(np.float32)

    verifier.extract_embedding(dirty, sample_rate=sr)
    assert len(fake.streams) == 1
    cleaned = fake.streams[0].samples
    assert cleaned is not None
    assert cleaned.dtype == np.float32
    assert abs(float(np.mean(cleaned))) < 1e-3

    # Verify 50 Hz hum (originally 2.33x larger than 440 Hz) was attenuated >20x by 120 Hz HPF.
    spec = np.abs(np.fft.rfft(cleaned))
    freqs = np.fft.rfftfreq(cleaned.size, d=1.0 / sr)
    mag_50 = float(spec[int(np.argmin(np.abs(freqs - 50.0)))])
    mag_440 = float(spec[int(np.argmin(np.abs(freqs - 440.0)))])
    assert mag_50 < mag_440 * 0.1

    # Multi-channel input is collapsed cleanly to 1D.
    stereo = np.stack([dirty, dirty], axis=1)
    verifier.extract_embedding(stereo, sample_rate=sr)
    assert fake.streams[1].samples is not None
    assert fake.streams[1].samples.ndim == 1


def test_extract_embedding_returns_l2_normalized_float32():
    fake = FakeExtractor(fn=lambda _s, _sr: [3.0, 4.0, 0.0, 0.0])
    verifier = WeSpeakerVerifier(extractor_factory=lambda _p, _t: fake)

    emb = verifier.extract_embedding(_tone(440.0))
    assert emb.dtype == np.float32
    assert emb.shape == (4,)
    assert abs(float(np.linalg.norm(emb)) - 1.0) < 1e-6
    assert np.allclose(emb, np.array([0.6, 0.8, 0.0, 0.0], dtype=np.float32))


def test_enroll_returns_l2_normalized_centroid():
    outputs = [
        [2.0, 0.0, 0.0, 0.0],  # unit: [1, 0, 0, 0]
        [0.0, 5.0, 0.0, 0.0],  # unit: [0, 1, 0, 0]
        [3.0, 3.0, 0.0, 0.0],  # unit: [1/sqrt(2), 1/sqrt(2), 0, 0]
    ]
    idx = 0

    def next_vec(_samples: np.ndarray, _sr: int) -> list[float]:
        nonlocal idx
        v = outputs[idx]
        idx += 1
        return v

    verifier = WeSpeakerVerifier(extractor_factory=lambda _p, _t: FakeExtractor(fn=next_vec))
    centroid = verifier.enroll([_tone(300.0), _tone(310.0), _tone(320.0)])

    expected = np.array([1.0 / np.sqrt(2.0), 1.0 / np.sqrt(2.0), 0.0, 0.0], dtype=np.float32)
    assert centroid.dtype == np.float32
    assert abs(float(np.linalg.norm(centroid)) - 1.0) < 1e-6
    assert np.allclose(centroid, expected, atol=1e-5)

    with pytest.raises(ValueError, match="At least one"):
        verifier.enroll([])


def test_verify_same_vs_different_speaker_and_threshold():
    verifier: SpeakerVerifier = WeSpeakerVerifier(extractor_factory=lambda _p, _t: FakeExtractor())
    owner_ref = verifier.enroll([_tone(250.0), _tone(260.0)])

    ok, score = verifier.verify(_tone(255.0), owner_ref)
    assert ok is True
    assert score > 0.99

    # Different speaker (500 Hz maps to orthogonal vector).
    ok_other, score_other = verifier.verify(_tone(500.0), owner_ref)
    assert ok_other is False
    assert score_other < 0.1

    # Verify threshold boundary behavior.
    # Fake extractor returns [0.6, 0.8, 0, 0] for 250 Hz; reference [1, 0, 0, 0] gives cosine 0.6.
    ref_x = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    ok_default, s_default = verifier.verify(_tone(250.0), ref_x, threshold=0.65)
    assert ok_default is False
    assert abs(s_default - 0.6) < 1e-5

    ok_lower, s_lower = verifier.verify(_tone(250.0), ref_x, threshold=0.55)
    assert ok_lower is True
    assert abs(s_lower - 0.6) < 1e-5


def test_verify_rejects_empty_short_silent_and_invalid_cleanly():
    factory_called = False

    def factory(_p: Path, _t: int) -> FakeExtractor:
        nonlocal factory_called
        factory_called = True
        return FakeExtractor()

    verifier = WeSpeakerVerifier(extractor_factory=factory)
    ref = np.array([0.6, 0.8, 0.0, 0.0], dtype=np.float32)

    # Empty and too-short (< 0.3 s) audio rejected without even loading the model.
    assert verifier.verify(np.zeros(0, dtype=np.float32), ref) == (False, 0.0)
    assert verifier.verify(_tone(250.0, duration_s=0.1), ref) == (False, 0.0)
    assert verifier.verify(_tone(250.0, duration_s=0.29), ref) == (False, 0.0)
    assert not factory_called

    # Pure silence and constant DC offset rejected.
    assert verifier.verify(np.zeros(16000, dtype=np.float32), ref) == (False, 0.0)
    assert verifier.verify(np.full(16000, 0.25, dtype=np.float32), ref) == (False, 0.0)

    # Non-finite audio and invalid sample rate rejected.
    nan_audio = _tone(250.0)
    nan_audio[10] = np.nan
    assert verifier.verify(nan_audio, ref) == (False, 0.0)
    assert verifier.verify(_tone(250.0), ref, sample_rate=0) == (False, 0.0)

    # Invalid reference embeddings rejected.
    assert verifier.verify(_tone(250.0), np.zeros(4, dtype=np.float32)) == (False, 0.0)
    assert verifier.verify(_tone(250.0), np.zeros(0, dtype=np.float32)) == (False, 0.0)
    assert verifier.verify(_tone(250.0), np.array([np.nan, 1.0, 0.0, 0.0])) == (False, 0.0)
    # Dimension mismatch rejected cleanly.
    assert verifier.verify(_tone(250.0), np.array([1.0, 0.0], dtype=np.float32)) == (False, 0.0)

    # Extractor reporting not ready rejects cleanly in verify and raises in extract_embedding.
    not_ready = WeSpeakerVerifier(extractor_factory=lambda _p, _t: FakeExtractor(ready=False))
    assert not_ready.verify(_tone(250.0), ref) == (False, 0.0)
    with pytest.raises(ValueError, match="not ready"):
        not_ready.extract_embedding(_tone(250.0))


def test_save_and_load_voiceprint_roundtrip_and_permissions(tmp_path: Path):
    vp_path = tmp_path / "profile" / "voiceprint.json"
    assert load_voiceprint(vp_path) is None

    rng = np.random.default_rng(123)
    raw = rng.normal(0.0, 1.0, size=256).astype(np.float32) * 3.5
    saved = save_voiceprint(vp_path, raw)
    assert saved == vp_path
    assert vp_path.is_file()

    # Check POSIX 0600 permissions.
    if sys.platform != "win32":
        mode = stat.S_IMODE(vp_path.stat().st_mode)
        assert mode == 0o600

    # File must stay compact and store ONLY the vector metadata + floats (no audio/transcripts).
    text = vp_path.read_text(encoding="utf-8")
    assert len(text) < 8192
    data = json.loads(text)
    assert set(data.keys()) == {"version", "model", "dim", "dtype", "embedding"}
    assert data["dim"] == 256
    assert data["dtype"] == "float32"

    loaded = load_voiceprint(vp_path)
    assert loaded is not None
    assert loaded.dtype == np.float32
    assert loaded.shape == (256,)
    assert np.allclose(loaded, l2_normalize(raw), atol=1e-6)


def test_load_and_save_voiceprint_handle_invalid_inputs(tmp_path: Path):
    bad_files = [
        ("corrupt.json", "{not valid json"),
        ("wrong_version.json", json.dumps({"version": 99, "embedding": [1.0, 0.0]})),
        ("empty_vec.json", json.dumps({"version": 1, "embedding": []})),
        ("bool_vec.json", json.dumps({"version": 1, "embedding": [True, False]})),
        ("dim_mismatch.json", json.dumps({"version": 1, "dim": 4, "embedding": [1.0, 0.0]})),
        ("zero_vec.json", json.dumps({"version": 1, "dim": 2, "embedding": [0.0, 0.0]})),
    ]
    for name, content in bad_files:
        p = tmp_path / name
        p.write_text(content, encoding="utf-8")
        assert load_voiceprint(p) is None, f"Expected None for {name}"

    # Saving invalid embeddings raises and leaves no leftover temp files.
    out = tmp_path / "never_written.json"
    with pytest.raises(ValueError):
        save_voiceprint(out, np.zeros(4, dtype=np.float32))
    assert not out.exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_math_helpers_edge_cases():
    assert cosine_similarity(np.array([1.0, 0.0]), np.array([1.0, 0.0])) == pytest.approx(1.0)
    assert cosine_similarity(np.array([1.0, 0.0]), np.array([-1.0, 0.0])) == pytest.approx(-1.0)
    assert cosine_similarity(np.array([1.0, 0.0]), np.array([1.0, 0.0, 0.0])) == 0.0
    assert cosine_similarity(np.array([0.0, 0.0]), np.array([1.0, 0.0])) == 0.0
    assert cosine_similarity(np.array([np.nan, 0.0]), np.array([1.0, 0.0])) == 0.0

    with pytest.raises(ValueError):
        l2_normalize(np.zeros((2, 2), dtype=np.float32))


@pytest.mark.live
def test_live_wespeaker_onnx_cosine_similarity(tmp_path: Path):
    """Live local check (never run in CI): real WeSpeaker ONNX distinguishes same vs noise/other."""
    from vela.speech.models import MODELS, default_models_dir, is_model_installed
    from vela.speech.tts import EnglishTts

    models_dir = default_models_dir()
    if not is_model_installed(MODELS["speaker"], models_dir):
        pytest.skip("WeSpeaker ONNX model not installed")
    if not is_model_installed(MODELS["tts_en"], models_dir):
        pytest.skip("Piper TTS model not installed for synthetic speaker test")

    tts = EnglishTts(models_dir)
    enroll_wavs = []
    sr = 22050
    for sentence in (
        "Open Firefox and check the calendar for tomorrow.",
        "Turn the volume down a little bit and pause the music.",
        "Yes, I confirm this action with my own voice.",
    ):
        wav, sr = tts.synthesize(sentence)
        enroll_wavs.append(wav)
    test_same, sr_same = tts.synthesize("Yes, please go ahead and delete that old file.")
    tts.unload()

    verifier = WeSpeakerVerifier(models_dir)
    try:
        ref = verifier.enroll(enroll_wavs, sample_rate=sr)
        assert ref.shape == (256,)
        assert ref.dtype == np.float32
        assert abs(float(np.linalg.norm(ref)) - 1.0) < 1e-5

        # Persistence round-trip with real 256-dim embedding.
        vp_path = tmp_path / "owner_vp.json"
        save_voiceprint(vp_path, ref)
        loaded_ref = load_voiceprint(vp_path)
        assert loaded_ref is not None
        assert np.allclose(loaded_ref, ref, atol=1e-6)

        # Same speaker passes verification with high cosine similarity.
        same_ok, same_score = verifier.verify(test_same, loaded_ref, sample_rate=sr_same)
        assert same_ok is True
        assert same_score >= 0.65

        # Random white noise fails verification and scores far below same speaker.
        rng = np.random.default_rng(7)
        noise = rng.normal(0.0, 0.2, size=16000).astype(np.float32)
        noise_ok, noise_score = verifier.verify(noise, loaded_ref, sample_rate=16000)
        assert noise_ok is False
        assert noise_score < same_score - 0.3

        # Pitch-shifted voice (2x speed/pitch) simulates a different voice and scores much lower.
        shifted = test_same[::2]
        shifted_ok, shifted_score = verifier.verify(shifted, loaded_ref, sample_rate=sr_same)
        assert shifted_ok is False
        assert shifted_score < same_score - 0.2

        # Too-short slice is rejected cleanly with (False, 0.0).
        short_clip = test_same[: int(0.1 * sr_same)]
        assert verifier.verify(short_clip, loaded_ref, sample_rate=sr_same) == (False, 0.0)
    finally:
        verifier.unload()
        assert not verifier.is_loaded
