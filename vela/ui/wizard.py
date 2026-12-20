"""Dark monochrome First-Run Setup Wizard (Welcome -> Mic -> Models -> Voiceprint -> Done)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from vela.config import load_config, user_config_dir
from vela.speech.models import MODELS, PRESETS, default_models_dir, ensure_model

from .settings import (
    _get_dark_qss,
    get_models_status,
    is_voiceprint_enrolled,
    launch_enroll_process,
    list_input_devices,
    save_user_config_overrides,
)

try:
    from PySide6.QtCore import QThread, QTimer, Signal
    from PySide6.QtWidgets import (
        QComboBox,
        QHBoxLayout,
        QLabel,
        QMessageBox,
        QProgressBar,
        QPushButton,
        QVBoxLayout,
        QWidget,
        QWizard,
        QWizardPage,
    )

    HAS_PYSIDE6 = True
except ImportError:  # pragma: no cover - exercised when PySide6 is absent in CI
    HAS_PYSIDE6 = False


if HAS_PYSIDE6:

    class _ModelDownloadThread(QThread):
        """Background worker downloading ONNX models via `vela.speech.models.ensure_model`."""

        progress_changed = Signal(int, str)  # (percent 0..100, status_text)
        finished_ok = Signal(bool, str)  # (success, summary_message)

        def __init__(
            self,
            model_ids: list[str],
            models_dir: Path,
            parent: QWidget | None = None,
        ) -> None:
            super().__init__(parent)
            self._model_ids = list(model_ids)
            self._models_dir = models_dir

        def run(self) -> None:
            total_models = max(1, len(self._model_ids))
            try:
                for idx, model_id in enumerate(self._model_ids):
                    if self.isInterruptionRequested():
                        self.finished_ok.emit(False, "Download cancelled.")
                        return
                    spec = MODELS[model_id]
                    base_pct = int((idx / total_models) * 100)
                    self.progress_changed.emit(
                        base_pct, f"Downloading {model_id} (~{spec.approx_mb} MB)…"
                    )

                    def _on_progress(
                        filename: str,
                        done: int,
                        total: int,
                        *,
                        _idx: int = idx,
                        _mid: str = model_id,
                    ) -> None:
                        frac = (done / total) if total > 0 else 0.5
                        pct = int(((_idx + min(1.0, frac)) / total_models) * 100)
                        mb_done = done / (1024 * 1024)
                        if total > 0:
                            mb_tot = total / (1024 * 1024)
                            msg = f"Downloading {_mid} ({filename}: {mb_done:.1f}/{mb_tot:.1f} MB)…"
                        else:
                            msg = f"Downloading {_mid} ({filename}: {mb_done:.1f} MB)…"
                        self.progress_changed.emit(max(0, min(99, pct)), msg)

                    ensure_model(model_id, self._models_dir, progress=_on_progress)

                self.progress_changed.emit(100, "All ONNX models downloaded.")
                self.finished_ok.emit(True, "All ONNX models are ready.")
            except Exception as exc:  # noqa: BLE001
                self.finished_ok.emit(False, f"Download failed: {exc}")

    class _WelcomePage(QWizardPage):
        def __init__(self, parent: QWidget | None = None) -> None:
            super().__init__(parent)
            self.setTitle("Welcome to Vela")
            self.setSubTitle("Offline-first Tamil + English desktop voice assistant.")
            layout = QVBoxLayout(self)
            layout.setSpacing(12)

            intro = QLabel(
                "This setup wizard prepares Vela on your computer in three quick steps:\n\n"
                "  1. Choose your input microphone.\n"
                "  2. Download the local ONNX speech models (wake word, VAD, STT, TTS, speaker).\n"
                "  3. Check or enroll your owner voiceprint for risky actions.\n\n"
                "Privacy guarantee: Vela replies in English, runs speech locally through ONNX, "
                "and never saves raw audio or transcripts to disk.",
                self,
            )
            intro.setWordWrap(True)
            layout.addWidget(intro)
            layout.addStretch(1)

    class _MicPickerPage(QWizardPage):
        def __init__(self, initial_device: str, parent: QWidget | None = None) -> None:
            super().__init__(parent)
            self.setTitle("Select Microphone")
            self.setSubTitle("Choose the microphone Vela should listen to.")
            self._stream: Any = None
            self._latest_level = 0.0

            layout = QVBoxLayout(self)
            layout.setSpacing(12)

            self._combo = QComboBox(self)
            found_idx = 0
            for i, (val, label) in enumerate(list_input_devices()):
                self._combo.addItem(label, val)
                if val == initial_device:
                    found_idx = i
            if initial_device and found_idx == 0:
                self._combo.addItem(f"Configured ({initial_device})", initial_device)
                found_idx = self._combo.count() - 1
            self._combo.setCurrentIndex(found_idx)
            layout.addWidget(self._combo)

            test_row = QHBoxLayout()
            self._test_btn = QPushButton("Test Microphone", self)
            self._test_btn.clicked.connect(self._toggle_mic_test)
            self._level_bar = QProgressBar(self)
            self._level_bar.setRange(0, 100)
            self._level_bar.setValue(0)
            self._level_bar.setTextVisible(False)
            test_row.addWidget(self._test_btn)
            test_row.addWidget(self._level_bar, 1)
            layout.addLayout(test_row)

            self._status = QLabel("Speak normally to confirm your microphone picks up sound.", self)
            self._status.setWordWrap(True)
            self._status.setStyleSheet("color: #9a9aa4;")
            layout.addWidget(self._status)
            layout.addStretch(1)

            self._timer = QTimer(self)
            self._timer.setInterval(60)
            self._timer.timeout.connect(self._update_meter)

        def selected_device(self) -> str | int:
            raw = self._combo.currentData()
            if isinstance(raw, str) and raw.isdigit():
                return int(raw)
            return str(raw or "")

        def selected_label(self) -> str:
            return self._combo.currentText()

        def _toggle_mic_test(self) -> None:
            if self._stream is not None:
                self.stop_mic_test()
                return
            try:
                import numpy as np
                import sounddevice as sd

                dev = self.selected_device()
                dev_arg = None if dev == "" else dev

                def _cb(indata: Any, frames: int, time_info: Any, status: Any) -> None:  # noqa: ARG001
                    rms = float(np.sqrt(np.mean(np.square(indata))))
                    self._latest_level = min(1.0, max(0.0, rms * 10.0))

                self._stream = sd.InputStream(
                    device=dev_arg, channels=1, dtype="float32", callback=_cb
                )
                self._stream.start()
                self._timer.start()
                self._test_btn.setText("Stop Test")
                self._status.setText("Listening to microphone…")
            except Exception as exc:  # noqa: BLE001
                self.stop_mic_test()
                self._status.setText(f"Could not open microphone: {exc}")

        def _update_meter(self) -> None:
            self._level_bar.setValue(int(round(self._latest_level * 100)))

        def stop_mic_test(self) -> None:
            self._timer.stop()
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:  # noqa: BLE001
                    pass
                self._stream = None
            self._latest_level = 0.0
            self._level_bar.setValue(0)
            self._test_btn.setText("Test Microphone")

        def cleanupPage(self) -> None:
            self.stop_mic_test()

        def validatePage(self) -> bool:
            self.stop_mic_test()
            return True

    class _ModelDownloadPage(QWizardPage):
        def __init__(self, models_dir: Path, parent: QWidget | None = None) -> None:
            super().__init__(parent)
            self._models_dir = models_dir
            self._thread: _ModelDownloadThread | None = None

            self.setTitle("Download ONNX Models")
            self.setSubTitle(f"Models directory: {models_dir}")

            layout = QVBoxLayout(self)
            layout.setSpacing(10)

            self._list_label = QLabel(self)
            self._list_label.setWordWrap(True)
            layout.addWidget(self._list_label)

            self._progress = QProgressBar(self)
            self._progress.setRange(0, 100)
            self._progress.setValue(0)
            layout.addWidget(self._progress)

            self._status = QLabel(self)
            self._status.setWordWrap(True)
            self._status.setStyleSheet("color: #a8a8b2;")
            layout.addWidget(self._status)

            btn_row = QHBoxLayout()
            self._download_btn = QPushButton("Download Missing Models", self)
            self._download_btn.clicked.connect(self._start_download)
            btn_row.addWidget(self._download_btn)
            btn_row.addStretch(1)
            layout.addLayout(btn_row)
            layout.addStretch(1)

            self._refresh_status()

        def _refresh_status(self) -> None:
            rows = get_models_status(self._models_dir)
            lines: list[str] = []
            missing_mb = 0
            missing_count = 0
            for r in rows:
                mark = "✓" if r["installed"] else "•"
                state_txt = "Installed" if r["installed"] else f"Missing (~{r['approx_mb']} MB)"
                lines.append(f"  {mark}  {r['id']} — {state_txt}")
                if not r["installed"]:
                    missing_mb += int(r["approx_mb"])
                    missing_count += 1
            self._list_label.setText("\n".join(lines))
            if missing_count == 0:
                self._progress.setValue(100)
                self._download_btn.setEnabled(False)
                self._status.setText("All ONNX models are already installed.")
            else:
                self._download_btn.setEnabled(True)
                self._status.setText(
                    f"{missing_count} model(s) missing (~{missing_mb} MB total). "
                    "You can download now or continue and download later."
                )

        def _start_download(self) -> None:
            if self._thread is not None and self._thread.isRunning():
                return
            missing = [
                mid
                for mid in PRESETS["all"]
                if not next(
                    (r["installed"] for r in get_models_status(self._models_dir) if r["id"] == mid),
                    False,
                )
            ]
            if not missing:
                self._refresh_status()
                return

            self._download_btn.setEnabled(False)
            self._progress.setValue(0)
            self._thread = _ModelDownloadThread(missing, self._models_dir, self)
            self._thread.progress_changed.connect(self._on_progress)
            self._thread.finished_ok.connect(self._on_finished)
            self._thread.start()

        def _on_progress(self, percent: int, message: str) -> None:
            self._progress.setValue(percent)
            self._status.setText(message)

        def _on_finished(self, ok: bool, message: str) -> None:
            self._refresh_status()
            self._status.setText(message)
            if ok:
                self._progress.setValue(100)

        def stop_download(self) -> None:
            if self._thread is not None and self._thread.isRunning():
                self._thread.requestInterruption()
                self._thread.wait(1500)

    class _VoiceprintPage(QWizardPage):
        def __init__(self, voiceprint_path: Path | None, parent: QWidget | None = None) -> None:
            super().__init__(parent)
            self._vp_path = voiceprint_path
            self.setTitle("Owner Voiceprint")
            self.setSubTitle("Protect risky actions (delete, shutdown, restart) with your voice.")

            layout = QVBoxLayout(self)
            layout.setSpacing(12)

            desc = QLabel(
                "Risky commands require a spoken 'yes' that matches your enrolled owner "
                "voiceprint. Only a compact embedding vector is saved — raw audio is never "
                "written to disk.",
                self,
            )
            desc.setWordWrap(True)
            layout.addWidget(desc)

            self._status = QLabel(self)
            self._status.setWordWrap(True)
            layout.addWidget(self._status)

            btn_row = QHBoxLayout()
            self._enroll_btn = QPushButton("Enroll Owner Voice…", self)
            self._enroll_btn.clicked.connect(self._on_enroll)
            self._refresh_btn = QPushButton("Refresh Status", self)
            self._refresh_btn.clicked.connect(self.refresh_status)
            btn_row.addWidget(self._enroll_btn)
            btn_row.addWidget(self._refresh_btn)
            btn_row.addStretch(1)
            layout.addLayout(btn_row)
            layout.addStretch(1)

            self.refresh_status()

        def refresh_status(self) -> None:
            if is_voiceprint_enrolled(self._vp_path):
                self._status.setText("Status: Owner voiceprint is enrolled.")
                self._status.setStyleSheet("color: #f0f0f4; font-weight: 600;")
            else:
                self._status.setText(
                    "Status: Not enrolled yet (enroll now or later via `python -m vela enroll`)."
                )
                self._status.setStyleSheet("color: #a0a0aa;")

        def _on_enroll(self) -> None:
            ok, msg = launch_enroll_process()
            if not ok:
                QMessageBox.information(self, "Enroll Owner Voice", msg)

    class _DonePage(QWizardPage):
        def __init__(
            self,
            mic_page: _MicPickerPage,
            models_dir: Path,
            voiceprint_path: Path | None,
            parent: QWidget | None = None,
        ) -> None:
            super().__init__(parent)
            self._mic_page = mic_page
            self._models_dir = models_dir
            self._vp_path = voiceprint_path

            self.setTitle("Setup Complete")
            self.setSubTitle("Vela is ready to use.")
            layout = QVBoxLayout(self)
            self._summary = QLabel(self)
            self._summary.setWordWrap(True)
            layout.addWidget(self._summary)
            layout.addStretch(1)

        def initializePage(self) -> None:
            rows = get_models_status(self._models_dir)
            installed = sum(1 for r in rows if r["installed"])
            vp = "Enrolled" if is_voiceprint_enrolled(self._vp_path) else "Not enrolled"
            self._summary.setText(
                f"Microphone: {self._mic_page.selected_label()}\n"
                f"ONNX Models: {installed}/{len(rows)} installed\n"
                f"Owner Voiceprint: {vp}\n\n"
                "Start the background voice service with:\n"
                "  python -m vela run\n\n"
                "Then say 'Hey Jarvis' or click Wake / Push-to-Talk from the tray menu."
            )

    class FirstRunWizard(QWizard):
        """Dark monochrome 5-step First-Run Setup Wizard."""

        wizard_completed = Signal(dict)

        def __init__(
            self,
            *,
            config_path: Path | None = None,
            models_dir: Path | None = None,
            voiceprint_path: Path | None = None,
            parent: QWidget | None = None,
        ) -> None:
            super().__init__(parent)
            self._config_path = config_path or (user_config_dir() / "config.toml")
            self._models_dir = models_dir or default_models_dir()
            self._voiceprint_path = voiceprint_path

            self.setWindowTitle("Vela First-Run Setup")
            self.setWizardStyle(QWizard.WizardStyle.ModernStyle)
            self.setMinimumSize(540, 420)
            self.setStyleSheet(_get_dark_qss())

            cfg = load_config(self._config_path)
            initial_dev = str(cfg.get("audio", {}).get("input_device", ""))

            self._welcome_page = _WelcomePage(self)
            self._mic_page = _MicPickerPage(initial_dev, self)
            self._models_page = _ModelDownloadPage(self._models_dir, self)
            self._vp_page = _VoiceprintPage(self._voiceprint_path, self)
            self._done_page = _DonePage(
                self._mic_page, self._models_dir, self._voiceprint_path, self
            )

            self.addPage(self._welcome_page)
            self.addPage(self._mic_page)
            self.addPage(self._models_page)
            self.addPage(self._vp_page)
            self.addPage(self._done_page)

        def accept(self) -> None:
            self._mic_page.stop_mic_test()
            self._models_page.stop_download()
            overrides = {"audio": {"input_device": self._mic_page.selected_device()}}
            save_user_config_overrides(self._config_path, overrides)
            self.wizard_completed.emit(overrides)
            super().accept()

        def reject(self) -> None:
            self._mic_page.stop_mic_test()
            self._models_page.stop_download()
            super().reject()

else:

    class FirstRunWizard:  # type: ignore[no-redef]
        """Placeholder when PySide6 is not installed."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ARG002
            raise ImportError(
                'PySide6 is required for FirstRunWizard. Install with: pip install -e ".[ui]"'
            )
