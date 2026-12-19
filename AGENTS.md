# AGENTS.md — rules for every AI agent (and human) working on Vela

Vela is developed **simultaneously on two machines**, each with its own
Antigravity agent, coordinating ONLY through GitHub (`sriram-codezz/vela`).
The agents cannot message each other directly: issues, PRs, and comments are
the communication channel.

## Who owns what

| Area | Owner machine | Branch prefix |
|---|---|---|
| `vela/platform/linux.py`, Linux packaging (AppImage/.deb), systemd unit | **Linux** (Linux Mint 22.3, X11, 7 GB RAM — the minimum spec) | `linux/` |
| `vela/platform/windows.py`, Windows service/autostart, Inno Setup installer | **Windows** | `win/` |
| Shared code: `audio/`, `speech/`, `brain/`, `skills/`, `safety`, `service/`, `ui/`, `lang/` | **Linux** by default; Windows may take an issue by assigning it | `linux/` or `win/` |
| `vela/platform/base.py` (the contract) | **Both** — see below | `contract/` |

Before starting work: pick an open issue with your label
(`platform:windows` or `platform:linux`), comment `Taking this — <machine>`,
and create a branch `<prefix>/<issue-number>-short-name`.

## The contract (`vela/platform/base.py`)
- It is the only interface between shared code and OS code.
- Changing it requires a PR labelled `contract` that updates `linux.py`,
  `windows.py` and `fake.py` together, and the other machine must approve it
  (a comment "contract OK — <machine>" counts).
- `tests/test_platform_contract.py` fails if any implementation drifts.

## Merge rules
- Never push to `main` directly. Open a PR; CI runs on **windows-latest and
  ubuntu-latest**; merge only when both are green.
- Rebase on `main` before merging; keep PRs small (one issue each).
- Add a line to `docs/PROGRESS.md` in every PR.

## Hard rules (from the agreed plan — do not change without the owner)
1. Replies are always **English**; input is mixed Tamil + English.
2. **No PyTorch / NeMo at runtime.** Models run through ONNX
   (sherpa-onnx / onnxruntime). Torch may be used only in offline export scripts.
3. Budgets: idle ≤150 MB RAM & ≤3 % of one core; active ≤800 MB extra;
   local LLM refuses to load if <2.5 GB free; simple command ≤2 s.
4. Risky actions (delete, install, shutdown, restart, model-written shell)
   need a spoken "yes" that **matches the owner voiceprint**; otherwise reject.
   Silence/unclear = no. Deleting = move to Trash/Recycle Bin. No actions while
   the screen is locked. Web text can never trigger actions.
5. No audio or transcripts saved to disk. The only personal file is the
   encrypted owner profile, written only on "remember that…".
6. API keys only in the OS keyring, never in config files or logs.
7. No admin rights required for anything. Never freeze other apps.
8. Tests must never perform real shutdowns, deletes, or volume changes:
   inject fake runners (see `tests/test_linux_platform.py`). Tests that touch
   real hardware are marked `@pytest.mark.live` and never run in CI.

## Dev setup
```
python -m venv .venv
# Linux:   .venv/bin/pip install -e ".[dev,audio]"
# Windows: .venv\Scripts\pip install -e ".[dev,audio,windows]"
pytest -q -m "not live"
ruff check . && ruff format --check .
python -m vela doctor
```
Python **3.12** exactly.
