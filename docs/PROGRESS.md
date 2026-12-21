# Progress log

One line per merged PR: `date | machine | PR | what changed`.

- 2026-12-20 | linux | initial | Phase 0 skeleton: platform contract, Linux backend, Windows stubs, config, CI on Windows + Linux.
- 2026-12-20 | linux | #9 | Phase 1 benchmark tooling: ONNX model registry/downloader, 30-sentence corpus, recorder, benchmark runner, and unit tests.
- 2026-12-20 | windows | #1 | Windows Python 3.12 dev setup, `vela doctor` cp1252/CRLF device-name fix + test.
- 2026-12-20 | windows | #2 | `WindowsPlatform` `_run`/`_spawn`/`_which` injection with `CREATE_NO_WINDOW` + `tests/test_windows_platform.py`.
- 2026-12-20 | windows | #3 | Windows `get_volume`, `set_volume`, `set_mute` via pycaw `IAudioEndpointVolume` + unit/live tests.
- 2026-12-20 | windows | #4 | Windows `media_key`, `pause_media_for_listening`, `resume_media` via WinRT GSMTC with `VK_MEDIA_*` fallback + tests.
- 2026-12-20 | windows | #5 | Windows `open_app`, `close_app` (`EnumWindows` + `WM_CLOSE`), `list_installed_apps` (Start Menu `.lnk`, App Paths, `shell:AppsFolder`) + tests.
- 2026-12-20 | windows | #6 | Windows `open_path`, `open_url` (http/https only), `move_to_trash` (`SHFileOperationW` + `FOF_ALLOWUNDO`), `known_folders` (`SHGetKnownFolderPath`) + tests.
- 2026-12-20 | windows | #7 | Windows `power`, `is_screen_locked` (`OpenInputDesktop`), `set_brightness` (WMI `WmiMonitorBrightnessMethods`) + tests.
- 2026-12-20 | windows | #8 | Windows `set_self_priority` (`BELOW_NORMAL`/`ABOVE_NORMAL`) and `notify` (WinRT toast / tray balloon fallback) + tests; all `WindowsPlatform` methods complete.
- 2026-12-20 | linux | #19 | Lock Phase 1 speech stack: English + Tanglish scope (no pure Tamil), Whisper-base.en + IndicConformer, 120 Hz HPF audio preprocessor.
- 2026-12-20 | linux | #20 | Phase 2 voice loop: pure-ONNX wake word & Silero VAD, parallel dual-STT, Piper English TTS, 5-state VoiceService, local IPC, `vela run` & `vela speak`.
- 2026-12-20 | linux | #24 | Fix live mic streaming HPF (VAD silence), non-16 kHz device resampling (`--device 1/2`), and live mic/wake meter in `vela run`.
- 2026-12-20 | linux | Phase 3 | Live voice-loop VAD/playback fixes (0.30 threshold, live listening meter), WeSpeaker ONNX owner voiceprint + `vela enroll`, SafetyGate, English/Tanglish skills + dual-STT command router wired end-to-end into `VoiceService` and `vela run` (`--echo` fallback).
- 2026-12-20 | linux | Phase 3 UX | Continuous follow-up listening window (`[vad] follow_up_s = 6.0`, `--follow-up`, quiet post-reply follow-up in `VoiceService`, post-TTS `mic.drain()`, `[follow-up]` live meter).
- 2026-12-20 | linux | Phase 4 UI | Separate-process PySide6 desktop app (`vela ui [--demo] [--wizard] [--settings]`), auto-reconnecting IPC bridge, monochrome tray icon, Settings dialog + safe TOML config writer, First-Run Setup Wizard, and live `audio_level` + `trigger_wake`/`status` IPC support in `VoiceService`.
- 2026-12-20 | linux | Publishable App | Desktop app startup (`vela start` + `vela autostart`), 10s no-response/follow-up auto-hide back to tray, monochrome swirling orb icon (SVG + PNG), PyInstaller spec (no PyTorch), Linux `.deb`/AppImage & Windows Inno Setup (small + offline-full) packaging, and `docs/PUBLISH.md`.
- 2026-12-20 | windows | #27 | Single-package Windows installer (`build_installer.ps1`, `vela-icon.ico`, in-place upgrade support in `vela.iss`), frozen-EXE launcher/autostart/enroll fixes, GitHub Releases updater (`vela/update.py`, `vela update`, Settings Updates UI, `release.yml`), and Windows verification.
- 2026-12-20 | windows | v0.1.0 | Redesigned aesthetic `README.md`, polished GitHub repo metadata/topics, bumped version to `0.1.0`, and prepared automated `v0.1.0` GitHub Release.
- 2026-12-21 | linux | mint-fix | Pin Linux release builds to `ubuntu-22.04` and strip host glibc-bound system libs in `vela.spec`, add `--tray`/`--hidden` autostart vs visible manual app launch + existing-UI IPC wake, and add muted-mic dead-silence warning + desktop notification.
- 2026-12-21 | linux | v0.1.1 | Bump version to `0.1.1`, drop unnecessary build-time `libxcb-cursor0` apt step on `ubuntu-22.04` in `release.yml`, and publish `v0.1.1` GitHub Release.
