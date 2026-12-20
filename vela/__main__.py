"""`python -m vela` entry point (`doctor`, `speak`, `run`)."""

from __future__ import annotations

import argparse
import platform as _py_platform
import sys
from pathlib import Path

from . import __version__


def _safe_str(text: object) -> str:
    """Sanitize strings for console output (handles CRLF and narrow encodings on Windows)."""
    cleaned = " ".join(str(text).splitlines()).strip()
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    return cleaned.encode(encoding, errors="replace").decode(encoding, errors="replace")


def doctor() -> int:
    from .config import load_config, user_config_dir
    from .platform import get_platform

    print(f"Vela {__version__}  |  Python {sys.version.split()[0]}  |  {_py_platform.platform()}")
    plat = get_platform()
    print(f"Platform backend: {plat.name}")
    cfg = load_config()
    print(f"Config: defaults + {user_config_dir() / 'config.toml'}")
    print(f"Languages: {cfg['speech']['languages']}  reply: {cfg['speech']['reply_language']}")
    print(f"Volume now: {plat.get_volume()}")
    print(f"Screen locked: {plat.is_screen_locked()}")
    print(f"Known folders: {', '.join(sorted(plat.known_folders()))}")
    try:
        import sounddevice as sd

        print("Input devices:")
        for i, dev in enumerate(sd.query_devices()):
            if dev["max_input_channels"] > 0:
                name = _safe_str(dev["name"])
                print(f"  [{i}] {name}  ({int(dev['default_samplerate'])} Hz)")
    except ImportError:
        print("Input devices: install extras with  pip install -e .[audio]")
    return 0


def cmd_speak(text: str, models_dir: Path | None) -> int:
    from .audio.playback import play_audio
    from .speech.models import default_models_dir
    from .speech.tts import EnglishTts

    tts = EnglishTts(models_dir or default_models_dir())
    wav, sr = tts.synthesize(text)
    play_audio(wav, sr, blocking=True)
    return 0


def cmd_run(
    *,
    device: int | None,
    models_dir: Path | None,
    no_wake: bool,
    threshold: float | None,
) -> int:
    from .audio.capture import MicStream
    from .audio.playback import play_audio
    from .audio.vad import SileroVad
    from .audio.wake import OnnxWakeWordDetector
    from .config import load_config, user_config_dir
    from .platform import get_platform
    from .service.ipc import IpcServer
    from .service.loop import VoiceService
    from .service.state import AssistantState, ServiceEvent
    from .speech.models import default_models_dir
    from .speech.stt import DualRecognizer
    from .speech.tts import EnglishTts

    cfg = load_config()
    if threshold is not None:
        cfg.setdefault("wake", {})["threshold"] = threshold
    m_dir = models_dir or default_models_dir()

    plat = get_platform()
    wake = OnnxWakeWordDetector(m_dir, threshold=float(cfg["wake"]["threshold"]))
    vad = SileroVad(m_dir / "vad/silero_vad.onnx")
    stt = DualRecognizer(m_dir)
    tts = EnglishTts(m_dir, voice=str(cfg["speech"]["tts_voice"]))

    def on_event(ev: ServiceEvent) -> None:
        if ev.type == "state":
            print(f"\r\x1b[2K[{ev.state.value}]", flush=True)
        elif ev.type == "transcript":
            if ev.payload.get("empty"):
                print("  (no speech heard)", flush=True)
            else:
                ta = _safe_str(ev.payload.get("ta", ""))
                en = _safe_str(ev.payload.get("en", ""))
                lat = ev.payload.get("latency_s", 0.0)
                print(f"  TA: {ta}\n  EN: {en}  ({lat:.2f}s)", flush=True)
        elif ev.type == "reply":
            print(f"  Vela: {_safe_str(ev.payload.get('text', ''))}", flush=True)
        elif ev.type == "error":
            print(f"  ERROR: {_safe_str(ev.payload.get('message', ''))}", file=sys.stderr)

    ipc = IpcServer(user_config_dir() / "service.json")
    port = ipc.start()

    def _play(audio, sr):
        play_audio(audio, sr, blocking=True)

    service = VoiceService(
        platform=plat,
        wake=wake,
        vad=vad,
        stt=stt,
        tts=tts,
        play_audio=_play,
        ipc=ipc,
        config=cfg,
        on_event=on_event,
    )

    dev_arg = device if device is not None else cfg["audio"].get("input_device", "")
    print(f"Vela {__version__} voice service running on 127.0.0.1:{port} (Ctrl+C to stop).")
    if no_wake:
        print("Push-to-talk mode: press Enter to talk.")
    else:
        print(f"Say 'Hey Jarvis' to wake (threshold={service.wake_threshold}).")

    try:
        import time

        import numpy as np

        last_meter = 0.0
        peak_wake = 0.0
        with MicStream(device=dev_arg) as mic:
            while True:
                if no_wake and service.state == AssistantState.IDLE:
                    input("\nPress Enter to speak (Ctrl+C to quit)...")
                    mic.drain()
                    service.trigger_wake()
                frame = mic.read_frame(timeout=0.25)
                if frame is None:
                    service.maybe_unload_idle()
                    continue
                reply = service.feed_frame(frame)
                if service.state == AssistantState.IDLE and not no_wake:
                    if service.last_wake_score > peak_wake:
                        peak_wake = service.last_wake_score
                    now = time.monotonic()
                    if now - last_meter >= 0.2:
                        last_meter = now
                        rms = float(np.sqrt(np.mean(frame**2)))
                        bars = min(10, int(rms * 120))
                        meter = "#" * bars + "." * (10 - bars)
                        print(
                            f"\r  [idle] mic [{meter}]  wake={service.last_wake_score:.2f} "
                            f"(peak {peak_wake:.2f} / thr {service.wake_threshold:.2f})  "
                            "Say 'Hey Jarvis' ",
                            end="",
                            flush=True,
                        )
                else:
                    peak_wake = 0.0
                if reply is not None:
                    # Drop audio captured while TTS was speaking so it cannot self-trigger.
                    mic.drain()
    except KeyboardInterrupt:
        print("\nStopping Vela.")
    finally:
        stt.unload()
        tts.unload()
        ipc.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vela")
    parser.add_argument("--version", action="version", version=f"vela {__version__}")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("doctor", help="check this machine's setup")

    p_speak = sub.add_parser("speak", help="speak an English phrase via Piper TTS")
    p_speak.add_argument("text", help="English text to speak")
    p_speak.add_argument("--models-dir", type=Path, default=None)

    p_run = sub.add_parser("run", help="start the Phase 2 live voice loop")
    p_run.add_argument("--device", type=int, default=None, help="input mic device index")
    p_run.add_argument("--models-dir", type=Path, default=None)
    p_run.add_argument("--no-wake", action="store_true", help="press Enter instead of wake word")
    p_run.add_argument("--threshold", type=float, default=None, help="wake-word threshold")

    args = parser.parse_args(argv)
    if args.cmd == "doctor":
        return doctor()
    if args.cmd == "speak":
        return cmd_speak(args.text, args.models_dir)
    if args.cmd == "run":
        return cmd_run(
            device=args.device,
            models_dir=args.models_dir,
            no_wake=args.no_wake,
            threshold=args.threshold,
        )
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
