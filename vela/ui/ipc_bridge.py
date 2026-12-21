"""Local IPC client bridge between the background voice service and the Qt UI.

Pure-Python `parse_ipc_message()` and `ServiceConnectionWorker` have zero Qt
dependencies so unit tests run cleanly in CI without PySide6 installed.
When PySide6 is installed, `IpcBridge(QObject)` exposes Qt signals for the orb
overlay and system tray icon.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vela.config import user_config_dir
from vela.service.ipc import IpcClient
from vela.service.state import AssistantState

try:
    from PySide6.QtCore import QObject, Signal

    HAS_PYSIDE6 = True
except ImportError:  # pragma: no cover - exercised when PySide6 is absent in CI
    HAS_PYSIDE6 = False


def _clamp_level(value: Any) -> float:
    try:
        level = float(value)
    except (TypeError, ValueError):
        return 0.0
    if level != level:  # NaN check
        return 0.0
    return max(0.0, min(1.0, level))


def _parse_state(raw_state: Any) -> AssistantState | None:
    if isinstance(raw_state, AssistantState):
        return raw_state
    if not isinstance(raw_state, str):
        return None
    try:
        return AssistantState(raw_state)
    except ValueError:
        return None


@dataclass(frozen=True)
class UiUpdate:
    """Structured UI update decoded from a raw IPC JSON message."""

    kind: str  # "state" | "audio_level" | "transcript" | "reply" | "error" | ...
    state: AssistantState | None = None
    follow_up: bool = False
    audio_level: float = 0.0
    transcript_en: str = ""
    transcript_ta: str = ""
    transcript_empty: bool = False
    reply_text: str = ""
    confirmation_prompt: str = ""
    error_message: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


def parse_ipc_message(msg: dict[str, Any]) -> UiUpdate:
    """Parse a JSON dict received from `IpcServer` into a structured `UiUpdate`."""
    if not isinstance(msg, dict):
        return UiUpdate(kind="unknown")

    msg_type = str(msg.get("type", "")).strip().lower()
    state = _parse_state(msg.get("state"))
    payload = msg.get("payload")
    data: dict[str, Any] = payload if isinstance(payload, dict) else {}

    if msg_type == "state":
        follow_up = bool(data.get("follow_up", False))
        prompt = str(data.get("prompt", "")) if state == AssistantState.CONFIRMING else ""
        return UiUpdate(
            kind="state",
            state=state,
            follow_up=follow_up,
            confirmation_prompt=prompt,
            raw=dict(msg),
        )

    if msg_type == "audio_level":
        raw_level = data.get("level", msg.get("level", 0.0))
        return UiUpdate(
            kind="audio_level",
            state=state,
            audio_level=_clamp_level(raw_level),
            raw=dict(msg),
        )

    if msg_type == "transcript":
        return UiUpdate(
            kind="transcript",
            state=state,
            follow_up=bool(data.get("follow_up", False)),
            transcript_en=str(data.get("en", "")),
            transcript_ta=str(data.get("ta", "")),
            transcript_empty=bool(data.get("empty", False)),
            raw=dict(msg),
        )

    if msg_type == "reply":
        return UiUpdate(
            kind="reply",
            state=state,
            reply_text=str(data.get("text", msg.get("text", ""))),
            raw=dict(msg),
        )

    if msg_type == "error":
        err = data.get("message") or msg.get("error") or msg.get("message") or "Unknown error"
        return UiUpdate(
            kind="error",
            state=state,
            error_message=str(err),
            raw=dict(msg),
        )

    if msg_type == "warning":
        warn = data.get("message") or msg.get("message") or "Warning"
        return UiUpdate(
            kind="warning",
            state=state,
            error_message=str(warn),
            raw=dict(msg),
        )

    if msg_type in ("confirmation", "status", "ack", "route", "ignored"):
        return UiUpdate(kind=msg_type, state=state, raw=dict(msg))

    return UiUpdate(kind="unknown", state=state, raw=dict(msg))


ClientFactory = Callable[[Path, float], IpcClient]


def _default_client_factory(path: Path, timeout: float) -> IpcClient:
    return IpcClient.from_connection_file(path, timeout=timeout)


class ServiceConnectionWorker:
    """Background reconnect loop consuming `IpcServer` broadcasts and sending commands."""

    def __init__(
        self,
        connection_file: Path | None = None,
        *,
        on_update: Callable[[UiUpdate], None] | None = None,
        on_connected: Callable[[bool], None] | None = None,
        reconnect_interval_s: float = 1.5,
        socket_timeout_s: float = 1.0,
        client_factory: ClientFactory | None = None,
    ) -> None:
        self._conn_file = connection_file or (user_config_dir() / "service.json")
        self._on_update = on_update
        self._on_connected = on_connected
        self._reconnect_interval_s = max(0.05, float(reconnect_interval_s))
        self._socket_timeout_s = max(0.05, float(socket_timeout_s))
        self._client_factory = client_factory or _default_client_factory

        self._lock = threading.Lock()
        self._client: IpcClient | None = None
        self._connected = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def connection_file(self) -> Path:
        return self._conn_file

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return self._connected

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="vela-ui-ipc-bridge", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        self._close_client()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def send_command(self, cmd: dict[str, Any]) -> bool:
        """Send a JSON command dict to the connected voice service."""
        with self._lock:
            client = self._client
        if client is None:
            return False
        try:
            client.send_command(cmd)
            return True
        except OSError:
            return False

    def trigger_wake(self) -> bool:
        """Ask the background voice service to wake immediately (push-to-talk)."""
        return self.send_command({"cmd": "trigger_wake"})

    def request_status(self) -> bool:
        """Request the voice service's current state."""
        return self.send_command({"cmd": "status"})

    def _set_connected(self, connected: bool) -> None:
        changed = False
        with self._lock:
            if self._connected != connected:
                self._connected = connected
                changed = True
        if changed and self._on_connected is not None:
            try:
                self._on_connected(connected)
            except Exception:  # noqa: BLE001
                pass

    def _close_client(self) -> None:
        with self._lock:
            client = self._client
            self._client = None
        if client is not None:
            try:
                client.close()
            except OSError:
                pass
        self._set_connected(False)

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            if not self._conn_file.is_file():
                self._set_connected(False)
                self._stop.wait(self._reconnect_interval_s)
                continue

            client: IpcClient | None = None
            try:
                client = self._client_factory(self._conn_file, self._socket_timeout_s)
            except (OSError, ValueError, KeyError):
                self._set_connected(False)
                self._stop.wait(self._reconnect_interval_s)
                continue

            with self._lock:
                self._client = client
            self._set_connected(True)

            try:
                while not self._stop.is_set():
                    try:
                        msg = client.read_message()
                    except TimeoutError:
                        continue
                    except (ConnectionError, OSError, ValueError):
                        break
                    update = parse_ipc_message(msg)
                    if self._on_update is not None:
                        try:
                            self._on_update(update)
                        except Exception:  # noqa: BLE001
                            pass
            finally:
                self._close_client()

            if not self._stop.is_set():
                self._stop.wait(self._reconnect_interval_s)


def ui_signal_actions(update: UiUpdate) -> list[tuple[str, tuple[Any, ...]]]:
    """Map a parsed `UiUpdate` to `(signal_name, args)` pairs for `IpcBridge`.

    When `VoiceService` enters `CONFIRMING`, `_speak(..., set_speaking_state=False)`
    immediately emits a `reply` event with `state="confirming"`. Routing that event
    to `confirmation_requested` (instead of `reply_received`) keeps confirmation
    styling and the owner-voiceprint subtitle intact on `OrbOverlay`.
    """
    actions: list[tuple[str, tuple[Any, ...]]] = []
    if update.kind == "state" and update.state is not None:
        actions.append(("state_changed", (update.state, update.follow_up)))
        if update.state == AssistantState.CONFIRMING and update.confirmation_prompt:
            actions.append(("confirmation_requested", (update.confirmation_prompt,)))
    elif update.kind == "audio_level":
        actions.append(("audio_level_changed", (update.audio_level,)))
    elif update.kind == "transcript":
        if not update.transcript_empty:
            actions.append(("transcript_received", (update.transcript_en, update.transcript_ta)))
    elif update.kind == "reply":
        if update.reply_text:
            if update.state == AssistantState.CONFIRMING:
                actions.append(("confirmation_requested", (update.reply_text,)))
            else:
                actions.append(("reply_received", (update.reply_text,)))
    elif update.kind in ("error", "warning"):
        if update.error_message:
            actions.append(("error_received", (update.error_message,)))
    return actions


if HAS_PYSIDE6:

    class IpcBridge(QObject):
        """Qt signal wrapper over `ServiceConnectionWorker` for the orb and tray."""

        state_changed = Signal(object, bool)
        confirmation_requested = Signal(str)
        audio_level_changed = Signal(float)
        transcript_received = Signal(str, str)
        reply_received = Signal(str)
        error_received = Signal(str)
        connected_changed = Signal(bool)

        def __init__(
            self,
            connection_file: Path | None = None,
            *,
            reconnect_interval_s: float = 1.5,
            parent: QObject | None = None,
        ) -> None:
            super().__init__(parent)
            self._worker = ServiceConnectionWorker(
                connection_file=connection_file,
                on_update=self._handle_update,
                on_connected=self._handle_connected,
                reconnect_interval_s=reconnect_interval_s,
            )

        @property
        def is_connected(self) -> bool:
            return self._worker.is_connected

        def start(self) -> None:
            self._worker.start()

        def stop(self) -> None:
            self._worker.stop()

        def send_command(self, cmd: dict[str, Any]) -> bool:
            return self._worker.send_command(cmd)

        def trigger_wake(self) -> bool:
            return self._worker.trigger_wake()

        def _handle_connected(self, connected: bool) -> None:
            self.connected_changed.emit(connected)

        def _handle_update(self, update: UiUpdate) -> None:
            for signal_name, args in ui_signal_actions(update):
                getattr(self, signal_name).emit(*args)

else:

    class IpcBridge:  # type: ignore[no-redef]
        """Placeholder when PySide6 is not installed."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ARG002
            raise ImportError(
                'PySide6 is required for IpcBridge. Install with: pip install -e ".[ui]"'
            )
