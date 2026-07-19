from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class EndpointType(StrEnum):
    URL = "url"
    HOST = "host"


class Status(StrEnum):
    UP = "up"
    DOWN = "down"
    DEGRADED = "degraded"
    UNKNOWN = "unknown"


class StrategyKind(StrEnum):
    HTTP = "http"
    TCP = "tcp"
    ICMP = "icmp"
    DNS = "dns"


@dataclass(slots=True)
class StrategyConfig:
    kind: StrategyKind
    enabled: bool = True
    settings: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "StrategyConfig":
        return cls(
            kind=StrategyKind(value["kind"]),
            enabled=bool(value.get("enabled", True)),
            settings=dict(value.get("settings", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["kind"] = self.kind.value
        return value


@dataclass(slots=True)
class Endpoint:
    name: str
    endpoint_type: EndpointType
    target: str
    strategies: list[StrategyConfig]
    id: str = field(default_factory=lambda: str(uuid4()))
    enabled: bool = True
    interval_seconds: int = 60
    timeout_seconds: float = 8.0
    success_policy: str = "all"
    success_threshold: int = 1
    latency_warning_ms: float | None = 1000.0
    degraded_counts_as_up: bool = True
    notifications_enabled: bool = True
    notify_after_failures: int = 1
    recovery_notifications: bool = True
    email_enabled: bool = False
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    last_checked_at: str | None = None
    next_check_at: str | None = None


@dataclass(slots=True)
class StrategyResult:
    kind: StrategyKind
    success: bool
    response_ms: float
    message: str
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["kind"] = self.kind.value
        return value


@dataclass(slots=True)
class CheckResult:
    endpoint_id: str
    checked_at: str
    status: Status
    response_ms: float
    message: str
    strategies: list[StrategyResult]

    def detail_dict(self) -> dict[str, Any]:
        return {"strategies": [result.to_dict() for result in self.strategies]}


@dataclass(slots=True)
class HistoryRecord:
    id: int
    endpoint_id: str
    checked_at: str
    status: Status
    response_ms: float
    message: str
    detail: dict[str, Any]
