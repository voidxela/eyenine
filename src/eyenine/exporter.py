from __future__ import annotations

import csv
import json
from pathlib import Path

from .database import Database


EXPORT_COLUMNS = ["id", "endpoint_id", "endpoint_name", "target", "checked_at", "status", "response_ms", "message", "detail"]


def export_history(
    database: Database,
    output: str | Path,
    *,
    endpoint_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
) -> int:
    path = Path(output)
    records = database.history(endpoint_id, limit=None, since=since, until=until, ascending=True)
    endpoints = {endpoint.id: endpoint for endpoint in database.list_endpoints()}
    rows = []
    for record in records:
        endpoint = endpoints.get(record.endpoint_id)
        rows.append({
            "id": record.id,
            "endpoint_id": record.endpoint_id,
            "endpoint_name": endpoint.name if endpoint else "Deleted endpoint",
            "target": endpoint.target if endpoint else "",
            "checked_at": record.checked_at,
            "status": record.status.value,
            "response_ms": round(record.response_ms, 3),
            "message": record.message,
            "detail": record.detail,
        })
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".csv":
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=EXPORT_COLUMNS)
            writer.writeheader()
            for row in rows:
                row = dict(row)
                row["detail"] = json.dumps(row["detail"], separators=(",", ":"))
                writer.writerow(row)
    elif path.suffix.lower() == ".json":
        path.write_text(json.dumps({"schema_version": 1, "checks": rows}, indent=2), encoding="utf-8")
    else:
        raise ValueError("Export filename must end with .csv or .json")
    return len(rows)
