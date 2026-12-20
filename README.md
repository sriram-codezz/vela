<div align="center">

<img src="packaging/assets/vela-icon.svg" alt="Vela monochrome orb icon" width="112" height="112" />

# Vela

**An offline-first Tamil + English voice assistant for Windows & Linux.**
*Understands mixed English & Tanglish — replies in crisp English — built for everyday laptops.*

<p>
  <a href="https://github.com/sriram-codezz/vela/releases/latest">
    <img src="https://img.shields.io/github/v/release/sriram-codezz/vela?style=flat-square&color=111111&labelColor=262626&label=Release" alt="Latest Release" />
  </a>
  <a href="https://github.com/sriram-codezz/vela/actions/workflows/ci.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/sriram-codezz/vela/ci.yml?branch=main&style=flat-square&labelColor=262626&label=CI" alt="CI Status" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-111111?style=flat-square&labelColor=262626" alt="MIT License" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.12-111111?style=flat-square&labelColor=262626" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/Runtime-Pure%20ONNX%20(No%20PyTorch)-111111?style=flat-square&labelColor=262626" alt="Pure ONNX" />
  <img src="https://img.shields.io/badge/Platforms-Windows%2010%2F11%20%7C%20Linux-111111?style=flat-square&labelColor=262626" alt="Windows and Linux" />
</p>

<p>
  <a href="#install-one-package-ready-to-run"><b>Download &amp; Install</b></a> &nbsp;·&nbsp;
  <a href="#highlights"><b>Highlights</b></a> &nbsp;·&nbsp;
  <a href="#example-commands"><b>Voice Commands</b></a> &nbsp;·&nbsp;
  <a href="#architecture"><b>Architecture</b></a> &nbsp;·&nbsp;
  <a href="#updates"><b>Updates</b></a> &nbsp;·&nbsp;
  <a href="#develop-from-source"><b>Develop</b></a>
</p>

</div>

---

## Install (One Package, Ready to Run)

### Windows 10 / 11 (Recommended)
1. Download **`Vela-<version>-Setup.exe`** (~54 MB) from the [**Latest GitHub Release**](https://github.com/sriram-codezz/vela/releases/latest).
2. Double-click to install — **no Python, no terminal, and no administrator/UAC prompt required** (installs per-user into `%LOCALAPPDATA%\Programs\Vela`).
3. Vela automatically registers for **Windows login startup**, launches into the system tray, and opens the **First-Run Setup Wizard** to download the ONNX voice models once.

> Need a single air-gapped installer? Build or use the `-offline-full-Setup.exe` variant (see [docs/PUBLISH.md](docs/PUBLISH.md)).

### Linux (Ubuntu / Linux Mint / Debian)
Download **`vela_<version>_amd64.deb`** from the [**Latest GitHub Release**](https://github.com/sriram-codezz/vela/releases/latest) and install:
```bash
sudo apt install ./vela_*_amd64.deb
```
Installs the monochrome orb launcher, desktop autostart entry, and user-level `systemd` voice service (`CPUWeight=20`).

---

## Highlights

| | Feature | Details |
|---|---|---|
| **Mixed Speech** | **English + Tanglish Dual-STT** | Runs English `Whisper-base.en` and Tamil `IndicConformer` in parallel via ONNX — naturally understands *"Chrome open pannu"* or *"Volume konjam kuraichudu"* and replies in English (`Piper`). |
| **Orb UI** | **Monochrome Plasma Orb** | Separate-process PySide6 floating orb & system tray icon that wakes on speech, visualizes live voice levels, and dissolves back to the tray when idle. |
| **Security** | **Owner Voiceprint Gate** | Risky actions (Move to Trash, shutdown, restart, logout) require a spoken **"yes"** verified against the enrolled **WeSpeaker** owner voiceprint. Never permanently deletes files, never acts while the screen is locked. |
| **Privacy** | **100% Local Speech** | Zero audio or transcripts are ever saved to disk or sent to the cloud. API keys (for upcoming cloud LLM) live strictly in the OS keyring. |
| **Lightweight** | **Pure ONNX — Zero PyTorch** | Designed for 7 GB RAM laptops without slowing other apps: **≤150 MB RAM & ≤3% CPU idle**, automatic media pause/resume while listening, and background/active OS process priority scaling. |
| **Future-Proof** | **Built-In In-Place Updates** | Check and install new GitHub Releases directly from **Settings → Updates** or `vela update --install` with SHA-256 verification and preserved user models/config. |

---

## Example Commands

Say **"Hey Jarvis"** *(temporary wake word until custom **"Hey Vela"** in v1.1)*, then speak naturally in English or Tanglish:

| Category | English | Tanglish |
|---|---|---|
| **Apps** | *"Open Chrome"* / *"Close Notepad"* | *"Chrome open pannu"* / *"Calculator close pannu"* |
| **Audio** | *"Set volume to 50"* / *"Mute"* | *"Volume konjam kuraichudu"* / *"Sound full vai"* |
| **Media** | *"Next song"* / *"Pause music"* | *"Next paatu podu"* / *"Music stop pannu"* |
| **Screen** | *"Set brightness to 70"* | *"Brightness kammi pannu"* |
| **Files** | *"Open downloads folder"* | *"Downloads folder open pannu"* |
| **Timers** | *"Set a timer for 5 minutes"* | *"5 minute timer vai"* |
| **Safe Delete** | *"Move old report to trash"* *(owner voiceprint required)* | *"Old report trash-la podu"* *(owner voiceprint required)* |
| **Power** | *"Lock the screen"* / *"Restart computer"* *(owner voiceprint required)* | *"Screen lock pannu"* / *"System restart pannu"* *(owner voiceprint required)* |

---

## Architecture

```mermaid
flowchart LR
  MIC["Microphone<br/>16 kHz + 120 Hz HPF"] --> WW["Wake Word<br/>(Always Loaded)"]
  WW --> VAD["Silero VAD<br/>(Until Silence)"]
  VAD --> STT["Dual ONNX STT<br/>Whisper-base.en + IndicConformer"]
  STT --> ROUTER["Command Router<br/>& Language Packs"]
  ROUTER --> SAFE{"Risky Action?"}
  SAFE -->|Safe| SKILL["OS Skills<br/>Windows / Linux"]
  SAFE -->|Risky| VP["Owner Voiceprint<br/>(WeSpeaker ONNX)"]
  VP -->|Verified 'Yes'| SKILL
  VP -->|Mismatch / Silence| CANCEL["Rejected Safely"]
  SKILL --> TTS["Piper English TTS<br/>+ Monochrome Orb UI"]
```

Vela runs as **two decoupled processes** talking over authenticated local loopback IPC:
1. **`vela-service`** — lightweight background voice engine (audio, ONNX models, skills, safety gate).
2. **`vela`** — separate PySide6 monochrome orb overlay, system tray, Settings, and Setup Wizard. Closing the UI frees its RAM while voice control stays active.

---

## Roadmap & Status

| Phase | Scope | Status |
|---|---|---|
| **Phase 0** | Cross-platform contract (`Windows` + `Linux`), CI matrix, config, `vela doctor` | **Done** |
| **Phase 1** | ONNX model registry, 30-sentence benchmark, Whisper-base.en + IndicConformer + 120 Hz HPF | **Done** |
| **Phase 2** | Background voice service, wake word, Silero VAD, dual-STT, Piper TTS, local IPC | **Done** |
| **Phase 3** | Offline English/Tanglish command router, skills, safety gate, WeSpeaker owner voiceprint, follow-up listening | **Done** |
| **Phase 4** | Monochrome plasma orb PySide6 UI, tray, Settings, First-Run Setup Wizard, login autostart, Windows & Linux installers, GitHub Releases updater | **Done (`v0.1.0`)** |
| **Phase 5** | Local (`llama-server` / Ollama) & optional cloud LLM, Open-Meteo weather, encrypted *"remember that…"* owner memory | *Next* |
| **v1.1** | Custom commercially safe **"Hey Vela"** wake word, whistle wake-up, full Wayland support | *Planned* |

---

## Updates

Installed copies of Vela stay up to date cleanly without losing your settings, voiceprint, or downloaded ONNX models:
- **In-App**: Open **Tray → Settings → Updates → Check for Updates** → **Download & Install**.
- **CLI**: Run `vela update` to check, or `vela update --install` to download, verify `SHA256SUMS.txt`, and upgrade in place.
- **Maintainers**: Bump version in `pyproject.toml`, `vela/__init__.py`, and `packaging/windows/vela.iss`, then push a `v*` tag — [.github/workflows/release.yml](.github/workflows/release.yml) automatically builds and publishes Windows + Linux installers with SHA-256 checksums.

---

## Develop from Source

Requires **Python 3.12**.

```bash
# 1. Create virtualenv and install extras
python -m venv .venv
# Windows:
.venv\Scripts\pip install -e ".[dev,audio,speech,ui,windows]"
# Linux (also install Qt X11 cursor lib: sudo apt install libxcb-cursor0):
.venv/bin/pip install -e ".[dev,audio,speech,ui]"

# 2. Run checks & verify hardware
pytest -q -m "not live"
ruff check . && ruff format --check .
python -m vela doctor

# 3. Launch desktop app (or preview the orb without models)
python -m vela ui --demo
python -m vela start
```

### Documentation
- [**docs/PLAN.md**](docs/PLAN.md) — full architecture, design decisions, and resource budgets
- [**docs/PUBLISH.md**](docs/PUBLISH.md) — building Windows `.exe` and Linux `.deb` / AppImage installers (online & offline-full)
- [**docs/MODELS.md**](docs/MODELS.md) — ONNX model registry, sizes, and licenses
- [**docs/PROGRESS.md**](docs/PROGRESS.md) — chronological merge & milestone log
- [**AGENTS.md**](AGENTS.md) — contributor & multi-machine development rules

---

## Licenses

- **Source code**: [MIT License](LICENSE).
- **ONNX models**: downloaded separately (or bundled in offline-full builds) and retain their upstream licenses — see [docs/MODELS.md](docs/MODELS.md).
- **Wake word notice**: the temporary v1.0 `hey_jarvis` wake-word model is licensed under **CC BY-NC-SA 4.0 (non-commercial)** and will be replaced by our own commercially safe `hey_vela` model in v1.1.
