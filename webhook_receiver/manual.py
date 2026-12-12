"""Track one background collection launched from the local dashboard."""

import os
import subprocess
import sys
from pathlib import Path
from threading import Lock
from uuid import uuid4


class ManualCollection:
    def __init__(self, config: Path, inbox_dir: Path):
        self.config = config
        self.inbox_dir = inbox_dir
        runtime = inbox_dir / "runtime"
        self.work_dir = runtime if (runtime / "config" / config.name).resolve() == config else Path.cwd()
        self.lock = Lock()
        self.process = None
        self.job = None

    def status(self) -> dict | None:
        with self.lock:
            return self._status()

    def _status(self) -> dict | None:
        if self.job is None:
            return None
        code = self.process.poll()
        state = "running" if code is None else {0: "finished", 75: "busy"}.get(code, "failed")
        return {**self.job, "state": state}

    def start(self, port: int, kind: str, target_id: str, label: str) -> dict | None:
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                return None
            command = [sys.executable, "-B", "-m", "trendradar"]
            if kind == "all":
                command.append("--collect-now")
            else:
                command.extend(["--collect-topic" if kind == "search" else "--collect-channel", target_id])
            env = dict(os.environ,
                       CONFIG_PATH=str(self.config),
                       GENERIC_WEBHOOK_URL=f"http://127.0.0.1:{port}/webhook",
                       LITELLM_LOCAL_MODEL_COST_MAP="True", PYTHONUNBUFFERED="1")
            root = str(Path(__file__).resolve().parent.parent)
            env["PYTHONPATH"] = os.pathsep.join(filter(None, [root, env.get("PYTHONPATH")]))
            with (self.inbox_dir / "manual-collection.log").open("ab") as log:
                self.process = subprocess.Popen(
                    command, cwd=self.work_dir, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                )
            self.job = {"id": uuid4().hex, "kind": kind, "target_id": target_id, "label": label}
            return self._status()
