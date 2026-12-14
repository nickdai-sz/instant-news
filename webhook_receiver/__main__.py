"""Local inbox for the default TrendRadar generic webhook payload."""

import argparse
import json
import os
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from trendradar.storage.articles import article_db_path, init_article_tables, record_article
from trendradar.utils.article import format_article_text

from .auth import Login, session_cookie, session_token
from .dedup import filter_delivery
from .manual import ManualCollection
from .provenance import ACQUISITION_METHODS, article_badges, channel_methods


DEFAULT_PORT = 8765
DEFAULT_CHANNELS = Path("config/channels.json")
PAGE_SIZE = 20
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_LOGIN_BYTES = 4096
CHANNELS_API = "/api/v1/channels"
COLLECTION_API = "/api/v1/collection"
ARTICLES_API = "/api/v1/articles"
MANUAL_COLLECTION_API = COLLECTION_API + "/run"
STOP_COLLECTION_API = MANUAL_COLLECTION_API + "/stop"
SEARCH_TOPICS_API = COLLECTION_API + "/search-topics/"
SITE_CHANNEL_KINDS = {"rss", "website"}
STATIC_DIR = Path(__file__).with_name("static")
SESSION_ACTION = (
    '<form method="post" action="/logout">'
    '<button class="ui-btn" data-variant="ghost" data-size="sm">退出登录</button></form>'
).encode()
STATIC_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/channels": ("channels.html", "text/html; charset=utf-8"),
    "/channels.js": ("channels.js", "text/javascript; charset=utf-8"),
    "/channel-controls.min.js": ("channel-controls.min.js", "text/javascript; charset=utf-8"),
    "/channel-controls.css": ("channel-controls.css", "text/css; charset=utf-8"),
    "/inbox.css": ("inbox.css", "text/css; charset=utf-8"),
    "/login.css": ("login.css", "text/css; charset=utf-8"),
    "/inbox.js": ("inbox.js", "text/javascript; charset=utf-8"),
    "/pagination.js": ("pagination.js", "text/javascript; charset=utf-8"),
}


class Inbox:
    def __init__(self, path: Path, channels: Path | None = None):
        self.path = path.resolve()
        self.channels = channels
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            init_article_tables(db)
            db.execute("""
                CREATE TABLE IF NOT EXISTS deliveries (
                    id INTEGER PRIMARY KEY,
                    received_at TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS article_keys (
                    kind TEXT NOT NULL,
                    value TEXT NOT NULL,
                    PRIMARY KEY (kind, value)
                ) WITHOUT ROWID
            """)
            columns = {column[1] for column in db.execute("PRAGMA table_info(deliveries)")}
            if "visible_content" not in columns:
                db.execute("ALTER TABLE deliveries ADD COLUMN visible_content TEXT")
                for delivery_id, title, content in db.execute("SELECT id, title, content FROM deliveries ORDER BY id"):
                    visible, _, _ = filter_delivery(db, title, content)
                    if visible != content:
                        db.execute("UPDATE deliveries SET visible_content = ? WHERE id = ?", (visible, delivery_id))
            if "article_badges" not in columns:
                db.execute("ALTER TABLE deliveries ADD COLUMN article_badges TEXT NOT NULL DEFAULT '[]'")
                methods = channel_methods(self.channels)
                for delivery_id, content in db.execute("SELECT id, coalesce(visible_content, content) FROM deliveries"):
                    badges = json.dumps(article_badges(content, methods))
                    db.execute("UPDATE deliveries SET article_badges = ? WHERE id = ?", (badges, delivery_id))
            if "article" not in columns:
                db.execute("ALTER TABLE deliveries ADD COLUMN article TEXT")
            if "article_source_id" not in columns:
                db.execute("ALTER TABLE deliveries ADD COLUMN article_source_id INTEGER REFERENCES article_sources(id)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_deliveries_source ON deliveries(article_source_id)")
            for delivery_id, received_at, payload in db.execute("""
                SELECT id, received_at, article
                FROM deliveries
                WHERE article IS NOT NULL AND article_source_id IS NULL AND coalesce(visible_content, content) <> ''
            """):
                source_id = record_article(db, json.loads(payload), received_at)
                db.execute("UPDATE deliveries SET article_source_id = ? WHERE id = ?", (source_id, delivery_id))

    def save(
        self, title: str, content: str, url: str = "", method: str = "", article: dict | None = None,
    ) -> tuple[int | None, int, int]:
        received_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        methods = channel_methods(self.channels)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            source_id = record_article(db, article, received_at) if article is not None else None
            # Different website publications can share the publisher's generic title.
            content, accepted, duplicates = filter_delivery(
                db, title, content, url, url_identity=article is not None and method == "website",
            )
            if not accepted:
                return None, accepted, duplicates
            badges = [{"line": None, "method": method}] if url and method else article_badges(content, methods, method)
            cursor = db.execute(
                "INSERT INTO deliveries (received_at, title, content, article_badges, article_source_id) VALUES (?, ?, ?, ?, ?)",
                (received_at, title, "" if source_id is not None else content, json.dumps(badges), source_id),
            )
            return cursor.lastrowid, accepted, duplicates

    def search(self, keyword: str, page: int) -> dict:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            visible = "coalesce(d.visible_content, d.content)"
            joined = """
                FROM deliveries d
                LEFT JOIN article_sources s ON d.article_source_id = s.id
                LEFT JOIN articles a ON a.id = s.article_id
            """
            where = f"({visible} <> '' OR (d.article IS NULL AND a.id IS NOT NULL))"
            params = ()
            if keyword:
                where += f""" AND (
                    instr(lower(d.title), lower(?)) OR instr(lower({visible}), lower(?)) OR
                    instr(lower(a.url || ' ' || s.source || ' ' || a.published_at || ' ' ||
                        a.author || ' ' || a.summary || ' ' || a.content), lower(?))
                )"""
                params = (keyword, keyword, keyword)
            total = db.execute(f"SELECT count(*) {joined} WHERE {where}", params).fetchone()[0]
            page, pages = _page_bounds(total, page)
            rows = db.execute(
                f"""SELECT d.id, d.received_at, d.title, {visible} AS text, d.article_badges, d.article,
                           a.url, a.author, a.summary, a.published_at, a.content, a.content_truncated,
                           s.method, s.source
                    {joined} WHERE {where}
                    ORDER BY d.id DESC LIMIT ? OFFSET ?""",
                (*params, PAGE_SIZE, (page - 1) * PAGE_SIZE),
            ).fetchall()

        items = []
        for row in rows:
            article = json.loads(row["article"]) if row["article"] else None
            if row["url"] and article is None:
                article = _article_payload(row, row["method"], row["source"])
            items.append({
                "id": row["id"], "received_at": row["received_at"], "title": row["title"],
                "content": row["text"] or format_article_text(article),
                "article_badges": json.loads(row["article_badges"]), "article": article,
            })
        return {"items": items, "total": total, "page": page, "pages": pages}

    def search_articles(self, keyword: str, page: int) -> dict:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            where = ""
            params = ()
            if keyword:
                where = """WHERE instr(lower(a.title || ' ' || a.summary || ' ' || a.content || ' ' ||
                    a.author || ' ' || a.url), lower(?)) OR EXISTS (
                    SELECT 1 FROM article_sources s WHERE s.article_id = a.id AND instr(lower(s.source), lower(?))
                )"""
                params = (keyword, keyword)
            total = db.execute(f"SELECT count(*) FROM articles a {where}", params).fetchone()[0]
            page, pages = _page_bounds(total, page)
            rows = db.execute(f"""
                SELECT a.*,
                    EXISTS (
                        SELECT 1 FROM article_sources s JOIN deliveries d ON d.article_source_id = s.id
                        WHERE s.article_id = a.id
                    ) AS delivered,
                    (SELECT json_group_array(json_object('method', method, 'source', source))
                        FROM (SELECT DISTINCT method, source FROM article_sources WHERE article_id = a.id
                              ORDER BY method, source)) AS sources
                FROM articles a {where} ORDER BY a.last_seen DESC, a.id DESC LIMIT ? OFFSET ?
            """, (*params, PAGE_SIZE, (page - 1) * PAGE_SIZE)).fetchall()

        items = []
        for row in rows:
            sources = json.loads(row["sources"])
            primary = sources[0]
            article = _article_payload(row, primary["method"], primary["source"])
            items.append({
                "id": row["id"], "received_at": row["last_seen"], "title": row["title"],
                "content": format_article_text(article), "article": article, "sources": sources,
                "article_badges": [{"line": None, "method": method} for method in dict.fromkeys(s["method"] for s in sources)],
                "delivered": bool(row["delivered"]),
            })
        return {"items": items, "total": total, "page": page, "pages": pages}


def _page_bounds(total: int, page: int) -> tuple[int, int]:
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    return min(page, pages), pages


def _article_payload(row: sqlite3.Row, method: str, source: str) -> dict:
    article = {"type": "article", "title": row["title"], "url": row["url"], "method": method, "source": source}
    article.update({key: row[key] for key in ("author", "summary", "content", "published_at") if row[key]})
    if row["content_truncated"]:
        article["content_truncated"] = True
    return article


class InboxServer(ThreadingHTTPServer):
    def __init__(
        self, port: int, inbox: Inbox, channels: Path = DEFAULT_CHANNELS, config: Path | None = None,
        *, bind: str = "127.0.0.1", public_host: str = "", password_file: Path | None = None,
    ):
        self.inbox = inbox
        self.channels = channels.resolve()
        self.config = (config or Path(os.environ.get("CONFIG_PATH", "config/config.yaml"))).resolve()
        self.manual_collection = ManualCollection(self.config, self.inbox.path.parent, article_db=self.inbox.path)
        self.public_host = public_host.lower()
        if self.public_host and password_file is None:
            raise ValueError("对外发布须指定登录密码文件")
        self.login = Login(password_file) if password_file else None
        super().__init__((bind, port), InboxHandler)


class InboxHandler(BaseHTTPRequestHandler):
    server: InboxServer
    timeout = 15

    def _send(
        self, status: HTTPStatus, content_type: str, body: bytes, *, style_nonce: str = "",
        location: str = "", cookie: str = "",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if location:
            self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        policy = "default-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        if style_nonce:
            policy += f"; style-src 'self' 'nonce-{style_nonce}'"
        self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: HTTPStatus, value: dict) -> None:
        self._send(status, "application/json; charset=utf-8", json.dumps(value, ensure_ascii=False).encode())

    def _allowed_host(self) -> bool:
        port = self.server.server_port
        host = self.headers.get("Host", "").lower()
        if self.server.public_host and host == self.server.public_host:
            return True
        if host in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return True
        if port == 80 and host in ("127.0.0.1", "localhost"):
            return True
        self._json(HTTPStatus.FORBIDDEN, {"error": "请使用本机地址访问"})
        return False

    def _public_request(self) -> bool:
        return bool(self.server.public_host and self.headers.get("Host", "").lower() == self.server.public_host)

    def _session_token(self) -> str:
        return session_token(self.headers.get("Cookie", ""))

    def _redirect(self, location: str, *, cookie: str = "") -> None:
        self._send(HTTPStatus.SEE_OTHER, "text/plain; charset=utf-8", b"", location=location, cookie=cookie)

    def _allowed_request(self, path: str) -> bool:
        if not self._allowed_host():
            return False
        if not self._public_request():
            return True
        if path == "/webhook":
            self._json(HTTPStatus.NOT_FOUND, {"error": "地址不存在"})
            return False
        if self.command == "GET" and path in ("/login", "/login.css", "/inbox.css"):
            return True
        if self.command == "POST" and path in ("/login", "/logout"):
            return True
        if self.server.login.active(self._session_token()):
            return True
        if self.command == "GET" and path in ("/", "/channels"):
            self._redirect("/login?next=/channels" if path == "/channels" else "/login")
        else:
            self._json(HTTPStatus.UNAUTHORIZED, {"error": "请先登录"})
        return False

    def _login_page(self, target: str, *, invalid: bool = False) -> None:
        target = "/channels" if target == "/channels" else "/"
        body = (STATIC_DIR / "login.html").read_bytes().replace(b"__LOGIN_TARGET__", target.encode("ascii"))
        if invalid:
            body = body.replace(b'role="alert" hidden', b'role="alert"')
        self._send(HTTPStatus.UNAUTHORIZED if invalid else HTTPStatus.OK, "text/html; charset=utf-8", body)

    def _submit_login(self) -> None:
        if not self._allow_local_edit():
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
            if self.headers.get_content_type() != "application/x-www-form-urlencoded" or not 0 < length <= MAX_LOGIN_BYTES:
                raise ValueError
            fields = parse_qs(self.rfile.read(length).decode("utf-8"), max_num_fields=3, errors="strict")
        except (UnicodeError, ValueError):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "登录表单无效"})
            return
        target = "/channels" if fields.get("next", [""])[0] == "/channels" else "/"
        token = self.server.login.open(fields.get("username", [""])[0], fields.get("password", [""])[0], self._session_token())
        if token:
            self._redirect(target, cookie=session_cookie(token))
        else:
            self._login_page(target, invalid=True)

    def _storage_error(self, error: sqlite3.Error) -> None:
        self.log_error("SQLite: %s", error)
        self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "暂时无法访问 SQLite"})

    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        if not self._allowed_request(path):
            return
        if path == "/__login_ready" and self.server.login and not self._public_request():
            self._send(HTTPStatus.NO_CONTENT, "text/plain; charset=utf-8", b"")
            return
        if path == "/login" and self._public_request():
            target = "/channels" if query == "next=/channels" else "/"
            if self.server.login.active(self._session_token()):
                self._redirect(target)
            else:
                self._login_page(target)
            return
        if path in STATIC_ROUTES:
            filename, content_type = STATIC_ROUTES[path]
            body = (STATIC_DIR / filename).read_bytes()
            style_nonce = ""
            if path == "/channels":
                style_nonce = secrets.token_urlsafe(24)
                body = body.replace(b"__CHANNEL_STYLE_NONCE__", style_nonce.encode("ascii"))
            if path in ("/", "/channels"):
                body = body.replace(b"<!-- SESSION_ACTION -->", SESSION_ACTION if self._public_request() else b"")
            self._send(HTTPStatus.OK, content_type, body, style_nonce=style_nonce)
            return
        if path == CHANNELS_API:
            self._get_channels()
            return
        if path == COLLECTION_API:
            self._collection_settings()
            return
        if path == MANUAL_COLLECTION_API:
            self._json(HTTPStatus.OK, self.server.manual_collection.status())
            return
        if path not in ("/api/deliveries", ARTICLES_API):
            self._json(HTTPStatus.NOT_FOUND, {"error": "地址不存在"})
            return

        params = parse_qs(query)
        keyword = params.get("q", [""])[0].strip()
        try:
            page = int(params.get("page", ["1"])[0])
            if page < 1 or len(keyword) > 200:
                raise ValueError
        except ValueError:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "页码须为正整数，关键词最多 200 字符"})
            return

        try:
            search = self.server.inbox.search_articles if path == ARTICLES_API else self.server.inbox.search
            result = search(keyword, page)
        except sqlite3.Error as error:
            self._storage_error(error)
            return
        self._json(HTTPStatus.OK, result)

    def _get_channels(self) -> None:
        try:
            from trendradar.channels import public_channels
            from .collection import read_channel_defaults

            _, default_lookback_days = read_channel_defaults(self.server.config)
            result = public_channels(self.server.channels, kinds=SITE_CHANNEL_KINDS, default_lookback_days=default_lookback_days)
        except (ImportError, OSError, ValueError):
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "无法读取渠道清单，请检查项目环境和渠道配置"})
            return
        self._json(HTTPStatus.OK, result)

    def do_POST(self) -> None:
        path = self.path.partition("?")[0]
        if not self._allowed_request(path):
            return
        if self._public_request() and path == "/login":
            self._submit_login()
            return
        if self._public_request() and path == "/logout":
            if self._allow_local_edit():
                self.server.login.close(self._session_token())
                self._redirect("/login", cookie=session_cookie(""))
            return
        if path == CHANNELS_API:
            self._change_channel("add")
            return
        if path == MANUAL_COLLECTION_API:
            self._start_collection()
            return
        if path == STOP_COLLECTION_API:
            self._stop_collection()
            return
        if path != "/webhook":
            self._json(HTTPStatus.NOT_FOUND, {"error": "地址不存在"})
            return
        self._receive_delivery()

    def do_PATCH(self) -> None:
        path = self.path.partition("?")[0]
        if not self._allowed_request(path):
            return
        if path == COLLECTION_API:
            self._collection_settings(update=True)
            return
        self._change_channel_by_id(path, "edit")

    def do_DELETE(self) -> None:
        path = self.path.partition("?")[0]
        if not self._allowed_request(path):
            return
        if path.startswith(SEARCH_TOPICS_API):
            topic_id = path.removeprefix(SEARCH_TOPICS_API)
            if not topic_id or "/" in topic_id:
                self._json(HTTPStatus.NOT_FOUND, {"error": "联网搜索主题不存在，请刷新设置"})
                return
            self._collection_settings(delete_topic_id=topic_id)
            return
        self._change_channel_by_id(path, "delete")

    def _change_channel_by_id(self, path: str, operation: str) -> None:
        prefix = CHANNELS_API + "/"
        if not path.startswith(prefix) or not (channel_id := path.removeprefix(prefix)) or "/" in channel_id:
            self._json(HTTPStatus.NOT_FOUND, {"error": "渠道不存在"})
            return
        self._change_channel(operation, channel_id)

    def _allow_local_edit(self) -> bool:
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "").lower()
        public = self._public_request()
        scheme = "https" if public else "http"
        if (origin or public) and origin != f"{scheme}://{host}":
            self._json(HTTPStatus.FORBIDDEN, {"error": "请在 TrendRadar 页面上执行此操作"})
            return False
        return True

    def _start_collection(self) -> None:
        if not self._allow_local_edit():
            return
        payload = self._read_json()
        if payload is None:
            return
        kind = payload.get("kind")
        target_id = payload.get("id", "")
        if kind not in ("all", "rss", "website", "search") or not isinstance(target_id, str) or (
            kind == "all" and target_id or kind != "all" and not target_id
        ):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "请选择全部任务或一个采集渠道"})
            return
        try:
            from trendradar.channels import public_channels
            from .collection import read_settings

            label = "全部任务"
            tasks = []
            if kind == "all":
                settings = read_settings(self.server.config)
                if settings["site_channels_enabled"]:
                    tasks.extend(
                        {"id": item["id"], "kind": item["kind"], "label": item["name"]}
                        for item in public_channels(self.server.channels, kinds=SITE_CHANNEL_KINDS)["items"]
                        if item["enabled"]
                    )
                if settings["search_enabled"]:
                    tasks.extend(
                        {"id": item["id"], "kind": "search", "label": item["name"]}
                        for item in settings["search_topics"] or []
                    )
            else:
                if kind == "search":
                    items = read_settings(self.server.config)["search_topics"] or []
                else:
                    items = public_channels(self.server.channels, kinds={kind})["items"]
                item = next((item for item in items if item["id"] == target_id), None)
                if item is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "采集任务不存在，请刷新清单"})
                    return
                label = item["name"]
                tasks.append({"id": target_id, "kind": kind, "label": label})
            status = self.server.manual_collection.start(self.server.server_port, kind, target_id, label, tasks=tasks)
        except (ImportError, OSError, ValueError) as error:
            self.log_error("手动采集无法启动：%s", type(error).__name__)
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "无法启动采集，请检查本地配置和运行环境"})
            return
        if status is None:
            self._json(HTTPStatus.CONFLICT, {"error": "该采集任务已在执行或与当前任务重叠"})
            return
        self._json(HTTPStatus.ACCEPTED, status)

    def _stop_collection(self) -> None:
        if not self._allow_local_edit():
            return
        payload = self._read_json()
        if payload is None:
            return
        job_id = payload.get("id")
        if not isinstance(job_id, str) or not job_id:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "请指定要停止的采集批次"})
            return
        try:
            status = self.server.manual_collection.stop(job_id)
        except OSError:
            self.log_error("无法向手动采集进程发送停止信号")
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "无法停止采集，请稍后重试"})
            return
        if status is None:
            self._json(HTTPStatus.CONFLICT, {"error": "该批次已经结束或已切换，请查看当前采集状态"})
            return
        self._json(HTTPStatus.ACCEPTED, status)

    def _collection_settings(self, update: bool = False, *, delete_topic_id: str | None = None) -> None:
        if (update or delete_topic_id is not None) and not self._allow_local_edit():
            return
        payload = None
        if update:
            payload = self._read_json()
            if payload is None:
                return
        try:
            import yaml
            from .collection import change_settings, delete_search_topic, read_settings
        except ImportError:
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "无法加载采集设置，请检查项目环境"})
            return
        try:
            if delete_topic_id is not None:
                delete_search_topic(self.server.config, delete_topic_id)
                result = {"deleted": True}
            elif payload is not None:
                change_settings(self.server.config, payload)
                result = {"saved": True}
            else:
                result = read_settings(self.server.config, work_dir=self.server.manual_collection.work_dir)
        except KeyError:
            self._json(HTTPStatus.NOT_FOUND, {"error": "联网搜索主题不存在，请刷新设置"})
            return
        except (OSError, yaml.YAMLError):
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "无法访问采集配置，请检查文件格式和权限"})
            return
        except ValueError as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return
        self._json(HTTPStatus.OK, result)

    def _change_channel(self, operation: str, channel_id: str = "") -> None:
        if not self._allow_local_edit():
            return
        payload = None
        if operation != "delete":
            payload = self._read_json()
            if payload is None:
                return
            if operation == "edit":
                if payload.keys() == {"frequency", "lookback_days"}:
                    operation = "timing"
                else:
                    operation = next((field for field in ("frequency", "max_visits", "lookback_days") if field in payload), "toggle")

        try:
            from trendradar.channels import CatalogError, ChannelConflict, change_channel
            from yaml import YAMLError
            from .collection import add_search_topic, read_channel_defaults
        except ImportError:
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "无法加载渠道配置，请检查项目环境"})
            return
        try:
            if operation == "add" and payload.get("kind") == "search":
                item = add_search_topic(self.server.config, payload)
            else:
                default_max_visits, default_lookback_days = read_channel_defaults(self.server.config)
                item = change_channel(
                    self.server.channels, operation, channel_id, payload, allowed_kinds=SITE_CHANNEL_KINDS,
                    default_max_visits=default_max_visits,
                    default_lookback_days=default_lookback_days,
                )
        except ChannelConflict as error:
            self._json(HTTPStatus.CONFLICT, {"error": str(error)})
            return
        except KeyError:
            self._json(HTTPStatus.NOT_FOUND, {"error": "渠道不存在"})
            return
        except (CatalogError, OSError, YAMLError) as error:
            self.log_error("渠道配置: %s", error)
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "无法保存渠道配置，请检查文件格式和写入权限"})
            return
        except ValueError as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return
        status = HTTPStatus.CREATED if operation == "add" else HTTPStatus.OK
        self._json(status, {"item": item})

    def _read_json(self) -> dict | None:
        if self.headers.get_content_type() != "application/json":
            self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "请求须为 application/json"})
            return None
        try:
            length = int(self.headers.get("Content-Length", ""))
            if length < 0:
                raise ValueError
        except ValueError:
            self._json(HTTPStatus.LENGTH_REQUIRED, {"error": "请求需要有效的 Content-Length"})
            return None
        if length > MAX_BODY_BYTES:
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "请求正文超过 2 MiB"})
            return None
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError
        except (ValueError, RecursionError):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "请求正文须为有效的 JSON 对象"})
            return None
        return payload

    def _receive_delivery(self) -> None:
        payload = self._read_json()
        if payload is None:
            return
        article = None
        try:
            if payload.get("type") == "article":
                from trendradar.utils.article import article_payload

                required = ("title", "url", "source", "method")
                optional = ("author", "summary", "content", "published_at")
                if any(not isinstance(payload.get(key), str) for key in required) or any(
                    not isinstance(payload.get(key, ""), str) for key in optional
                ):
                    raise ValueError
                article = article_payload(*(payload[key] for key in required), *(payload.get(key, "") for key in optional))
                if payload.get("content_truncated") is True and article.get("content"):
                    article["content_truncated"] = True
                title, url, method = article["title"], article["url"], article["method"]
                content = format_article_text(article)
            else:
                title, content, url = payload.get("title"), payload.get("content"), payload.get("url", "")
                method = payload.get("method", "")
            if not isinstance(title, str) or not isinstance(content, str) or not title.strip() or not content.strip():
                raise ValueError
            title.encode("utf-8")
            content.encode("utf-8")
            if not isinstance(url, str):
                raise ValueError
            url.encode("utf-8")
            if not isinstance(method, str) or (method and method not in ACQUISITION_METHODS):
                raise ValueError
        except ValueError:
            self._json(HTTPStatus.BAD_REQUEST, {
                "error": "报告须包含 title 和 content；文章须包含 title、url、source 和 method",
            })
            return

        try:
            delivery_id, accepted, duplicates = self.server.inbox.save(title, content, url, method, article=article)
        except sqlite3.Error as error:
            self._storage_error(error)
            return
        status = HTTPStatus.CREATED if delivery_id is not None else HTTPStatus.OK
        self._json(status, {"id": delivery_id, "accepted": accepted, "duplicates": duplicates})


def main() -> None:
    parser = argparse.ArgumentParser(description="TrendRadar 本地 Webhook 收件箱")
    parser.add_argument("--bind", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="本机端口（默认 8765）")
    parser.add_argument("--public-host", default="", help="可信 HTTPS 反向代理的域名")
    parser.add_argument("--password-file", type=Path, help="对外登录使用的 htpasswd 文件")
    parser.add_argument("--db", type=Path, default=article_db_path(), help="SQLite 文件路径")
    parser.add_argument("--channels", type=Path, default=DEFAULT_CHANNELS, help="渠道清单文件路径")
    parser.add_argument("--config", type=Path, help="主配置文件路径（默认沿用 CONFIG_PATH）")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口须为 1 至 65535")
    if args.public_host and not args.password_file:
        parser.error("指定 --public-host 时须同时指定 --password-file")

    with InboxServer(
        args.port, Inbox(args.db, args.channels), args.channels, args.config,
        bind=args.bind, public_host=args.public_host, password_file=args.password_file,
    ) as server:
        address = f"https://{args.public_host}" if args.public_host else f"http://{args.bind}:{args.port}"
        print(f"查询页面 {address}/", flush=True)
        print(f"SQLite 文件 {server.inbox.path}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
