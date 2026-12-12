"""Track when each website or search topic is next eligible to run."""

import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path


_INTERVAL = re.compile(r"[1-9][0-9]{0,5}[mhd]")
_SECONDS = {"m": 60, "h": 3600, "d": 86400}


@contextmanager
def collector_slot(data_dir: str):
    path = Path(data_dir) / "collection" / "collector.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=0)) as connection:
        try:
            connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            yield False
        else:
            yield True


def validate_frequency(value: object, field: str) -> str:
    if isinstance(value, str) and (value in {"daily", "always"} or _INTERVAL.fullmatch(value)):
        return value
    raise ValueError(f"{field} 须为 daily、always 或带单位的正整数（如 30m、6h、2d）")


class CollectionRun:
    """Serialize a collection batch and record only results saved successfully."""

    def __init__(self, data_dir: str, kind: str, now: datetime, frequencies: dict[str, str], scope: str = ""):
        self.due = set(frequencies)
        self.cached_times: dict[str, str] = {}
        self._scheduled = {task_id for task_id, frequency in frequencies.items() if frequency != "always"}
        self._connection: sqlite3.Connection | None = None
        self._timestamp = now.timestamp()
        self._scope = scope
        if not self._scheduled:
            return

        today = now.date().isoformat()
        path = Path(data_dir) / "collection" / f"{kind}.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=0)
        try:
            connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            connection.close()
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            self.due.difference_update(self._scheduled)
            return

        try:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS collection_runs (
                    scope TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    crawl_date TEXT NOT NULL,
                    crawl_time TEXT NOT NULL,
                    PRIMARY KEY (scope, task_id)
                )
            """)
            for task_id, started_at, crawl_date, crawl_time in connection.execute(
                "SELECT task_id, started_at, crawl_date, crawl_time FROM collection_runs WHERE scope = ?", (scope,)
            ):
                if task_id not in self._scheduled:
                    continue
                frequency = frequencies[task_id]
                if frequency == "daily":
                    due = crawl_date < today
                else:
                    due = self._timestamp - started_at >= int(frequency[:-1]) * _SECONDS[frequency[-1]]
                if not due:
                    self.due.remove(task_id)
                    if crawl_date == today:
                        self.cached_times[task_id] = crawl_time
        except BaseException:
            connection.close()
            raise
        self._connection = connection

    def record_success(self, task_ids: set[str], crawl_date: str, crawl_time: str) -> None:
        if self._connection is not None:
            self._connection.executemany(
                "INSERT OR REPLACE INTO collection_runs VALUES (?, ?, ?, ?, ?)",
                ((self._scope, task_id, self._timestamp, crawl_date, crawl_time)
                 for task_id in task_ids & self.due & self._scheduled),
            )
            self._connection.commit()

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()


def cached_collection_items(data, cached_times: dict[str, str]) -> dict:
    """Recover the latest batch for skipped tasks from today's saved results."""
    if data is None:
        return {}
    return {
        task_id: [item for item in data.items.get(task_id, []) if item.last_time == crawl_time]
        for task_id, crawl_time in cached_times.items()
    }
