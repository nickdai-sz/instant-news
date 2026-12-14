"""Run manual collections from the local dashboard in request order."""

import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from threading import Condition, Lock, Thread
from time import monotonic
from uuid import uuid4

from trendradar.storage.articles import ARTICLE_DB_ENV


logger = logging.getLogger(__name__)

TASK_KINDS = {"website", "rss", "search"}
TERMINAL_TASK_STATES = {"finished", "partial", "failed", "skipped", "stopped"}
TASK_STATES = {"pending", "running"} | TERMINAL_TASK_STATES
TASK_COUNTS = ("pages", "detail_pages", "items", "visits", "queries", "total_queries")
WATCH_INTERVAL_SECONDS = 0.25
# Leave time for the worker to close both default browser sessions.
STOP_GRACE_SECONDS = 35


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _snapshot(job: dict) -> dict:
    return {**job, "tasks": [task.copy() for task in job["tasks"]]}


def _pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class ManualCollection:
    def __init__(self, config: Path, inbox_dir: Path, *, article_db: Path | None = None):
        self.config = config
        self.inbox_dir = inbox_dir
        self.article_db = article_db
        runtime = inbox_dir / "runtime"
        self.work_dir = runtime if (runtime / "config" / config.name).resolve() == config else Path.cwd()
        self.lock = Condition(Lock())
        self.job = None
        self.queue = deque()
        self.recent_jobs = deque(maxlen=100)
        self._process = None
        self._attached_pid = None
        self._stop_deadline = None
        self._progress_path = None
        self._progress_offset = 0
        self._active_meta_path = self.inbox_dir / "active-collection.json"
        self._recover_active_job()

    def status(self) -> dict:
        with self.lock:
            return self._status()

    def _status(self) -> dict:
        self._read_progress()
        return {
            "job": _snapshot(self.job) if self.job else None,
            "queued": [_snapshot(job) for job in self.queue],
            "recent_jobs": [_snapshot(job) for job in self.recent_jobs],
        }

    def start(self, port: int, kind: str, target_id: str, label: str, tasks: list[dict] | None = None) -> dict | None:
        if tasks is None:
            tasks = [{"id": target_id, "kind": kind, "label": label}] if kind in TASK_KINDS else []
        queued_at = _utc_now()
        job = {
            "id": uuid4().hex,
            "kind": kind,
            "target_id": target_id,
            "label": label,
            "tasks": [
                {
                    "id": task["id"], "kind": task["kind"], "label": task["label"],
                    "state": "pending", "updated_at": queued_at, "started_at": None, "finished_at": None,
                }
                for task in tasks
            ],
        }
        with self.lock:
            if self.job and self.job["state"] == "stopping":
                return None
            if self.job and self.job["state"] == "running":
                if kind == "all" or self.job["kind"] == "all" or any(
                    item["kind"] == kind and item["target_id"] == target_id for item in (self.job, *self.queue)
                ):
                    return None
                self.queue.append({**job, "state": "queued"})
            else:
                self._process = self._spawn(port, job)
                self.recent_jobs.clear()
                self.job = {**job, "state": "running"}
                Thread(target=self._finish_and_run_queued, args=(port,), daemon=True).start()
            return self._status()

    def stop(self, job_id: str) -> dict | None:
        with self.lock:
            if not self.job or self.job["id"] != job_id:
                return None
            state = self.job["state"]
            if state in ("stopping", "stopped"):
                return self._status()
            if state != "running":
                return None
            if self._process is not None:
                if self._process.poll() is not None:
                    return None
                try:
                    self._process.terminate()
                except ProcessLookupError:
                    return None
            elif self._attached_pid is not None:
                if not _pid_alive(self._attached_pid):
                    return None
                try:
                    if os.name == "posix":
                        os.killpg(self._attached_pid, signal.SIGTERM)
                    else:
                        os.kill(self._attached_pid, signal.SIGTERM)
                except ProcessLookupError:
                    return None
            else:
                return None
            self.job["state"] = "stopping"
            self._stop_deadline = monotonic() + STOP_GRACE_SECONDS
            while self.queue:
                queued = self.queue.popleft()
                self._finish_job(queued, stopped=True)
                queued["stopped_by"] = job_id
                self.recent_jobs.append(queued)
            self.lock.notify()
            return self._status()

    def _finish_and_run_queued(self, port: int) -> None:
        with self.lock:
            while self._process is not None:
                code = self._wait_for_exit(self._process)
                self._read_progress()
                self._clear_progress()
                self._clear_active_meta()
                self._finish_job(self.job, code, stopped=self.job["state"] == "stopping")
                self._process = None
                self._stop_deadline = None
                while self.queue:
                    self.recent_jobs.append(self.job)
                    self.job = self.queue.popleft()
                    try:
                        self._process = self._spawn(port, self.job)
                    except OSError:
                        logger.exception("无法启动排队的采集任务 %s", self.job["target_id"])
                        self._finish_job(self.job, 1, error="无法启动采集进程")
                        continue
                    self.job["state"] = "running"
                    break

    def _save_active_meta(self, pid: int, job: dict) -> None:
        if type(pid) is not int or pid <= 0 or self._progress_path is None:
            return
        try:
            self._active_meta_path.write_text(
                json.dumps({
                    "pid": pid,
                    "job": _snapshot({**job, "state": "running"}),
                    "progress_path": str(self._progress_path),
                }, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            logger.exception("无法保存活动采集任务状态")

    def _clear_active_meta(self) -> None:
        try:
            self._active_meta_path.unlink(missing_ok=True)
        except OSError:
            logger.exception("无法清理活动采集任务状态")

    def _recover_active_job(self) -> None:
        if not self._active_meta_path.exists():
            return
        try:
            data = json.loads(self._active_meta_path.read_text(encoding="utf-8"))
            pid = data.get("pid")
            job = data.get("job")
            progress = Path(data["progress_path"])
        except (OSError, ValueError, KeyError, TypeError):
            self._clear_active_meta()
            return
        if not isinstance(job, dict) or not _pid_alive(pid) or not progress.exists():
            self._clear_active_meta()
            return
        self.job = {**job, "state": "running"}
        self._attached_pid = pid
        self._progress_path = progress
        self._progress_offset = 0
        self._read_progress()
        Thread(target=self._watch_attached, daemon=True).start()

    def _watch_attached(self) -> None:
        with self.lock:
            while self._attached_pid is not None and _pid_alive(self._attached_pid):
                delay = WATCH_INTERVAL_SECONDS
                if self._stop_deadline is not None:
                    remaining = self._stop_deadline - monotonic()
                    if remaining <= 0:
                        self._stop_deadline = None
                        try:
                            if os.name == "posix":
                                os.killpg(self._attached_pid, signal.SIGKILL)
                            else:
                                os.kill(self._attached_pid, signal.SIGKILL)
                        except OSError:
                            pass
                    else:
                        delay = min(delay, remaining)
                self.lock.wait(delay)
            if self._attached_pid is None:
                return
            self._read_progress()
            self._clear_progress()
            self._clear_active_meta()
            self._finish_job(self.job, 0, stopped=self.job["state"] == "stopping")
            self._attached_pid = None
            self._stop_deadline = None

    def _wait_for_exit(self, process: subprocess.Popen) -> int:
        # Poll and signal under the same lock so the worker cannot be reaped
        # between the last liveness check and signaling its private group.
        while (code := process.poll()) is None:
            delay = WATCH_INTERVAL_SECONDS
            if self._stop_deadline is not None:
                remaining = self._stop_deadline - monotonic()
                if remaining <= 0:
                    self._stop_deadline = None
                    self._kill_worker(process)
                else:
                    delay = min(delay, remaining)
            self.lock.wait(delay)
        return code

    @staticmethod
    def _kill_worker(process: subprocess.Popen) -> None:
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            pass
        except OSError:
            logger.exception("无法强制停止采集进程")

    def _finish_job(self, job: dict, code: int = 0, *, error: str = "", stopped: bool = False) -> None:
        job["state"] = "stopped" if stopped else {0: "finished", 75: "busy"}.get(code, "failed")
        finished_at = _utc_now()
        for task in job["tasks"]:
            if task["state"] in TERMINAL_TASK_STATES:
                continue
            running = task["state"] == "running"
            if stopped:
                state = "stopped" if running else "skipped"
                reason = "用户已停止采集" if running else "用户已停止采集，任务尚未启动"
            else:
                state = "failed" if running else "skipped"
                reason = error or {
                    0: "采集进程结束前未报告任务结果" if running else "采集进程结束前未启动任务",
                    75: "已有采集任务在运行",
                }.get(code, f"采集进程退出（代码 {code}）")
            task.update(state=state, updated_at=finished_at, finished_at=finished_at, error=reason)

    def _read_progress(self) -> None:
        if self._progress_path is None:
            return
        tasks = {(task["kind"], task["id"]): task for task in self.job["tasks"]}
        try:
            with self._progress_path.open("rb") as stream:
                stream.seek(self._progress_offset)
                while line := stream.readline():
                    if not line.endswith(b"\n"):
                        break
                    self._progress_offset = stream.tell()
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    self._merge_progress(tasks, event)
        except OSError:
            logger.exception("无法读取采集任务进度")

    def _merge_progress(self, tasks: dict, event: dict) -> None:
        if not isinstance(event, dict):
            return
        kind, task_id, state = (event.get(field) for field in ("kind", "id", "state"))
        if not all(isinstance(value, str) for value in (kind, task_id, state)):
            return
        if kind not in TASK_KINDS or not task_id or state not in TASK_STATES:
            return
        task = tasks.get((kind, task_id))
        if task is None:
            label = event.get("label")
            task = {
                "id": task_id, "kind": kind, "label": label if isinstance(label, str) and label else task_id,
                "state": "pending", "started_at": None, "finished_at": None,
            }
            tasks[kind, task_id] = task
            self.job["tasks"].append(task)
        if task["state"] in TERMINAL_TASK_STATES or (task["state"] == "running" and state == "pending"):
            return
        timestamp = event.get("updated_at")
        if not isinstance(timestamp, str) or not timestamp:
            timestamp = _utc_now()
        task.update(state=state, updated_at=timestamp)
        if state == "running" and task["started_at"] is None:
            task["started_at"] = timestamp
        if state in TERMINAL_TASK_STATES:
            task["finished_at"] = timestamp
        for field in TASK_COUNTS:
            value = event.get(field)
            if type(value) is int and value >= 0:
                task[field] = value
        for field in ("phase", "error", "stop_reason"):
            if isinstance(event.get(field), str):
                task[field] = event[field]

    def _clear_progress(self) -> None:
        if self._progress_path is None:
            return
        try:
            self._progress_path.unlink(missing_ok=True)
        except OSError:
            logger.exception("无法清理采集进度文件")
        finally:
            self._progress_path = None
            self._progress_offset = 0

    def _spawn(self, port: int, job: dict) -> subprocess.Popen:
        command = [sys.executable, "-B", "-m", "trendradar"]
        if job["kind"] == "all":
            command.append("--collect-now")
        else:
            command.extend(["--collect-topic" if job["kind"] == "search" else "--collect-channel", job["target_id"]])
        env = dict(os.environ,
                   CONFIG_PATH=str(self.config),
                   GENERIC_WEBHOOK_URL=f"http://127.0.0.1:{port}/webhook",
                   LITELLM_LOCAL_MODEL_COST_MAP="True", PYTHONUNBUFFERED="1")
        if self.article_db is not None:
            env[ARTICLE_DB_ENV] = str(self.article_db)
        root = str(Path(__file__).resolve().parent.parent)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [root, env.get("PYTHONPATH")]))
        descriptor, location = tempfile.mkstemp(prefix="manual-collection-", suffix=".jsonl", dir=self.inbox_dir.resolve())
        self._progress_path = Path(location)
        env["TRENDRADAR_COLLECTION_PROGRESS"] = location
        try:
            os.close(descriptor)
            with (self.inbox_dir / "manual-collection.log").open("ab") as log:
                process = subprocess.Popen(
                    command, cwd=self.work_dir, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                    start_new_session=os.name == "posix",
                )
            self._save_active_meta(process.pid, job)
            return process
        except OSError:
            self._clear_progress()
            raise
