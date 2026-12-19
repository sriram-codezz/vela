"""`python -m vela` entry point. Phase 0 only has `doctor`."""

from __future__ import annotations

import argparse
import platform as _py_platform
import sys

from . import __version__


def _configure_stdio() -> None:
    """Avoid UnicodeEncodeError on Windows consoles with cp1252/legacy codepages."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(errors="replace")
            except (OSError, ValueError):
                pass


def doctor() -> int:
    from .config import load_config, user_config_dir
    from .platform import get_platform

    _configure_stdio()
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
                name = " ".join(str(dev["name"]).split())
                print(f"  [{i}] {name}  ({int(dev['default_samplerate'])} Hz)")
    except ImportError:
        print("Input devices: install extras with  pip install -e .[audio]")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vela")
    parser.add_argument("--version", action="version", version=f"vela {__version__}")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("doctor", help="check this machine's setup")
    args = parser.parse_args(argv)
    if args.cmd == "doctor":
        return doctor()
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
