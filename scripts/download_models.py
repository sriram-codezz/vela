#!/usr/bin/env python3
"""Download ONNX models for Vela (Phase 1 benchmark & runtime).

Usage:
    python scripts/download_models.py                  # benchmark set (~391 MB)
    python scripts/download_models.py all              # all models (~482 MB)
    python scripts/download_models.py --list           # show models & status
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from vela.speech.models import (
    MODELS,
    PRESETS,
    default_models_dir,
    ensure_model,
    is_model_installed,
    resolve_model_ids,
)


def _cli_progress(filename: str, done: int, total: int) -> None:
    if total > 0:
        pct = min(100.0, done * 100.0 / total)
        mb_done = done / (1024 * 1024)
        mb_tot = total / (1024 * 1024)
        print(
            f"\r  {filename}: {mb_done:6.1f} / {mb_tot:6.1f} MB ({pct:5.1f}%)", end="", flush=True
        )
    else:
        mb_done = done / (1024 * 1024)
        print(f"\r  {filename}: {mb_done:6.1f} MB", end="", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download Vela ONNX models")
    parser.add_argument(
        "targets",
        nargs="*",
        default=["benchmark"],
        help=f"Presets ({', '.join(PRESETS)}) or model IDs ({', '.join(MODELS)})",
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=default_models_dir(),
        help="Destination models directory (default: OS data dir or $VELA_MODELS_DIR)",
    )
    parser.add_argument("--list", action="store_true", help="List available models and exit")
    parser.add_argument("--force", action="store_true", help="Re-download existing models")
    args = parser.parse_args(argv)

    if args.list:
        print(f"Models directory: {args.dir}\n")
        for mid, spec in MODELS.items():
            status = "installed" if is_model_installed(spec, args.dir) else "missing"
            flag = "" if spec.commercial_safe else " [non-commercial temp]"
            print(f"  {mid:<16} {spec.approx_mb:>4} MB  [{status:<9}]  {spec.description}{flag}")
        print(f"\nPresets: {', '.join(f'{k}={list(v)}' for k, v in PRESETS.items())}")
        return 0

    try:
        model_ids = resolve_model_ids(args.targets)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    total_mb = sum(MODELS[m].approx_mb for m in model_ids)
    print(f"Target directory: {args.dir}")
    print(f"Models ({len(model_ids)}, ~{total_mb} MB total): {', '.join(model_ids)}\n")

    for mid in model_ids:
        spec = MODELS[mid]
        if not args.force and is_model_installed(spec, args.dir):
            print(f"[skip] {mid} already installed")
            continue
        print(f"[get ] {mid} (~{spec.approx_mb} MB) — {spec.description}")
        ensure_model(mid, args.dir, force=args.force, progress=_cli_progress)
        print()  # newline after progress bar

    print("\nDone.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
