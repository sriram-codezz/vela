# Publishing & Installing Vela

This guide explains how to run Vela as a normal desktop app with login startup today, and how to build distributable **Linux (`.deb` + AppImage)** and **Windows (`.exe`)** installers in both **small online** and **offline-full** variants (see [docs/PLAN.md](PLAN.md) Decision Q20).

All runtime models execute through ONNX (`sherpa-onnx` / `onnxruntime`) — **PyTorch and NeMo are never bundled** (Hard Rule #2). Building and installing per-user requires **no administrator / sudo rights** (Hard Rule #7).

---

## 1. Quick Start on Linux Mint / Ubuntu (Right Now)

1. Ensure Qt 6's X11 cursor library is installed (needed once on Linux X11):
   ```bash
   sudo apt install libxcb-cursor0
   ```
2. Install Vela with audio, speech, and desktop UI extras in your Python 3.12 virtualenv:
   ```bash
   python3.12 -m venv .venv
   .venv/bin/pip install -e ".[audio,speech,ui]"
   ```
3. Download ONNX speech & wake models (or skip and use the First-Run Setup Wizard):
   ```bash
   .venv/bin/python scripts/download_models.py --preset all
   ```
4. Enable automatic startup at desktop login (writes user-level systemd unit + XDG autostart entry, no `sudo` needed):
   ```bash
   .venv/bin/vela autostart enable
   ```
5. Start Vela now (launches the background voice service + system tray orb UI):
   ```bash
   .venv/bin/vela start
   ```

> **Tip:** Check or remove login startup at any time with `vela autostart status` and `vela autostart disable`.

---

## 2. Building Linux Packages (`.deb` and AppImage)

### Optional: Freeze Standalone Binaries with PyInstaller

To ship a self-contained bundle that does not require Python on the target machine:

```bash
.venv/bin/pip install pyinstaller
.venv/bin/pyinstaller --noconfirm packaging/pyinstaller/vela.spec
```

This creates `dist/vela/` containing both `vela` (windowed GUI entrypoint calling `vela start`) and `vela-service` (background voice service), bundling `vela/default_config.toml`, `vela/lang/*`, and `packaging/assets/vela-icon.*`, while explicitly excluding `torch`, `torchaudio`, `torchvision`, and `nemo`.

### Debian / Ubuntu / Linux Mint `.deb`

Built with `dpkg-deb --root-owner-group --build` — **no `sudo` required**:

```bash
# Small online installer (~150 MB when frozen; downloads ONNX models on first run)
./packaging/linux/build_deb.sh

# Offline-full installer (bundles ~/.local/share/vela/models into /usr/share/vela/models)
./packaging/linux/build_deb.sh --offline-full
```

Output:
- `dist/vela_<version>_amd64.deb`
- `dist/vela_<version>_offline-full_amd64.deb`

The `.deb` declares `Depends: libxcb-cursor0` and installs `/usr/bin/vela`, `/usr/bin/vela-service`, `/usr/share/applications/vela.desktop`, `/etc/xdg/autostart/vela-ui-autostart.desktop`, `/usr/lib/systemd/user/vela.service` (`CPUWeight=20`, `Restart=on-failure`), and the monochrome orb icon.

### Portable Linux AppImage

```bash
# Small online AppImage
./packaging/linux/build_appimage.sh

# Offline-full AppImage (bundles ~/.local/share/vela/models into AppDir/usr/share/vela/models)
./packaging/linux/build_appimage.sh --offline-full
```

`build_appimage.sh` prepares `build/Vela.AppDir` with `AppRun`, `vela.desktop`, `vela-icon.png`, and `libxcb-cursor.so.0` (if present on the build machine). If `appimagetool` is on `PATH`, it immediately produces `dist/Vela-<version>-x86_64.AppImage`; otherwise it prints the exact one-line `appimagetool` command to finalize it.

---

## 3. Building the Windows Installer (`.exe`)

Run on Windows with Python 3.12 and [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`iscc`) installed:

1. Install Vela runtime + Windows + PyInstaller dependencies:
   ```powershell
   python -m venv .venv
   .venv\Scripts\pip install -e ".[audio,speech,ui,windows]" pyinstaller pillow
   ```
2. Build the single-package Windows installer with one command (freezes `dist\vela\`, verifies zero PyTorch/NeMo files, compiles `Vela-<version>-Setup.exe`, and writes `dist\SHA256SUMS.txt`):
   ```powershell
   # Small online installer (downloads ONNX models on first run)
   .\packaging\windows\build_installer.ps1

   # Offline-full installer (bundles pre-downloaded ONNX models into %LOCALAPPDATA%\vela\models)
   .\packaging\windows\build_installer.ps1 -OfflineFull
   ```
   Or invoke PyInstaller and Inno Setup manually:
   ```powershell
   .venv\Scripts\pyinstaller --noconfirm packaging\pyinstaller\vela.spec
   iscc packaging\windows\vela.iss
   iscc /DOFFLINE_FULL /DModelsSourceDir="%LOCALAPPDATA%\vela\models" packaging\windows\vela.iss
   ```

Output:
- `dist\Vela-<version>-Setup.exe`
- `dist\Vela-<version>-offline-full-Setup.exe`

Installer & update behavior:
- Uses `PrivilegesRequired=lowest` — installs per-user into `%LOCALAPPDATA%\Programs\Vela` with **zero UAC / administrator prompts**.
- Creates a Start Menu shortcut, optional Desktop icon, and an enabled-by-default **"Start Vela at Windows login"** entry under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` (`"...\Vela\vela.exe" start`).
- Launches Vela (`vela.exe start`) automatically at the end of installation (and after silent upgrades).
- **Future-proof in-place updates**: uses a fixed `AppId`, stops running `vela.exe`/`vela-service.exe` cleanly before upgrading, clears stale `_internal` binaries, and preserves user config (`%APPDATA%\vela`) and downloaded ONNX models (`%LOCALAPPDATA%\vela\models`).
- Users can check for and install updates from **Settings → Updates → Check for Updates** or `vela update --install` (downloads from GitHub Releases and verifies `SHA256SUMS.txt`). Pushing a `v*` git tag automatically builds and publishes Windows + Linux installers via `.github/workflows/release.yml`.

---

## 4. Model License Notice

- **Vela source code** is licensed under the **MIT License** (see [LICENSE](../LICENSE)).
- **ONNX speech, VAD, TTS, and speaker models** are downloaded separately (or bundled in `--offline-full` / `/DOFFLINE_FULL` builds) and retain their upstream licenses (see [docs/MODELS.md](MODELS.md)):
  - IndicConformer Tamil STT (`stt_ta`): MIT / Apache-2.0
  - Whisper-base.en English STT (`stt_en`): MIT
  - Silero VAD (`vad`): MIT
  - Piper English TTS (`tts_en`): MIT
  - WeSpeaker ResNet34-LM (`speaker`): Apache-2.0
- **Temporary Wake-Word Restriction:** The v1.0 `hey_jarvis` wake-word model from openWakeWord is licensed under **CC BY-NC-SA 4.0 (non-commercial)**. Until v1.1 replaces it with our custom commercially safe `hey_vela` wake-word model, builds that bundle `hey_jarvis` (such as offline-full installers) must not be distributed for commercial use.
