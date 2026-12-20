#!/usr/bin/env python3
"""Phase 1 benchmark: measures ONNX idle RAM, active RAM, dual-STT latency, and accuracy.

Usage:
    python scripts/benchmark.py                     # benchmark WAVs in ./recordings/
    python scripts/benchmark.py --smoke             # synthetic 2.5s audio (budget/speed check)
    python scripts/benchmark.py --threads 4 --parallel
"""

from __future__ import annotations

import argparse
import ctypes
import gc
import json
import sys
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from vela.audio.preprocess import clean_speech_audio
from vela.config import load_config
from vela.speech.benchmark import (
    BenchmarkSummary,
    BudgetSpec,
    ResourceMetrics,
    UtteranceResult,
    format_markdown_report,
    score_transcripts,
)
from vela.speech.models import MODELS, default_models_dir, is_model_installed

SENTENCES_FILE = Path(__file__).resolve().parent / "sentences.json"
DEFAULT_RECORDINGS = Path(__file__).resolve().parent.parent / "recordings"


def _rss_mb() -> float:
    import psutil

    return psutil.Process().memory_info().rss / (1024 * 1024)


def _read_wav_float32(path: Path) -> tuple[object, int]:
    import numpy as np

    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        frames = wf.readframes(wf.getnframes())
    pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if nch > 1:
        pcm = pcm.reshape(-1, nch).mean(axis=1)
    return pcm, sr


def _load_idle_sessions(models_dir: Path) -> list[object]:
    """Load Silero VAD + openWakeWord ONNX sessions to measure real idle RSS."""
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.inter_op_num_threads = 1
    sessions: list[object] = []
    for rel in (
        "vad/silero_vad.onnx",
        "wake/melspectrogram.onnx",
        "wake/embedding_model.onnx",
        "wake/hey_jarvis_v0.1.onnx",
    ):
        p = models_dir / rel
        if p.is_file():
            sessions.append(ort.InferenceSession(str(p), opts, providers=["CPUExecutionProvider"]))
    return sessions


def _decode(recognizer, audio, sample_rate: int) -> str:
    stream = recognizer.create_stream()
    stream.accept_waveform(sample_rate, audio)
    recognizer.decode_stream(stream)
    return stream.result.text.strip()


def _decode_pair(
    rec_ta,
    rec_en,
    audio,
    sr: int,
    pool: ThreadPoolExecutor | None,
) -> tuple[str, str, float]:
    start = time.perf_counter()
    if pool is not None:
        f_ta = pool.submit(_decode, rec_ta, audio, sr)
        f_en = pool.submit(_decode, rec_en, audio, sr)
        ta_text, en_text = f_ta.result(), f_en.result()
    else:
        ta_text = _decode(rec_ta, audio, sr)
        en_text = _decode(rec_en, audio, sr)
    return ta_text, en_text, time.perf_counter() - start


def run_benchmark(
    models_dir: Path,
    recordings_dir: Path,
    *,
    threads: int,
    parallel: bool,
    smoke: bool,
) -> BenchmarkSummary:
    import numpy as np
    import sherpa_onnx

    for mid in ("stt_ta", "stt_en"):
        if not is_model_installed(MODELS[mid], models_dir):
            raise FileNotFoundError(
                f"Model '{mid}' missing in {models_dir}. Run: python scripts/download_models.py"
            )

    cfg = load_config()
    budget = BudgetSpec(
        idle_ram_mb=float(cfg["budget"]["idle_ram_mb"]),
        active_extra_ram_mb=float(cfg["budget"]["active_extra_ram_mb"]),
        simple_command_latency_s=float(cfg["budget"]["simple_command_latency_s"]),
    )

    # 1. Measure idle RAM (wake word + Silero VAD sessions loaded).
    idle_sessions = _load_idle_sessions(models_dir)
    gc.collect()
    idle_ram_mb = _rss_mb()

    # 2. Load Tamil (IndicConformer) + English (Whisper-base.en) ONNX recognizers.
    ta_threads = max(1, min(2, threads // 2)) if parallel else threads
    en_threads = max(1, threads - ta_threads) if parallel else threads
    t0 = time.perf_counter()
    rec_ta = sherpa_onnx.OfflineRecognizer.from_nemo_ctc(
        model=str(models_dir / "stt/ta/model.int8.onnx"),
        tokens=str(models_dir / "stt/ta/tokens.txt"),
        num_threads=ta_threads,
        decoding_method="greedy_search",
    )
    rec_en = sherpa_onnx.OfflineRecognizer.from_whisper(
        encoder=str(models_dir / "stt/en_whisper/encoder.int8.onnx"),
        decoder=str(models_dir / "stt/en_whisper/decoder.int8.onnx"),
        tokens=str(models_dir / "stt/en_whisper/tokens.txt"),
        language="en",
        task="transcribe",
        num_threads=en_threads,
        decoding_method="greedy_search",
    )
    stt_load_s = time.perf_counter() - t0
    active_ram_mb = _rss_mb()
    active_extra_mb = max(0.0, active_ram_mb - idle_ram_mb)

    # 3. Run utterances.
    results: list[UtteranceResult] = []
    pool = ThreadPoolExecutor(max_workers=2) if parallel else None

    try:
        if smoke:
            # 3 synthetic 2.5s utterances to test latency and RAM without a mic.
            rng = np.random.default_rng(42)
            for i in range(3):
                clip = (rng.standard_normal(int(16000 * 2.5)) * 0.01).astype(np.float32)
                ta_t, en_t, dt = _decode_pair(rec_ta, rec_en, clip, 16000, pool)
                results.append(
                    UtteranceResult(
                        id=f"smoke_{i + 1}",
                        category="smoke",
                        prompt="(2.5s synthetic audio)",
                        expected_intent="none",
                        ta_text=ta_t,
                        en_text=en_t,
                        latency_s=dt,
                        matched=True,
                        matched_by="smoke",
                    )
                )
        else:
            sentences = json.loads(SENTENCES_FILE.read_text(encoding="utf-8"))
            for item in sentences:
                wav_path = recordings_dir / f"{item['id']}.wav"
                if not wav_path.is_file():
                    continue
                audio, sr = _read_wav_float32(wav_path)
                audio = clean_speech_audio(audio, sr)
                ta_t, en_t, dt = _decode_pair(rec_ta, rec_en, audio, sr, pool)
                matched, by = score_transcripts(ta_t, en_t, item["keywords"])
                results.append(
                    UtteranceResult(
                        id=item["id"],
                        category=item["category"],
                        prompt=item["prompt"],
                        expected_intent=item["expected_intent"],
                        ta_text=ta_t,
                        en_text=en_t,
                        latency_s=dt,
                        matched=matched,
                        matched_by=by,
                    )
                )
    finally:
        if pool is not None:
            pool.shutdown(wait=True)

    # 4. Verify unloading frees memory back to the OS (glibc needs malloc_trim on Linux).
    del rec_ta, rec_en
    gc.collect()
    if sys.platform.startswith("linux"):
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except OSError:
            pass
    after_unload_mb = _rss_mb()
    _ = len(idle_sessions)  # keep idle sessions alive until after measurement

    resources = ResourceMetrics(
        idle_ram_mb=idle_ram_mb,
        active_extra_ram_mb=active_extra_mb,
        stt_load_s=stt_load_s,
        after_unload_ram_mb=after_unload_mb,
    )
    return BenchmarkSummary(results=results, resources=resources, budget=budget)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Vela Phase 1 speech benchmark")
    parser.add_argument("--models-dir", type=Path, default=default_models_dir())
    parser.add_argument("--recordings", type=Path, default=DEFAULT_RECORDINGS)
    parser.add_argument("--threads", type=int, default=4, help="Total CPU threads for STT")
    parser.add_argument(
        "--parallel",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Run Tamil and English recognizers in parallel (default: on)",
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Run 3 synthetic 2.5s clips to test RAM/latency without recordings",
    )
    parser.add_argument("--report", type=Path, default=None, help="Optional markdown report output")
    args = parser.parse_args(argv)

    try:
        summary = run_benchmark(
            args.models_dir,
            args.recordings,
            threads=args.threads,
            parallel=args.parallel,
            smoke=args.smoke,
        )
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if not args.smoke and summary.total == 0:
        print(
            f"No recordings found in {args.recordings}.\n"
            "Record sentences with: python scripts/record_benchmark.py\n"
            "Or run a synthetic RAM/speed check with: python scripts/benchmark.py --smoke",
            file=sys.stderr,
        )
        return 1

    mode = (
        f"smoke, {'parallel' if args.parallel else 'sequential'}, {args.threads} threads"
        if args.smoke
        else f"recorded, {'parallel' if args.parallel else 'sequential'}, {args.threads} threads"
    )
    md = format_markdown_report(summary, mode)
    print(md)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(md, encoding="utf-8")
        print(f"Saved report to {args.report}")

    checks = summary.budget_checks()
    return 0 if all(checks.values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
