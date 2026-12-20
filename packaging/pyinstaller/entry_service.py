"""Console/background service entrypoint for frozen Vela builds (`vela-service`).

Invokes `vela run` so systemd user units, desktop autostart, or `vela start` can spawn
the background voice service directly without a Python installation.
"""

from __future__ import annotations

import sys

from vela.__main__ import main


def run() -> int:
    return main(["run", *sys.argv[1:]])


if __name__ == "__main__":
    raise SystemExit(run())
