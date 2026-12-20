"""Five-state assistant lifecycle and IPC event schema."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class AssistantState(StrEnum):
    """The five states shown by the tray icon and Qt overlay."""

    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    CONFIRMING = "confirming"
    SPEAKING = "speaking"


@dataclass(frozen=True)
class ServiceEvent:
    """JSON-serializable event broadcast over local IPC to UI clients."""

    type: str  # "state" | "transcript" | "reply" | "error"
    state: AssistantState
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_json_line(self) -> bytes:
        data = {
            "type": self.type,
            "state": self.state.value,
            "payload": self.payload,
            "timestamp": self.timestamp,
        }
        return (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")

    @classmethod
    def from_json_line(cls, raw: bytes | str) -> ServiceEvent:
        obj = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        return cls(
            type=str(obj["type"]),
            state=AssistantState(obj["state"]),
            payload=dict(obj.get("payload", {})),
            timestamp=float(obj.get("timestamp", 0.0)),
        )
