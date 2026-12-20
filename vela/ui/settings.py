"""Dark monochrome Settings dialog and pure-Python TOML config writer.

Pure-Python helpers (`save_user_config_overrides`, `is_forbidden_config_key`,
`list_input_devices`, `get_models_status`, `is_voiceprint_enrolled`) have zero
Qt dependencies so CI tests pass without PySide6.

Hard Rule #6: API keys NEVER go into `config.toml`; they live only in the OS
keyring. `save_user_config_overrides` strips (or rejects when `strict=True`)
any secret / API-key fields before writing.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from vela import __version__
from vela.config import load_config, user_config_dir
from vela.service.autostart import (
    AutostartStatus,
    autostart_status,
    disable_autostart,
    enable_autostart,
)
from vela.speech.models import MODELS, default_models_dir, is_model_installed
from vela.speech.speaker import default_voiceprint_path, load_voiceprint
from vela.update import (
    UpdateInfo,
    check_for_update,
    download_and_verify_update,
    launch_update_installer,
)

try:
    from PySide6.QtCore import Qt, Signal
    from PySide6.QtWidgets import (
        QCheckBox,
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QDoubleSpinBox,
        QFormLayout,
        QGroupBox,
        QHBoxLayout,
        QLabel,
        QMessageBox,
        QPushButton,
        QSlider,
        QVBoxLayout,
        QWidget,
    )

    HAS_PYSIDE6 = True
except ImportError:  # pragma: no cover - exercised when PySide6 is absent in CI
    HAS_PYSIDE6 = False


_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_FORBIDDEN_EXACT = frozenset(
    {
        "api_key",
        "apikey",
        "secret",
        "token",
        "password",
        "passwd",
        "credential",
        "credentials",
        "private_key",
        "access_key",
        "client_secret",
        "bearer",
    }
)
_FORBIDDEN_SUBSTRINGS = (
    "api_key",
    "apikey",
    "secret",
    "password",
    "passwd",
    "private_key",
    "access_key",
    "auth_token",
    "access_token",
    "refresh_token",
    "bearer_token",
    "api_token",
)

_FALLBACK_DARK_QSS = """
QDialog, QWidget {
    background-color: #08080a;
    color: #f0f0f2;
    font-family: "Inter", "Segoe UI", sans-serif;
    font-size: 13px;
}
QGroupBox {
    border: 1px solid #26262c;
    border-radius: 8px;
    margin-top: 12px;
    padding: 12px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 6px;
    color: #c8c8d0;
}
QPushButton {
    background-color: #16161a;
    color: #f4f4f6;
    border: 1px solid #303038;
    border-radius: 6px;
    padding: 6px 14px;
}
QPushButton:hover {
    background-color: #222228;
    border-color: #606070;
}
QComboBox, QDoubleSpinBox {
    background-color: #121216;
    color: #f0f0f2;
    border: 1px solid #2c2c34;
    border-radius: 6px;
    padding: 4px 8px;
}
"""


def _get_dark_qss() -> str:
    try:
        from .theme import VELA_DARK_QSS

        return str(VELA_DARK_QSS)
    except Exception:  # noqa: BLE001
        return _FALLBACK_DARK_QSS


def is_forbidden_config_key(key: str) -> bool:
    """Return True if a config key looks like an API key, token, secret, or password."""
    norm = str(key).strip().casefold().replace("-", "_")
    if norm in _FORBIDDEN_EXACT:
        return True
    if norm.endswith("_token") or norm.startswith("token_"):
        return True
    return any(sub in norm for sub in _FORBIDDEN_SUBSTRINGS)


def _sanitize_mapping(
    data: dict[str, Any],
    *,
    strict: bool = False,
    prefix: str = "",
) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for raw_key, value in data.items():
        key = str(raw_key)
        dotted = f"{prefix}.{key}" if prefix else key
        if is_forbidden_config_key(key):
            if strict:
                raise ValueError(
                    f"Refusing to write secret/API key field '{dotted}' to config.toml "
                    "(store API keys in the OS keyring only)."
                )
            continue
        if isinstance(value, dict):
            nested = _sanitize_mapping(value, strict=strict, prefix=dotted)
            if nested:
                cleaned[key] = nested
        elif value is not None:
            cleaned[key] = value
    return cleaned


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _format_toml_key(key: str) -> str:
    if _BARE_KEY_RE.match(key):
        return key
    return json.dumps(key, ensure_ascii=False)


def _format_toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float cannot be serialized to TOML: {value}")
        return repr(round(value, 6))
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_format_toml_value(item) for item in value) + "]"
    raise TypeError(f"Unsupported TOML value type: {type(value).__name__}")


def _serialize_toml(data: dict[str, Any]) -> str:
    lines: list[str] = [
        "# Vela user configuration overrides.",
        "# API keys NEVER go here; they live only in the OS keyring.",
        "",
    ]

    def _emit_table(mapping: dict[str, Any], path: tuple[str, ...]) -> None:
        scalars: list[tuple[str, Any]] = []
        subtables: list[tuple[str, dict[str, Any]]] = []
        for k, v in mapping.items():
            if isinstance(v, dict):
                subtables.append((k, v))
            else:
                scalars.append((k, v))

        if path and scalars:
            header = ".".join(_format_toml_key(p) for p in path)
            lines.append(f"[{header}]")
        for k, v in scalars:
            lines.append(f"{_format_toml_key(k)} = {_format_toml_value(v)}")
        if scalars:
            lines.append("")

        for k, sub in subtables:
            _emit_table(sub, (*path, k))

    _emit_table(data, ())
    return "\n".join(lines).rstrip() + "\n"


def save_user_config_overrides(
    path: Path | None,
    overrides: dict[str, Any],
    *,
    strict: bool = False,
) -> Path:
    """Merge `overrides` into user `config.toml` and write atomically.

    Any API key / secret / token / password keys are stripped (or raise
    `ValueError` when `strict=True`) to enforce AGENTS.md Hard Rule #6.
    """
    target = Path(path) if path is not None else (user_config_dir() / "config.toml")
    existing: dict[str, Any] = {}
    if target.is_file():
        with open(target, "rb") as f:
            existing = tomllib.load(f)

    clean_existing = _sanitize_mapping(existing, strict=False)
    clean_overrides = _sanitize_mapping(overrides, strict=strict)
    merged = _deep_merge(clean_existing, clean_overrides)

    toml_text = _serialize_toml(merged)
    # Guarantee valid TOML before touching the target file.
    tomllib.loads(toml_text)

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=str(target.parent),
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(toml_text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return target


def list_input_devices() -> list[tuple[str, str]]:
    """Return `[(config_value, display_label), ...]` of available microphone inputs."""
    devices: list[tuple[str, str]] = [("", "System Default")]
    try:
        import sounddevice as sd

        for idx, dev in enumerate(sd.query_devices()):
            if int(dev.get("max_input_channels", 0)) > 0:
                raw_name = " ".join(str(dev.get("name", f"Device {idx}")).splitlines()).strip()
                sr = int(dev.get("default_samplerate", 16000))
                devices.append((str(idx), f"[{idx}] {raw_name} ({sr} Hz)"))
    except Exception:  # noqa: BLE001
        pass
    return devices


def get_models_status(models_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return installation status dicts for every model in `vela.speech.models.MODELS`."""
    m_dir = models_dir or default_models_dir()
    rows: list[dict[str, Any]] = []
    for model_id, spec in MODELS.items():
        rows.append(
            {
                "id": model_id,
                "group": spec.group,
                "description": spec.description,
                "approx_mb": spec.approx_mb,
                "installed": is_model_installed(spec, m_dir),
            }
        )
    return rows


def is_voiceprint_enrolled(path: Path | None = None) -> bool:
    """Return True if a valid owner voiceprint vector is persisted on disk."""
    return load_voiceprint(path or default_voiceprint_path()) is not None


def apply_autostart_toggle(
    initial_enabled: bool,
    desired_enabled: bool,
    *,
    enable_fn: Callable[[], AutostartStatus] = enable_autostart,
    disable_fn: Callable[[], AutostartStatus] = disable_autostart,
) -> AutostartStatus | None:
    """Apply `enable_autostart` or `disable_autostart` only when the toggle changed."""
    if bool(desired_enabled) == bool(initial_enabled):
        return None
    if desired_enabled:
        return enable_fn()
    return disable_fn()


def launch_enroll_process() -> tuple[bool, str]:
    """Open an interactive terminal running `vela enroll` without blocking Qt."""
    exe = Path(sys.executable)
    is_frozen = bool(getattr(sys, "frozen", False)) or exe.name.lower() in ("vela.exe", "vela")
    if is_frozen:
        svc_name = "vela-service.exe" if sys.platform == "win32" else "vela-service"
        sibling = exe.with_name(svc_name)
        target_exe = sibling if sibling.is_file() else exe
        cmd = [str(target_exe), "enroll"]
        shell_display = f'"{target_exe}" enroll'
    else:
        cmd = [sys.executable, "-m", "vela", "enroll"]
        shell_display = f"{shutil.which(sys.executable) or sys.executable} -m vela enroll"

    try:
        if sys.platform == "win32":
            flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
            subprocess.Popen(cmd, creationflags=flags)  # noqa: S603
            return True, "Launched owner voiceprint enrollment in a new console window."

        shell_cmd = f'{shell_display}; echo ""; read -p "Press Enter to close..." _'
        terminals: list[list[str]] = [
            ["x-terminal-emulator", "-e", "bash", "-lc", shell_cmd],
            ["gnome-terminal", "--", "bash", "-lc", shell_cmd],
            ["xfce4-terminal", "-e", f"bash -lc '{shell_cmd}'"],
            ["konsole", "-e", "bash", "-lc", shell_cmd],
            ["xterm", "-e", "bash", "-lc", shell_cmd],
        ]
        for argv in terminals:
            if shutil.which(argv[0]):
                subprocess.Popen(argv)  # noqa: S603
                return True, f"Launched enrollment in {argv[0]}."
        return (
            False,
            f"No terminal emulator found. Run this command in a terminal:\n  {shell_display}",
        )
    except OSError as exc:
        return False, f"Could not launch enrollment: {exc}"


if HAS_PYSIDE6:

    class SettingsDialog(QDialog):
        """Dark monochrome settings dialog writing clean overrides to `config.toml`."""

        settings_saved = Signal(dict)
        _update_checked = Signal(object)
        _update_installed = Signal(bool, str)

        def __init__(
            self,
            *,
            config_path: Path | None = None,
            models_dir: Path | None = None,
            voiceprint_path: Path | None = None,
            autostart_status_fn: Callable[[], AutostartStatus] | None = None,
            enable_autostart_fn: Callable[[], AutostartStatus] | None = None,
            disable_autostart_fn: Callable[[], AutostartStatus] | None = None,
            check_update_fn: Callable[[], UpdateInfo] | None = None,
            parent: QWidget | None = None,
        ) -> None:
            super().__init__(parent)
            self._config_path = config_path or (user_config_dir() / "config.toml")
            self._models_dir = models_dir or default_models_dir()
            self._voiceprint_path = voiceprint_path or default_voiceprint_path()
            self._autostart_status_fn = autostart_status_fn or autostart_status
            self._enable_autostart_fn = enable_autostart_fn or enable_autostart
            self._disable_autostart_fn = disable_autostart_fn or disable_autostart
            self._check_update_fn = check_update_fn or check_for_update
            self._initial_autostart = False
            self._latest_update: UpdateInfo | None = None
            self._update_checked.connect(self._on_update_checked)
            self._update_installed.connect(self._on_update_installed)

            self.setWindowTitle("Vela Settings")
            self.setMinimumWidth(480)
            self.setStyleSheet(_get_dark_qss())

            cfg = load_config(self._config_path)
            self._build_ui(cfg)

        def _build_ui(self, cfg: dict[str, Any]) -> None:
            root = QVBoxLayout(self)
            root.setSpacing(12)
            root.setContentsMargins(16, 16, 16, 16)

            # --- Audio ---
            audio_box = QGroupBox("Audio", self)
            audio_form = QFormLayout(audio_box)
            self._mic_combo = QComboBox(audio_box)
            current_dev = str(cfg.get("audio", {}).get("input_device", ""))
            found_idx = 0
            for i, (val, label) in enumerate(list_input_devices()):
                self._mic_combo.addItem(label, val)
                if val == current_dev:
                    found_idx = i
            if current_dev and found_idx == 0:
                self._mic_combo.addItem(f"Configured ({current_dev})", current_dev)
                found_idx = self._mic_combo.count() - 1
            self._mic_combo.setCurrentIndex(found_idx)
            audio_form.addRow("Input Microphone:", self._mic_combo)

            self._pause_media_check = QCheckBox("Pause media while listening", audio_box)
            self._pause_media_check.setChecked(
                bool(cfg.get("audio", {}).get("pause_media_while_listening", True))
            )
            audio_form.addRow("", self._pause_media_check)
            root.addWidget(audio_box)

            # --- Wake & VAD ---
            detect_box = QGroupBox("Wake & Voice Detection", self)
            detect_form = QFormLayout(detect_box)

            wake_thr = float(cfg.get("wake", {}).get("threshold", 0.35))
            self._wake_slider = QSlider(Qt.Orientation.Horizontal, detect_box)
            self._wake_slider.setRange(10, 90)
            self._wake_slider.setValue(max(10, min(90, int(round(wake_thr * 100)))))
            self._wake_value_label = QLabel(f"{self._wake_slider.value() / 100.0:.2f}", detect_box)
            self._wake_slider.valueChanged.connect(
                lambda v: self._wake_value_label.setText(f"{v / 100.0:.2f}")
            )
            wake_row = QHBoxLayout()
            wake_row.addWidget(self._wake_slider, 1)
            wake_row.addWidget(self._wake_value_label)
            detect_form.addRow("Wake Threshold:", wake_row)

            vad_thr = float(cfg.get("vad", {}).get("speech_threshold", 0.30))
            self._vad_slider = QSlider(Qt.Orientation.Horizontal, detect_box)
            self._vad_slider.setRange(5, 85)
            self._vad_slider.setValue(max(5, min(85, int(round(vad_thr * 100)))))
            self._vad_value_label = QLabel(f"{self._vad_slider.value() / 100.0:.2f}", detect_box)
            self._vad_slider.valueChanged.connect(
                lambda v: self._vad_value_label.setText(f"{v / 100.0:.2f}")
            )
            vad_row = QHBoxLayout()
            vad_row.addWidget(self._vad_slider, 1)
            vad_row.addWidget(self._vad_value_label)
            detect_form.addRow("VAD Threshold:", vad_row)

            self._follow_up_spin = QDoubleSpinBox(detect_box)
            self._follow_up_spin.setRange(0.0, 30.0)
            self._follow_up_spin.setSingleStep(0.5)
            self._follow_up_spin.setDecimals(1)
            self._follow_up_spin.setSuffix(" s")
            self._follow_up_spin.setSpecialValueText("Off")
            self._follow_up_spin.setValue(float(cfg.get("vad", {}).get("follow_up_s", 6.0)))
            detect_form.addRow("Follow-Up Window:", self._follow_up_spin)
            root.addWidget(detect_box)

            # --- Owner Voiceprint ---
            owner_box = QGroupBox("Owner Voiceprint", self)
            owner_layout = QHBoxLayout(owner_box)
            self._vp_status_label = QLabel(owner_box)
            self._enroll_btn = QPushButton("Enroll Owner Voice…", owner_box)
            self._enroll_btn.clicked.connect(self._on_enroll_clicked)
            self._refresh_vp_btn = QPushButton("Refresh", owner_box)
            self._refresh_vp_btn.clicked.connect(self._refresh_voiceprint_status)
            owner_layout.addWidget(self._vp_status_label, 1)
            owner_layout.addWidget(self._enroll_btn)
            owner_layout.addWidget(self._refresh_vp_btn)
            self._refresh_voiceprint_status()
            root.addWidget(owner_box)

            # --- Models Status ---
            models_box = QGroupBox("ONNX Models", self)
            models_form = QFormLayout(models_box)
            for row in get_models_status(self._models_dir):
                badge = "Installed" if row["installed"] else "Missing"
                color = "#d8d8e0" if row["installed"] else "#8a8a94"
                status_lbl = QLabel(f"{badge} (~{row['approx_mb']} MB)", models_box)
                status_lbl.setStyleSheet(f"color: {color};")
                models_form.addRow(f"{row['id']}:", status_lbl)
            root.addWidget(models_box)

            # --- Startup ---
            startup_box = QGroupBox("Startup", self)
            startup_layout = QVBoxLayout(startup_box)
            try:
                self._initial_autostart = bool(self._autostart_status_fn().enabled)
            except Exception:  # noqa: BLE001
                self._initial_autostart = False
            self._autostart_check = QCheckBox("Start Vela automatically at login", startup_box)
            self._autostart_check.setChecked(self._initial_autostart)
            startup_layout.addWidget(self._autostart_check)
            root.addWidget(startup_box)

            # --- Updates ---
            updates_box = QGroupBox("Updates", self)
            updates_layout = QHBoxLayout(updates_box)
            self._update_label = QLabel(f"Vela v{__version__}", updates_box)
            self._update_label.setStyleSheet("color: #d8d8e0;")
            self._check_update_btn = QPushButton("Check for Updates", updates_box)
            self._check_update_btn.clicked.connect(self._on_check_updates_clicked)
            self._install_update_btn = QPushButton("Download && Install", updates_box)
            self._install_update_btn.setVisible(False)
            self._install_update_btn.clicked.connect(self._on_install_update_clicked)
            updates_layout.addWidget(self._update_label, 1)
            updates_layout.addWidget(self._check_update_btn)
            updates_layout.addWidget(self._install_update_btn)
            root.addWidget(updates_box)

            # --- Note + Buttons ---
            note = QLabel(
                "Changes are saved to config.toml. API keys are never stored in config files.",
                self,
            )
            note.setWordWrap(True)
            note.setStyleSheet("color: #888892; font-size: 11px;")
            root.addWidget(note)

            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
                self,
            )
            buttons.accepted.connect(self._on_save)
            buttons.rejected.connect(self.reject)
            root.addWidget(buttons)

        def _refresh_voiceprint_status(self) -> None:
            if is_voiceprint_enrolled(self._voiceprint_path):
                self._vp_status_label.setText("Enrolled — risky actions protected")
                self._vp_status_label.setStyleSheet("color: #f0f0f4;")
            else:
                self._vp_status_label.setText("Not enrolled — risky actions disabled")
                self._vp_status_label.setStyleSheet("color: #9a9aa4;")

        def _on_enroll_clicked(self) -> None:
            ok, msg = launch_enroll_process()
            if not ok:
                QMessageBox.information(self, "Enroll Owner Voice", msg)

        def _on_check_updates_clicked(self) -> None:
            self._check_update_btn.setEnabled(False)
            self._install_update_btn.setVisible(False)
            self._update_label.setText(f"Vela v{__version__} — checking...")

            def _worker() -> None:
                info = self._check_update_fn()
                self._update_checked.emit(info)

            threading.Thread(target=_worker, name="vela-update-check", daemon=True).start()

        def _on_update_checked(self, info: UpdateInfo) -> None:
            self._check_update_btn.setEnabled(True)
            self._latest_update = info
            if info.error:
                self._update_label.setText(f"Vela v{info.current_version} — {info.error}")
            elif info.update_available:
                self._update_label.setText(
                    f"Update available: v{info.current_version} → v{info.latest_version}"
                )
                self._install_update_btn.setVisible(bool(info.download_url))
            else:
                self._update_label.setText(f"Vela v{info.current_version} — up to date")

        def _on_install_update_clicked(self) -> None:
            info = self._latest_update
            if info is None or not info.download_url:
                return
            self._install_update_btn.setEnabled(False)
            self._update_label.setText(f"Downloading {info.asset_name}...")

            def _worker() -> None:
                try:
                    installer = download_and_verify_update(info)
                    ok, msg = launch_update_installer(installer)
                except (OSError, ValueError) as exc:
                    ok, msg = False, str(exc)
                self._update_installed.emit(ok, msg)

            threading.Thread(target=_worker, name="vela-update-download", daemon=True).start()

        def _on_update_installed(self, ok: bool, msg: str) -> None:
            self._install_update_btn.setEnabled(True)
            self._update_label.setText(msg)
            if not ok:
                QMessageBox.warning(self, "Vela Update", msg)

        def collect_overrides(self) -> dict[str, Any]:
            raw_dev = self._mic_combo.currentData()
            dev_val: str | int = ""
            if isinstance(raw_dev, str) and raw_dev.isdigit():
                dev_val = int(raw_dev)
            elif raw_dev:
                dev_val = str(raw_dev)
            return {
                "audio": {
                    "input_device": dev_val,
                    "pause_media_while_listening": self._pause_media_check.isChecked(),
                },
                "wake": {
                    "threshold": round(self._wake_slider.value() / 100.0, 2),
                },
                "vad": {
                    "speech_threshold": round(self._vad_slider.value() / 100.0, 2),
                    "follow_up_s": round(float(self._follow_up_spin.value()), 1),
                },
            }

        def _on_save(self) -> None:
            overrides = self.collect_overrides()
            save_user_config_overrides(self._config_path, overrides)
            desired_autostart = self._autostart_check.isChecked()
            try:
                apply_autostart_toggle(
                    self._initial_autostart,
                    desired_autostart,
                    enable_fn=self._enable_autostart_fn,
                    disable_fn=self._disable_autostart_fn,
                )
                self._initial_autostart = desired_autostart
            except OSError as exc:
                QMessageBox.warning(self, "Startup Settings", f"Could not update autostart: {exc}")
            self.settings_saved.emit(overrides)
            self.accept()

else:

    class SettingsDialog:  # type: ignore[no-redef]
        """Placeholder when PySide6 is not installed."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ARG002
            raise ImportError(
                'PySide6 is required for SettingsDialog. Install with: pip install -e ".[ui]"'
            )
