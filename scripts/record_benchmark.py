#!/usr/bin/env python3
"""Record the 20 Phase 1 benchmark sentences (English and Tanglish / mixed).

Recordings are saved locally in ./recordings/ (gitignored — never pushed to GitHub).
Re-run at any time to resume skipped or remaining sentences.
"""

from __future__ import annotations

import argparse
import json
import wave
from pathlib import Path

SAMPLE_RATE = 16000
CHANNELS = 1
SENTENCES_FILE = Path(__file__).resolve().parent / "sentences.json"
DEFAULT_OUT_DIR = Path(__file__).resolve().parent.parent / "recordings"


def load_sentences(path: Path = SENTENCES_FILE) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def list_input_devices() -> list[tuple[int, str, int]]:
    import sounddevice as sd

    devices = []
    for idx, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] > 0:
            devices.append((idx, str(dev["name"]), int(dev["default_samplerate"])))
    return devices


def record_clip(device: int | None, max_seconds: float = 8.0) -> bytes:
    """Record 16 kHz mono int16 PCM until user presses Enter or max_seconds elapses."""
    import time

    import numpy as np
    import sounddevice as sd

    chunks: list[np.ndarray] = []
    ready = False

    def callback(indata, frames, time_info, status):  # noqa: ARG001
        if ready:
            chunks.append(indata.copy())

    with sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=CHANNELS,
        dtype="int16",
        device=device,
        callback=callback,
    ):
        # Skip initial 200 ms so hardware open-stream click/pop is never captured.
        time.sleep(0.2)
        ready = True
        input("  Recording... speak now, then press Enter to stop ")

    if not chunks:
        return b""
    audio = np.concatenate(chunks, axis=0)
    max_samples = int(max_seconds * SAMPLE_RATE)
    if len(audio) > max_samples:
        audio = audio[:max_samples]
    return audio.tobytes()


def write_wav(path: Path, pcm_bytes: bytes, sample_rate: int = SAMPLE_RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(2)  # int16
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)


def peak_rms(pcm_bytes: bytes) -> tuple[float, float]:
    import numpy as np

    if not pcm_bytes:
        return 0.0, 0.0
    arr = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    return float(np.max(np.abs(arr))), float(np.sqrt(np.mean(arr**2)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record Phase 1 benchmark sentences")
    parser.add_argument("--device", type=int, default=None, help="Input device index")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR, help="Output WAV folder")
    parser.add_argument("--list-devices", action="store_true", help="List microphones and exit")
    parser.add_argument("--redo", action="store_true", help="Re-record already saved clips")
    parser.add_argument("--only", choices=["mixed", "en"], help="Record only one category")
    args = parser.parse_args(argv)

    if args.list_devices:
        for idx, name, rate in list_input_devices():
            print(f"  [{idx}] {name} ({rate} Hz)")
        return 0

    device = args.device
    if device is None:
        devs = list_input_devices()
        print("Available microphones:")
        for idx, name, rate in devs:
            print(f"  [{idx}] {name} ({rate} Hz)")
        choice = input("Pick microphone index (Enter for system default): ").strip()
        if choice:
            device = int(choice)

    sentences = load_sentences()
    if args.only:
        sentences = [s for s in sentences if s["category"] == args.only]

    print(f"\nSaving WAVs to {args.out} (gitignored, stays on this machine).")
    print("Controls: Enter = record, s = skip, r = re-record after take, q = quit.\n")

    recorded = 0
    for i, item in enumerate(sentences, 1):
        wav_path = args.out / f"{item['id']}.wav"
        if wav_path.exists() and not args.redo:
            print(f"[{i:02d}/{len(sentences)}] {item['id']} already recorded — skipping")
            continue

        while True:
            print(f"\n[{i:02d}/{len(sentences)}] ({item['category']})  Say:  {item['prompt']}")
            cmd = input("  Press Enter to start (or s=skip, q=quit): ").strip().lower()
            if cmd == "q":
                print(f"\nStopped. Recorded {recorded} clips in this session.")
                return 0
            if cmd == "s":
                break

            pcm = record_clip(device)
            dur = len(pcm) / (SAMPLE_RATE * 2)
            peak, rms = peak_rms(pcm)
            print(f"  Captured {dur:.2f}s  |  peak={peak:.2f}  rms={rms:.3f}")
            if peak < 0.03:
                print("  WARNING: very quiet — check your mic level or pick another device.")
            elif peak > 0.98:
                print("  WARNING: clipping — move slightly back from the mic.")

            action = input("  [Enter]=keep, r=retry, s=skip, q=quit: ").strip().lower()
            if action == "r":
                continue
            if action == "q":
                return 0
            if action == "s":
                break
            write_wav(wav_path, pcm)
            recorded += 1
            break

    print(f"\nDone! Recorded {recorded} new clips in {args.out}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
