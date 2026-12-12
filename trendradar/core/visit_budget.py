"""Limit and record the outbound visits started by a collection task."""

import sqlite3
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path

import requests


DEFAULT_MAX_VISITS = 100
_active_budget = ContextVar("collection_visit_budget", default=None)


def validate_max_visits(value: object, field: str = "访问上限") -> int:
    if type(value) is not int or not 1 <= value <= 2**53 - 1:
        raise ValueError(f"{field}须为正整数")
    return value


class VisitLimitReached(ValueError):
    pass


class VisitBudget:
    def __init__(self, limit: int):
        self.limit = validate_max_visits(limit)
        self.count = 0
        self.stopped = False

    @property
    def limit_message(self) -> str:
        return f"达到本次访问上限（{self.count}/{self.limit}）"

    def check(self) -> None:
        if self.count >= self.limit:
            self.stopped = True
            raise VisitLimitReached(self.limit_message)

    def take(self) -> None:
        self.check()
        self.count += 1

    @contextmanager
    def activate(self):
        token = _active_budget.set(self)
        try:
            yield
        finally:
            _active_budget.reset(token)

    def summary(self) -> dict:
        return {"visits": self.count, "limit": self.limit, "limit_reached": self.stopped}


def count_visit() -> None:
    if (budget := _active_budget.get()) is not None:
        budget.take()


def check_visit() -> None:
    if (budget := _active_budget.get()) is not None:
        budget.check()


class CountedSession(requests.Session):
    def send(self, request, **kwargs):
        # requests follows redirects by calling send again.
        count_visit()
        return super().send(request, **kwargs)


def _stats_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / "collection" / "visits.db"


def save_visit_stats(data_dir: str | Path, stats: dict[tuple[str, str], dict], collected_at: str) -> None:
    if not stats:
        return
    path = _stats_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS last_collection_visits (
                kind TEXT NOT NULL, task_id TEXT NOT NULL, collected_at TEXT NOT NULL,
                visits INTEGER NOT NULL, visit_limit INTEGER NOT NULL, limit_reached INTEGER NOT NULL,
                PRIMARY KEY (kind, task_id)
            )
        """)
        connection.executemany(
            "INSERT OR REPLACE INTO last_collection_visits VALUES (?, ?, ?, ?, ?, ?)",
            ((kind, task_id, collected_at, row["visits"], row["limit"], row["limit_reached"])
             for (kind, task_id), row in stats.items()),
        )


def load_visit_stats(data_dir: str | Path) -> dict[tuple[str, str], dict]:
    path = _stats_path(data_dir)
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'last_collection_visits'"
        ).fetchone():
            return {}
        return {
            (kind, task_id): {"collected_at": at, "visits": visits, "limit": limit, "limit_reached": bool(stopped)}
            for kind, task_id, at, visits, limit, stopped in connection.execute(
                "SELECT kind, task_id, collected_at, visits, visit_limit, limit_reached FROM last_collection_visits"
            )
        }
