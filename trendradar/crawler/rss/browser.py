"""Read public publisher pages in an isolated agent-browser session."""

import json
import os
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from trendradar.core.visit_budget import VisitLimitReached, check_visit, count_visit

from .website import discover_article_urls, extract_url_date, parse_article_with_reason


PAGE_SNAPSHOT = """JSON.stringify({
    url: location.href,
    title: document.title,
    status: performance.getEntriesByType('navigation')[0]?.responseStatus || 0,
    html: document.documentElement.outerHTML.slice(0, 8000000)
})"""

CHALLENGE_TITLE_LABELS = (
    "just a moment", "access denied", "verify you are human", "attention required",
    "captcha", "security check", "request blocked",
    "安全验证", "访问受限", "人机验证", "请求被拦截", "访问被拒绝", "请稍候", "验证码",
)
TRANSIENT_ERROR_MARKERS = (
    "err_network_changed", "err_connection_reset", "err_connection_closed",
    "err_timed_out", "err_name_not_resolved", "err_internet_disconnected",
    "浏览器命令超时",
)
LISTING_RETRY_DELAYS = (1, 2)


class BrowserError(ValueError):
    pass


class RestrictedPage(BrowserError):
    pass


def _normalize_host(host: str | None) -> str:
    return (host or "").rstrip(".").lower()


def _same_site_host(expected: str | None, actual: str | None) -> bool:
    left, right = _normalize_host(expected), _normalize_host(actual)
    if not left or not right:
        return False
    if left == right:
        return True
    return (left == f"www.{right}" and "." in right) or (right == f"www.{left}" and "." in left)


def _expand_allowed_hosts(hosts) -> str:
    expanded = set()
    for raw in hosts:
        host = _normalize_host(raw)
        if not host:
            continue
        expanded.add(host)
        if host.startswith("www.") and host.count(".") >= 2:
            expanded.add(host.removeprefix("www."))
        elif "." in host:
            expanded.add(f"www.{host}")
    return ",".join(sorted(expanded))


def _is_transient_error(error: BrowserError) -> bool:
    if isinstance(error, RestrictedPage):
        return False
    text = str(error).lower()
    return any(marker in text for marker in TRANSIENT_ERROR_MARKERS)


class AgentBrowser:
    def __init__(
        self, binary, executable="", timeout=12, interval=2, hosts=(),
        default_timezone="", skip_before_date=None,
    ):
        self.binary = os.path.expanduser(binary)
        self.executable = os.path.expanduser(executable)
        self.timeout = timeout
        self.interval = interval
        self.hosts = _expand_allowed_hosts(hosts)
        self.default_timezone = default_timezone
        self.skip_before_date = skip_before_date
        self.session = f"trendradar-{uuid4().hex[:12]}"
        self.last_navigation = {}
        self.started = False
        self.config = None
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("AGENT_BROWSER_")}
        self.env["AGENT_BROWSER_DEFAULT_TIMEOUT"] = str(timeout * 1000)

    def _run(self, *args):
        command = [self.binary, "--session", self.session, "--json", "--config", self.config]
        if self.executable:
            command.extend(("--executable-path", self.executable))
        if self.hosts:
            command.extend(("--allowed-domains", self.hosts))
        if args[0] in {"open", "click"}:
            count_visit()
        try:
            process = subprocess.run(
                [*command, *args], env=self.env, capture_output=True, text=True,
                timeout=self.timeout + 5,
            )
            output = json.loads(process.stdout)
        except FileNotFoundError as error:
            raise BrowserError("找不到 agent-browser，请检查可执行文件路径") from error
        except subprocess.TimeoutExpired as error:
            raise BrowserError(f"浏览器命令超时（{args[0]}）") from error
        except (UnicodeError, ValueError) as error:
            raise BrowserError(f"浏览器未返回有效响应（{args[0]}）") from error
        if not isinstance(output, dict):
            raise BrowserError(f"浏览器响应格式无效（{args[0]}）")
        if process.returncode or not output.get("success"):
            message = " ".join(str(output.get("error") or args[0]).split())
            raise BrowserError(message[:240])
        if "data" not in output:
            raise BrowserError(f"浏览器响应缺少数据（{args[0]}）")
        return output["data"]

    def _pace_navigation(self, host: str) -> None:
        check_visit()
        delay = self.last_navigation.get(host, 0) + self.interval - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.last_navigation[host] = time.monotonic()

    def _open_once(self, url: str, host: str):
        self._pace_navigation(host)
        self.started = True
        result = self._run("open", url)
        opened_url = result.get("url") if isinstance(result, dict) else None
        if not isinstance(opened_url, str) or not opened_url:
            raise BrowserError("浏览器未返回导航地址")
        opened_host = _normalize_host(urlsplit(opened_url).hostname)
        if not _same_site_host(host, opened_host):
            raise RestrictedPage("跳转至其他域名，请核对渠道入口")
        return opened_url

    def _page(self, url):
        return self._navigate(url, reader=self._snapshot)

    def _navigate(self, url, *, reader=None):
        if self.config is None:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".json", prefix="trendradar-browser-", delete=False) as config:
                config.write("{}")
                self.config = config.name
        host = _normalize_host(urlsplit(url).hostname)
        if not host:
            raise BrowserError("渠道地址缺少有效域名")
        for attempt in range(2):
            try:
                opened_url = self._open_once(url, host)
                return reader(_normalize_host(urlsplit(opened_url).hostname)) if reader else opened_url
            except BrowserError as error:
                if attempt == 1 or not _is_transient_error(error):
                    raise
                check_visit()
                time.sleep(1)

    def _snapshot(self, host):
        page = self._read_page(host, PAGE_SNAPSHOT, detect_challenge=True)
        if not isinstance(page.get("html"), str):
            raise BrowserError("无法读取渲染后的页面")
        return page["url"], page["html"]

    def _read_page(self, host: str, script: str, *, detect_challenge: bool = False) -> dict:
        try:
            payload = self._run("eval", script)
            raw = payload["result"] if isinstance(payload, dict) else None
            page = json.loads(raw)
            if not isinstance(page, dict):
                raise ValueError("snapshot")
            page_url = page["url"]
            if not isinstance(page_url, str):
                raise TypeError("snapshot")
            status = int(page.get("status") or 0)
        except (KeyError, TypeError, ValueError) as error:
            raise BrowserError("无法读取渲染后的页面") from error
        final = urlsplit(page_url)
        if final.scheme != "https" or not _same_site_host(host, final.hostname):
            raise RestrictedPage("跳转至其他站点，请核对渠道入口")
        raw_title = page.get("title")
        title = raw_title.lower() if isinstance(raw_title, str) else ""
        if status in {401, 403, 407, 429, 451} or (detect_challenge and any(label in title for label in CHALLENGE_TITLE_LABELS)):
            raise RestrictedPage(f"网站访问受限（HTTP {status}）" if status >= 400 else "网站要求完成验证")
        if status >= 400:
            raise BrowserError(f"HTTP {status}")
        return page

    def fetch(self, feed, *, window=None):
        listing, html = self._page(feed.url)
        title_pattern = "" if window else feed.listing_title_pattern
        urls = discover_article_urls(html, listing, feed.article_path, title_pattern)
        listing_host = _normalize_host(urlsplit(listing).hostname)
        # The site's navigation can be visible before an asynchronously loaded publication list.
        for delay in LISTING_RETRY_DELAYS:
            if urls and window is None:
                break
            time.sleep(delay)
            listing, html = self._snapshot(listing_host)
            urls = discover_article_urls(html, listing, feed.article_path, title_pattern) or urls
        if not urls:
            raise BrowserError("渲染后的发布列表没有匹配的文章链接")

        skipped_old = 0
        fresh_urls = urls
        if window is None and self.skip_before_date is not None:
            fresh_urls = []
            for url in urls:
                url_date = extract_url_date(url)
                if url_date is not None and url_date < self.skip_before_date:
                    skipped_old += 1
                    continue
                fresh_urls.append(url)
            if not fresh_urls and skipped_old:
                print(f"[Agent Browser] {feed.name}: 匹配 {len(urls)} 个链接，跳过 {skipped_old} 条旧日期链接（无新候选）")
                return []

        articles = []
        failures = 0
        failure_samples = []
        drop_reasons = Counter()
        parsed_count = 0
        visited = 0
        selected = fresh_urls if window else fresh_urls[:feed.max_items or 10]
        for url in selected:
            try:
                final, html = self._page(url)
            except VisitLimitReached:
                if not parsed_count:
                    raise
                break
            except RestrictedPage:
                if not articles:
                    raise
                print(f"[Agent Browser] {feed.name}: 有详情页受限，结束此渠道")
                break
            except BrowserError as error:
                failures += 1
                reason = str(error)
                if reason and reason not in failure_samples and len(failure_samples) < 2:
                    failure_samples.append(reason)
                continue
            visited += 1
            article, drop_reason = parse_article_with_reason(
                html, final, feed.article_timezone or self.default_timezone,
                feed.article_date_format, feed.summary_from_body, require_summary=window is None,
            )
            if article:
                parsed_count += 1
                if window and not window.includes(article.published_at, feed.article_timezone):
                    skipped_old += 1
                    continue
                articles.append(article)
                if window and feed.max_items > 0 and len(articles) >= feed.max_items:
                    break
            else:
                drop_reasons[drop_reason or "未知原因"] += 1

        parts = [f"匹配 {len(urls)} 个链接"]
        if skipped_old:
            parts.append(f"时效范围外 {skipped_old} 条" if window else f"跳过旧链接 {skipped_old} 条")
        parts.append(f"保留 {len(articles)} 条，读取 {visited} 个详情页")
        failure_note = f"（{'; '.join(failure_samples)}）" if failure_samples else ""
        parts.append(f"访问失败 {failures} 条{failure_note}")
        if drop_reasons:
            dropped = sum(drop_reasons.values())
            summary = ", ".join(f"{reason}×{count}" for reason, count in drop_reasons.most_common(3))
            parts.append(f"解析丢弃 {dropped} 条（{summary}）")
        print(f"[Agent Browser] {feed.name}: " + "，".join(parts))

        if not parsed_count:
            details = []
            if failure_samples:
                details.append("访问: " + "; ".join(failure_samples))
            if drop_reasons:
                details.append("解析: " + ", ".join(f"{reason}×{count}" for reason, count in drop_reasons.most_common(3)))
            suffix = f"（{'；'.join(details)}）" if details else ""
            raise BrowserError(f"详情访问失败，或详情缺少标题、发布日期、摘要{suffix}")
        return articles

    def close(self):
        try:
            if self.started:
                self._run("close")
        except BrowserError as error:
            print(f"[Agent Browser] 关闭会话失败: {error}")
        finally:
            if self.config:
                Path(self.config).unlink(missing_ok=True)
                self.config = None
            self.started = False
            self.last_navigation.clear()
