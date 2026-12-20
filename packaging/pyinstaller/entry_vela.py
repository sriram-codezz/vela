"""Windowed GUI entrypoint for frozen Vela desktop builds (`vela`).

Defaults to `vela start` when launched without a subcommand (e.g. from the Start Menu,
desktop shortcut, or login autostart) while preserving normal CLI subcommands.
"""

from __future__ import annotations

import sys

from vela.__main__ import main


def run() -> int:
    args = sys.argv[1:]
    if not args or (args[0].startswith("-") and args[0] not in ("-h", "--help", "--version")):
        args = ["start", *args]
    return main(args)


if __name__ == "__main__":
    raise SystemExit(run())
