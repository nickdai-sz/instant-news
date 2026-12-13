"""Publish task progress to the local manual collection receiver."""

import json
import os
from datetime import datetime, timezone


def report_task(kind: str, task_id: str, label: str, state: str, **fields) -> None:
    path = os.environ.get("TRENDRADAR_COLLECTION_PROGRESS")
    if not path:
        return
    event = {
        "id": task_id,
        "kind": kind,
        "label": label,
        "state": state,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        **fields,
    }
    try:
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        # Telemetry should not interrupt an otherwise healthy collection.
        pass
