from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .models import (
    CheckResult,
    Endpoint,
    EndpointType,
    HistoryRecord,
    Status,
    StrategyConfig,
    utc_now,
)


SCHEMA = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS endpoints (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    endpoint_type TEXT NOT NULL,
    target TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    interval_seconds INTEGER NOT NULL,
    timeout_seconds REAL NOT NULL,
    strategies_json TEXT NOT NULL,
    success_policy TEXT NOT NULL,
    success_threshold INTEGER NOT NULL,
    latency_warning_ms REAL,
    degraded_counts_as_up INTEGER NOT NULL DEFAULT 1,
    notifications_enabled INTEGER NOT NULL DEFAULT 1,
    notify_after_failures INTEGER NOT NULL DEFAULT 1,
    recovery_notifications INTEGER NOT NULL DEFAULT 1,
    email_enabled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_checked_at TEXT,
    next_check_at TEXT
);

CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint_id TEXT NOT NULL REFERENCES endpoints(id) ON DELETE CASCADE,
    checked_at TEXT NOT NULL,
    status TEXT NOT NULL,
    response_ms REAL NOT NULL,
    message TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_history_endpoint_checked
ON history(endpoint_id, checked_at DESC);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_state (
    endpoint_id TEXT PRIMARY KEY REFERENCES endpoints(id) ON DELETE CASCADE,
    failure_count INTEGER NOT NULL DEFAULT 0,
    last_notified_status TEXT,
    last_notified_at TEXT
);
"""


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(SCHEMA)

    def save_endpoint(self, endpoint: Endpoint) -> None:
        endpoint.updated_at = utc_now()
        values = self._endpoint_values(endpoint)
        columns = list(values)
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{column}=excluded.{column}" for column in columns if column != "id")
        with self.connect() as connection:
            connection.execute(
                f"INSERT INTO endpoints ({', '.join(columns)}) VALUES ({placeholders}) "
                f"ON CONFLICT(id) DO UPDATE SET {updates}",
                tuple(values.values()),
            )
            connection.execute(
                "INSERT INTO alert_state(endpoint_id) VALUES (?) ON CONFLICT DO NOTHING",
                (endpoint.id,),
            )

    def list_endpoints(self, *, enabled_only: bool = False) -> list[Endpoint]:
        where = " WHERE enabled = 1" if enabled_only else ""
        with self.connect() as connection:
            rows = connection.execute(f"SELECT * FROM endpoints{where} ORDER BY name COLLATE NOCASE").fetchall()
        return [self._endpoint_from_row(row) for row in rows]

    def get_endpoint(self, endpoint_id: str) -> Endpoint | None:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM endpoints WHERE id = ?", (endpoint_id,)).fetchone()
        return self._endpoint_from_row(row) if row else None

    def delete_endpoint(self, endpoint_id: str) -> None:
        with self.connect() as connection:
            connection.execute("DELETE FROM endpoints WHERE id = ?", (endpoint_id,))

    def add_result(self, result: CheckResult, next_check_at: str) -> int:
        with self.connect() as connection:
            cursor = connection.execute(
                """INSERT INTO history
                   (endpoint_id, checked_at, status, response_ms, message, detail_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    result.endpoint_id,
                    result.checked_at,
                    result.status.value,
                    result.response_ms,
                    result.message,
                    json.dumps(result.detail_dict(), separators=(",", ":")),
                ),
            )
            connection.execute(
                "UPDATE endpoints SET last_checked_at = ?, next_check_at = ? WHERE id = ?",
                (result.checked_at, next_check_at, result.endpoint_id),
            )
            return int(cursor.lastrowid)

    def history(
        self,
        endpoint_id: str | None = None,
        *,
        limit: int | None = 100,
        since: str | None = None,
        until: str | None = None,
        ascending: bool = False,
    ) -> list[HistoryRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if endpoint_id:
            clauses.append("endpoint_id = ?")
            params.append(endpoint_id)
        if since:
            clauses.append("checked_at >= ?")
            params.append(since)
        if until:
            clauses.append("checked_at <= ?")
            params.append(until)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        order = "ASC" if ascending else "DESC"
        limit_sql = ""
        if limit is not None:
            limit_sql = " LIMIT ?"
            params.append(limit)
        with self.connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM history{where} ORDER BY checked_at {order}{limit_sql}", params
            ).fetchall()
        return [
            HistoryRecord(
                id=row["id"],
                endpoint_id=row["endpoint_id"],
                checked_at=row["checked_at"],
                status=Status(row["status"]),
                response_ms=row["response_ms"],
                message=row["message"],
                detail=json.loads(row["detail_json"]),
            )
            for row in rows
        ]

    def history_by_endpoint(
        self, endpoint_ids: list[str], *, limit_per_endpoint: int = 50
    ) -> dict[str, list[HistoryRecord]]:
        """Load bounded histories for many endpoints without an N+1 query."""
        result: dict[str, list[HistoryRecord]] = {
            endpoint_id: [] for endpoint_id in endpoint_ids
        }
        if not endpoint_ids or limit_per_endpoint <= 0:
            return result
        # Stay comfortably below SQLite's common 999-variable limit. Windowed
        # ranking keeps the amount of history materialized per endpoint bounded.
        for offset in range(0, len(endpoint_ids), 500):
            chunk = endpoint_ids[offset : offset + 500]
            placeholders = ", ".join("?" for _ in chunk)
            sql = f"""
            SELECT * FROM (
                SELECT h.*, ROW_NUMBER() OVER (
                    PARTITION BY endpoint_id ORDER BY checked_at DESC, id DESC
                ) AS endpoint_rank
                FROM history h
                WHERE endpoint_id IN ({placeholders})
            ) ranked
            WHERE endpoint_rank <= ?
            ORDER BY endpoint_id, checked_at DESC, id DESC
            """
            with self.connect() as connection:
                rows = connection.execute(sql, [*chunk, limit_per_endpoint]).fetchall()
            for row in rows:
                result[row["endpoint_id"]].append(
                    HistoryRecord(
                        id=row["id"],
                        endpoint_id=row["endpoint_id"],
                        checked_at=row["checked_at"],
                        status=Status(row["status"]),
                        response_ms=row["response_ms"],
                        message=row["message"],
                        detail=json.loads(row["detail_json"]),
                    )
                )
        return result

    def latest_statuses(self) -> dict[str, HistoryRecord]:
        sql = """
        SELECT h.* FROM history h
        JOIN (SELECT endpoint_id, MAX(id) AS max_id FROM history GROUP BY endpoint_id) latest
          ON latest.max_id = h.id
        """
        with self.connect() as connection:
            rows = connection.execute(sql).fetchall()
        return {
            row["endpoint_id"]: HistoryRecord(
                id=row["id"], endpoint_id=row["endpoint_id"], checked_at=row["checked_at"],
                status=Status(row["status"]), response_ms=row["response_ms"],
                message=row["message"], detail=json.loads(row["detail_json"]),
            )
            for row in rows
        }

    def sla(self, endpoint_id: str, *, days: int) -> tuple[float | None, int]:
        since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        endpoint = self.get_endpoint(endpoint_id)
        if not endpoint:
            return None, 0
        records = self.history(endpoint_id, limit=None, since=since)
        if not records:
            return None, 0
        up = sum(
            record.status == Status.UP
            or (record.status == Status.DEGRADED and endpoint.degraded_counts_as_up)
            for record in records
        )
        return up / len(records) * 100, len(records)

    def cleanup_history(self, older_than_days: int) -> int:
        cutoff = (datetime.now(UTC) - timedelta(days=older_than_days)).isoformat()
        with self.connect() as connection:
            cursor = connection.execute("DELETE FROM history WHERE checked_at < ?", (cutoff,))
            return cursor.rowcount

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self.connect() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value_json"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO settings(key, value_json) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                (key, json.dumps(value)),
            )

    def update_alert_state(
        self, endpoint_id: str, *, failure_count: int, notified_status: str | None = None
    ) -> None:
        with self.connect() as connection:
            if notified_status is None:
                connection.execute(
                    "UPDATE alert_state SET failure_count = ? WHERE endpoint_id = ?",
                    (failure_count, endpoint_id),
                )
            else:
                connection.execute(
                    """UPDATE alert_state SET failure_count = ?, last_notified_status = ?,
                       last_notified_at = ? WHERE endpoint_id = ?""",
                    (failure_count, notified_status, utc_now(), endpoint_id),
                )

    def alert_state(self, endpoint_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM alert_state WHERE endpoint_id = ?", (endpoint_id,)).fetchone()
        return dict(row) if row else {"failure_count": 0, "last_notified_status": None}

    @staticmethod
    def _endpoint_values(endpoint: Endpoint) -> dict[str, Any]:
        return {
            "id": endpoint.id,
            "name": endpoint.name,
            "endpoint_type": endpoint.endpoint_type.value,
            "target": endpoint.target,
            "enabled": int(endpoint.enabled),
            "interval_seconds": endpoint.interval_seconds,
            "timeout_seconds": endpoint.timeout_seconds,
            "strategies_json": json.dumps([strategy.to_dict() for strategy in endpoint.strategies]),
            "success_policy": endpoint.success_policy,
            "success_threshold": endpoint.success_threshold,
            "latency_warning_ms": endpoint.latency_warning_ms,
            "degraded_counts_as_up": int(endpoint.degraded_counts_as_up),
            "notifications_enabled": int(endpoint.notifications_enabled),
            "notify_after_failures": endpoint.notify_after_failures,
            "recovery_notifications": int(endpoint.recovery_notifications),
            "email_enabled": int(endpoint.email_enabled),
            "created_at": endpoint.created_at,
            "updated_at": endpoint.updated_at,
            "last_checked_at": endpoint.last_checked_at,
            "next_check_at": endpoint.next_check_at,
        }

    @staticmethod
    def _endpoint_from_row(row: sqlite3.Row) -> Endpoint:
        return Endpoint(
            id=row["id"], name=row["name"], endpoint_type=EndpointType(row["endpoint_type"]),
            target=row["target"], enabled=bool(row["enabled"]),
            interval_seconds=row["interval_seconds"], timeout_seconds=row["timeout_seconds"],
            strategies=[StrategyConfig.from_dict(value) for value in json.loads(row["strategies_json"])],
            success_policy=row["success_policy"], success_threshold=row["success_threshold"],
            latency_warning_ms=row["latency_warning_ms"],
            degraded_counts_as_up=bool(row["degraded_counts_as_up"]),
            notifications_enabled=bool(row["notifications_enabled"]),
            notify_after_failures=row["notify_after_failures"],
            recovery_notifications=bool(row["recovery_notifications"]),
            email_enabled=bool(row["email_enabled"]), created_at=row["created_at"],
            updated_at=row["updated_at"], last_checked_at=row["last_checked_at"],
            next_check_at=row["next_check_at"],
        )
