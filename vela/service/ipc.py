"""Local loopback IPC between the background voice service and the Qt app.

Uses 127.0.0.1 + ephemeral port + random per-user auth token written to
`<config_dir>/service.json` (0600 on POSIX). Works identically on Windows and
Linux with zero stale socket files and no admin privileges.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .state import AssistantState, ServiceEvent


def _write_connection_file(path: Path, port: int, token: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"host": "127.0.0.1", "port": port, "token": token})
    if sys.platform != "win32":
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
    else:
        path.write_text(payload, encoding="utf-8")


class IpcServer:
    """Thread-based JSON-line pub/sub + command server for local UI clients."""

    def __init__(
        self,
        connection_file: Path | None = None,
        *,
        on_command: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self._conn_file = connection_file
        self._on_command = on_command
        self._token = secrets.token_hex(24)
        self._sock: socket.socket | None = None
        self._clients: list[socket.socket] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.port: int = 0
        self._current_state = AssistantState.IDLE

    @property
    def token(self) -> str:
        return self._token

    @property
    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)

    def start(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(8)
        sock.settimeout(0.25)
        self._sock = sock
        self.port = int(sock.getsockname()[1])
        if self._conn_file is not None:
            _write_connection_file(self._conn_file, self.port, self._token)
        self._stop.clear()
        self._thread = threading.Thread(target=self._accept_loop, name="vela-ipc", daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        with self._lock:
            for c in self._clients:
                try:
                    c.close()
                except OSError:
                    pass
            self._clients.clear()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        if self._conn_file is not None:
            self._conn_file.unlink(missing_ok=True)

    def broadcast(self, event: ServiceEvent) -> None:
        self._current_state = event.state
        raw = event.to_json_line()
        dead: list[socket.socket] = []
        with self._lock:
            for c in self._clients:
                try:
                    c.sendall(raw)
                except OSError:
                    dead.append(c)
            for c in dead:
                self._clients.remove(c)
                try:
                    c.close()
                except OSError:
                    pass

    def _accept_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._handle_client, args=(conn,), name="vela-ipc-client", daemon=True
            ).start()

    def _handle_client(self, conn: socket.socket) -> None:
        conn.settimeout(2.0)
        try:
            rfile = conn.makefile("rb")
            auth_line = rfile.readline(4096)
            if not auth_line:
                return
            auth = json.loads(auth_line.decode("utf-8"))
            if not secrets.compare_digest(str(auth.get("token", "")), self._token):
                conn.sendall(b'{"type":"error","error":"unauthorized"}\n')
                return

            with self._lock:
                self._clients.append(conn)
            # Send current state immediately on connect.
            conn.sendall(ServiceEvent("state", self._current_state).to_json_line())
            conn.settimeout(0.5)

            while not self._stop.is_set():
                try:
                    line = rfile.readline(65536)
                except TimeoutError:
                    continue
                if not line:
                    break
                msg = json.loads(line.decode("utf-8"))
                if self._on_command is not None:
                    resp = self._on_command(msg)
                else:
                    resp = {"type": "ack", "state": self._current_state.value}
                if (
                    isinstance(resp, dict)
                    and resp.get("type") in ("status", "ack")
                    and msg.get("cmd") == "status"
                    and "clients" not in resp
                ):
                    resp = {**resp, "clients": self.client_count}
                conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        finally:
            with self._lock:
                if conn in self._clients:
                    self._clients.remove(conn)
            try:
                conn.close()
            except OSError:
                pass


class IpcClient:
    """Minimal blocking client used by tests and the Phase 4 Qt UI."""

    def __init__(self, port: int, token: str, *, timeout: float = 2.0) -> None:
        self._sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._rfile = self._sock.makefile("rb")
        self._sock.sendall((json.dumps({"token": token}) + "\n").encode("utf-8"))

    @classmethod
    def from_connection_file(cls, path: Path, *, timeout: float = 2.0) -> IpcClient:
        info = json.loads(path.read_text(encoding="utf-8"))
        return cls(int(info["port"]), str(info["token"]), timeout=timeout)

    def read_message(self) -> dict[str, Any]:
        line = self._rfile.readline(65536)
        if not line:
            raise ConnectionError("IPC connection closed")
        return json.loads(line.decode("utf-8"))

    def send_command(self, cmd: dict[str, Any]) -> None:
        self._sock.sendall((json.dumps(cmd) + "\n").encode("utf-8"))

    def close(self) -> None:
        try:
            self._rfile.close()
        finally:
            self._sock.close()
