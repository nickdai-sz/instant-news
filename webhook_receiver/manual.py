"""Run manual collections from the local dashboard in request order."""

import logging
import os
import subprocess
import sys
from collections import deque
from pathlib import Path
from threading import Lock, Thread
from uuid import uuid4


logger = logging.getLogger(__name__)


class ManualCollection:
    def __init__(self, config: Path, inbox_dir: Path):
        self.config = config
        self.inbox_dir = inbox_dir
        runtime = inbox_dir / "runtime"
        self.work_dir = runtime if (runtime / "config" / config.name).resolve() == config else Path.cwd()
        self.lock = Lock()
        self.job = None
        self.queue = deque()

    def status(self) -> dict:
        with self.lock:
            return self._status()

    def _status(self) -> dict:
        return {"job": self.job, "queued": list(self.queue)}

    def start(self, port: int, kind: str, target_id: str, label: str) -> dict | None:
        job = {"id": uuid4().hex, "kind": kind, "target_id": target_id, "label": label}
        with self.lock:
            if self.job and self.job["state"] == "running":
                if kind == "all" or self.job["kind"] == "all" or any(
                    item["kind"] == kind and item["target_id"] == target_id for item in (self.job, *self.queue)
                ):
                    return None
                self.queue.append({**job, "state": "queued"})
            else:
                process = self._spawn(port, job)
                self.job = {**job, "state": "running"}
                Thread(target=self._finish_and_run_queued, args=(port, process), daemon=True).start()
            return self._status()

    def _finish_and_run_queued(self, port: int, process: subprocess.Popen) -> None:
        while True:
            code = process.wait()
            with self.lock:
                self.job = {**self.job, "state": {0: "finished", 75: "busy"}.get(code, "failed")}
                while self.queue:
                    job = self.queue.popleft()
                    try:
                        process = self._spawn(port, job)
                    except OSError:
                        logger.exception("无法启动排队的采集任务 %s", job["target_id"])
                        self.job = {**job, "state": "failed"}
                        continue
                    self.job = {**job, "state": "running"}
                    break
                else:
                    return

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
        root = str(Path(__file__).resolve().parent.parent)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [root, env.get("PYTHONPATH")]))
        with (self.inbox_dir / "manual-collection.log").open("ab") as log:
            return subprocess.Popen(
                command, cwd=self.work_dir, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            )
