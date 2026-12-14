"""Single-account browser sessions for the HTTPS inbox."""

import hmac
import re
import secrets
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from threading import Lock
from time import monotonic


SESSION_COOKIE = "__Host-trendradar"
SESSION_SECONDS = 24 * 60 * 60
MAX_SESSIONS = 128


def session_token(cookie_header: str) -> str:
    try:
        cookie = SimpleCookie(cookie_header).get(SESSION_COOKIE)
    except CookieError:
        return ""
    return cookie.value if cookie else ""


def session_cookie(token: str) -> str:
    max_age = SESSION_SECONDS if token else 0
    return f"{SESSION_COOKIE}={token}; Path=/; Max-Age={max_age}; Secure; HttpOnly; SameSite=Strict"


class Login:
    def __init__(self, password_file: Path):
        from bcrypt import checkpw

        username, _, password_hash = password_file.read_bytes().strip().partition(b":")
        if not re.fullmatch(rb"[a-zA-Z0-9_.-]{1,64}", username) or not re.fullmatch(
            rb"\$2[aby]\$(?:0[4-9]|1[0-6])\$[./A-Za-z0-9]{53}", password_hash,
        ):
            raise ValueError("登录密码文件须包含一条由 htpasswd -B 生成的账号记录")
        self._username = username
        self._password_hash = password_hash
        self._check_password = checkpw
        self._sessions: dict[str, float] = {}
        self._lock = Lock()

    def open(self, username: str, password: str, previous_token: str) -> str:
        encoded = password.encode()
        if not 0 < len(encoded) <= 72 or not self._check_password(encoded, self._password_hash):
            return ""
        if not hmac.compare_digest(username.encode(), self._username):
            return ""
        token = secrets.token_urlsafe(32)
        with self._lock:
            now = monotonic()
            self._sessions.pop(previous_token, None)
            self._sessions = {key: expiry for key, expiry in self._sessions.items() if expiry > now}
            if len(self._sessions) >= MAX_SESSIONS:
                self._sessions.pop(next(iter(self._sessions)))
            self._sessions[token] = now + SESSION_SECONDS
        return token

    def active(self, token: str) -> bool:
        with self._lock:
            return self._sessions.get(token, 0) > monotonic()

    def close(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(token, None)
