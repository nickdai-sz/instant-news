"""Keep a Crawl4AI page alive in its isolated Python environment."""

import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread

from .browser_policy import BrowserError


def _default_python() -> Path:
    environment = Path(__file__).with_name("runtime") / ".venv"
    return environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


class Crawl4AISession:
    def __init__(self, *, timeout, runtime_python=""):
        configured = runtime_python or os.environ.get("TRENDRADAR_CRAWL4AI_PYTHON")
        self.python = os.path.expanduser(configured) if configured else str(_default_python())
        self.timeout = timeout
        self._process = None
        self._reader = None
        self._responses = Queue()

    def _start(self):
        worker = Path(__file__).with_name("crawl4ai_worker.py")
        try:
            self._process = subprocess.Popen(
                [self.python, "-I", str(worker), str(self.timeout)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8", bufsize=1,
            )
        except OSError as error:
            raise BrowserError("无法启动 Crawl4AI，请先安装独立运行环境，或检查 rss.browser.runtime_python") from error
        self._reader = Thread(target=self._read_responses, args=(self._process.stdout,), daemon=True)
        self._reader.start()

    def _read_responses(self, stdout):
        try:
            for line in stdout:
                self._responses.put(line)
        finally:
            self._responses.put(None)

    def _request(self, args, *, max_wait=None):
        timeout = args[1].get("timeout", 60) if args[0] == "llm" else self.timeout
        wait_seconds = timeout + 10
        if max_wait is not None:
            wait_seconds = min(wait_seconds, max(1.0, max_wait))
        try:
            self._process.stdin.write(json.dumps(args) + "\n")
            self._process.stdin.flush()
            line = self._responses.get(timeout=wait_seconds)
        except (OSError, UnicodeError, Empty) as error:
            self._stop()
            raise BrowserError(f"Crawl4AI 浏览器命令超时或会话中断（{args[0]}）") from error
        if line is None:
            self._stop()
            raise BrowserError("Crawl4AI 浏览器会话已退出")
        try:
            result = json.loads(line)
        except ValueError as error:
            self._stop()
            raise BrowserError("Crawl4AI 返回了无效响应") from error
        if not isinstance(result, dict) or "data" not in result:
            message = result.get("error") if isinstance(result, dict) else None
            raise BrowserError(message or "Crawl4AI 返回了无效响应")
        return result["data"]

    def _stop(self):
        process = self._process
        self._process = None
        if process is None:
            return
        if process.stdin:
            try:
                process.stdin.close()
            except OSError:
                pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        if self._reader:
            self._reader.join(timeout=1)
        if process.stdout:
            process.stdout.close()
        self._reader = None
        self._responses = Queue()

    def run(self, *args, max_wait=None):
        command = args[0]
        if command == "close":
            try:
                return self._request(args, max_wait=5.0) if self._process else {}
            finally:
                self._stop()
        if self._process is None:
            if command != "open":
                raise BrowserError("Crawl4AI 会话尚未打开页面")
            self._start()
        return self._request(args, max_wait=max_wait)
