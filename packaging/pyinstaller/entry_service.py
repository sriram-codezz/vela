"""Console/background service entrypoint for frozen Vela builds (`vela-service`).

Defaults to `vela run` so systemd user units, desktop autostart, or `vela start`
can spawn the background voice service directly without a Python installation,
while also forwarding explicit CLI subcommands (such as `enroll`, `doctor`,
`speak`, `autostart`, or `update`) cleanly.
"""

from __future__ import annotations

import sys

from vela.__main__ import main

_CLI_SUBCOMMANDS = frozenset(
    {"doctor", "speak", "enroll", "run", "ui", "start", "autostart", "update"}
)


def run() -> int:
    args = sys.argv[1:]
    if args and (args[0] in _CLI_SUBCOMMANDS or args[0] in ("-h", "--help", "--version")):
        return main(args)
    return main(["run", *args])


if __name__ == "__main__":
    raise SystemExit(run())
