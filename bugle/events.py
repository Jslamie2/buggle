"""Common normalized envelope for SDK hits and Fly log records."""
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class EventEnvelope:
    source: str
    app: str
    timestamp: float
    severity: str
    message: str
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_hit(cls, event):
        timestamp = float(event.get("at", 0) or 0)
        return cls(
            source="sdk_hit",
            app=str(event.get("app", "")),
            timestamp=timestamp,
            severity="error" if int(event.get("status", 0) or 0) >= 500 else "info",
            message=f"{event.get('method', '')} {event.get('path', '')} -> {event.get('status', 0)}",
            attributes={
                "machine": event.get("machine", ""),
                "method": event.get("method", ""),
                "path": event.get("path", ""),
                "endpoint": event.get("endpoint", event.get("path", "")),
                "request_id": event.get("request_id", ""),
                "user_fingerprint": event.get("user_fingerprint"),
                "fingerprint_scope": event.get("fingerprint_scope", "request"),
                "traffic_type": event.get("traffic_type", ""),
                "status": int(event.get("status", 0) or 0),
                "duration_ms": int(event.get("duration_ms", 0) or 0),
            },
        )

    @classmethod
    def from_log(cls, app, timestamp, level, message, instance=None):
        return cls(
            source="fly_log",
            app=str(app),
            timestamp=float(timestamp),
            severity=str(level or "info").lower(),
            message=str(message),
            attributes={"instance": instance},
        )
