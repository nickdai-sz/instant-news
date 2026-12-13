"""Read public publisher pages in an isolated agent-browser session."""

import json
import os
import re
import subprocess
import tempfile
import time
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from trendradar.core.collection_progress import report_task
from trendradar.core.visit_budget import VisitLimitReached, check_visit, count_visit

from .archive_view import LISTING_SNAPSHOT
from .listing_window import ListingCoverage, publication_position
from .parser import ParsedRSSItem
from .website import _parse_date_candidate, discover_article_urls, extract_url_date, parse_article_with_reason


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
PAGINATION_REGION = re.compile(r"\b(?:pagination|paginator|pager|paging|page[-_](?:div|nav|links|number))\b", re.I)
CURRENT_PAGE_CLASS = re.compile(r"(?:^|\s)(?:active|current|cur)(?:$|\s)", re.I)
PAGE_SUBMIT_LABELS = {"go", "confirm", "确定", "確認", "确认", "跳转", "跳轉"}
NEXT_LABELS = {
    "next", "next page", "load more", "show more articles", "下一页", "下一頁", "下页", "下頁", "加载更多", "載入更多",
}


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


def _public_address(url: str):
    try:
        target = urlsplit(url)
        _ = target.port
    except ValueError:
        return None
    if target.scheme in {"https", "http"} and target.hostname and target.username is None:
        return target
    return None


def _on_site(url: str, origin) -> bool:
    target = _public_address(url)
    return bool(target and target.scheme == "https" and _same_site_host(target.hostname, origin.hostname)
                and (target.port or 443) == (origin.port or 443))


def _visible_control(entries, identifier, *, input_control=False):
    entry = entries.get(identifier) if type(identifier) is int else None
    if entry is None or not entry["enabled"] or (entry["kind"] == "input") != input_control:
        raise BrowserError("LLM 选择了不可用的分页控件")
    return entry


def _page_number(entries, identifier, *controls) -> int:
    current = entries.get(identifier) if type(identifier) is int else None
    if current and current["label"].isdecimal():
        group = set(current["group"]).intersection(*(control["group"] for control in controls))
        if group:
            return int(current["label"]) + 1
    raise BrowserError("LLM 无法从同一分页区域确认当前页码")


def _jump_action(page, entries, action):
    entry = _visible_control(entries, action["input"], input_control=True)
    submit = _visible_control(entries, action["submit"])
    current = action["current"]
    number = _page_number(entries, current, entry, submit)
    if "target" in action:
        target = _visible_control(entries, action["target"])
        if not target["label"].isdecimal() or int(target["label"]) != _page_number(entries, current, entry, submit, target):
            raise BrowserError("LLM 未引用有效的下一页页码")
        return entry, submit, number

    limit = action["limit"]
    if not isinstance(limit, dict) or type(limit.get("group")) is not int or type(limit.get("total")) is not int:
        raise BrowserError("LLM 未引用有效的总页数")
    group = next((group for group in page.get("groups", []) if group["id"] == limit["group"]), {})
    shared = set(entry["group"]).intersection(submit["group"], entries[current]["group"])
    quote = limit.get("text")
    if limit["group"] not in shared or not isinstance(quote, str) or quote not in group.get("text", ""):
        raise BrowserError("LLM 引用的总页数无法在分页区域中核对")
    digits = re.findall(r"\d+", unicodedata.normalize("NFKC", quote))
    if len(digits) != 1 or int(digits[0]) != limit["total"] or number - 1 > limit["total"]:
        raise BrowserError("LLM 返回了不一致的分页总数")
    return (entry, submit, number) if number <= limit["total"] else None


def _pagination(page, action, explicit_next: bool):
    entries = {entry["id"]: entry for entry in page["entries"]}
    if explicit_next:
        return next(((entry,) for entry in entries.values() if entry["selected"] and entry["enabled"]), None)
    if action is None:
        return None
    if not isinstance(action, dict):
        raise BrowserError("LLM 返回了无效的分页动作")
    if action == {"uncertain": True}:
        raise BrowserError("LLM 未能确定如何继续翻页")
    if action.keys() in ({"control"}, {"control", "current"}):
        control = _visible_control(entries, action["control"])
        if control["label"].isdecimal() and int(control["label"]) != _page_number(entries, action.get("current"), control):
            raise BrowserError("LLM 选择的页码并非紧接当前页")
        return (control,)
    if action.keys() in ({"input", "submit", "current", "limit"}, {"input", "submit", "current", "target"}):
        return _jump_action(page, entries, action)
    raise BrowserError("LLM 返回了无效的分页动作")


def _advance(browser, origin, page_url, action):
    if len(action) == 3:
        entry, submit, number = action
        browser._pace_navigation(origin.hostname)
        browser._run("fill", entry["selector"], str(number))
        browser._run("click", submit["selector"])
        return
    control, = action
    href = control["href"]
    target = _public_address(href)
    if target and target._replace(fragment="") != urlsplit(page_url)._replace(fragment=""):
        if not _on_site(href, origin):
            raise BrowserError("分页指向站点之外")
        browser._navigate(href)
        return
    if not control["selector"] or (href and not target and not href.startswith("javascript:")):
        raise BrowserError("分页控件不可直接访问")
    browser._pace_navigation(origin.hostname)
    browser._run("click", control["selector"])


def _standard_next_page(page):
    """Return a deterministic action and whether actionable paging evidence remains ambiguous."""
    entries = page.get("entries", [])
    groups = {group["id"] for group in page.get("groups", []) if PAGINATION_REGION.search(group["markup"])}
    available = [entry for entry in entries if entry["enabled"] and entry["kind"] == "element"]
    links = [entry for entry in available if "next" in entry["rel"].casefold().split()]
    if links:
        # A head link and a visible control can lead to the same next page.
        by_target = {entry["href"] or entry["selector"]: entry for entry in links}
        if len(by_target) == 1:
            return (next(iter(by_target.values())),), False
        return None, True

    def label(entry):
        return unicodedata.normalize("NFKC", entry["label"]).casefold().strip(" ‹›«»←→<>")

    labelled = [entry for entry in available if label(entry) in NEXT_LABELS]
    linked = [entry for entry in labelled if _public_address(entry["href"])]
    if len(linked) == 1:
        return (linked[0],), False

    # A numeric target and the current marker must belong to the same pager.
    current = [
        entry for entry in entries if entry["label"].isdecimal()
        and (entry["current"] in {"page", "true"}
             or (groups.intersection(entry["group"]) and CURRENT_PAGE_CLASS.search(entry["markup"])))
    ]
    for marker in current:
        pager = groups.intersection(marker["group"]) or set(marker["group"])
        following = [
            entry for entry in available if entry["label"].isdecimal()
            and int(entry["label"]) == int(marker["label"]) + 1
            and pager.intersection(entry["group"])
        ]
        if len(following) > 1:
            return None, True
        if not following:
            continue
        target, = following
        if _public_address(target["href"]):
            return (target,), False

        # Some AJAX pagers expose links that share a placeholder href. Prefer a
        # confirmed next page number and its visible input/submit controls.
        forms = [
            entry for entry in entries if entry["enabled"] and entry["kind"] == "input"
            and pager.intersection(entry["group"], target["group"])
        ]
        submits = [
            entry for entry in available if label(entry) in PAGE_SUBMIT_LABELS
            and pager.intersection(entry["group"], target["group"])
        ]
        if len(forms) == len(submits) == 1:
            return _pagination(page, {
                "input": forms[0]["id"], "submit": submits[0]["id"],
                "current": marker["id"], "target": target["id"],
            }, False), False
        if len(labelled) <= 1:
            return (labelled[0] if labelled else target,), False
    if len(labelled) == 1:
        return (labelled[0],), False
    if len(labelled) > 1:
        return None, True
    disabled_next = any(
        (label(entry) in NEXT_LABELS or "next" in entry["rel"].casefold().split())
        and not entry["enabled"] for entry in entries
    )
    return None, bool(groups and not disabled_next and available)


class AgentBrowser:
    def __init__(
        self, binary, executable="", timeout=12, interval=2, hosts=(),
        default_timezone="", skip_before_date=None, pagination_decider=None,
    ):
        self.binary = os.path.expanduser(binary)
        self.executable = os.path.expanduser(executable)
        self.timeout = timeout
        self.interval = interval
        self.hosts = _expand_allowed_hosts(hosts)
        self.default_timezone = default_timezone
        self.skip_before_date = skip_before_date
        self.pagination_decider = pagination_decider
        self.listing_error = None
        self.listing_pages = 0
        self.listing_links = 0
        self.listing_exhausted = False
        self.listing_stop_reason = ""
        self._listing_options = ("", "", "", "")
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

    def _listing_snapshot(self, host):
        arguments = ", ".join(json.dumps(value) for value in self._listing_options)
        script = f"({LISTING_SNAPSHOT})({arguments})"
        page = self._read_page(host, script, detect_challenge=True)
        if page.get("article_scope_error"):
            raise BrowserError("发布列表选择器无效")
        if not isinstance(page.get("html"), str):
            raise BrowserError("无法读取渲染后的发布列表")
        return page

    def _listing_page(self, url):
        return self._navigate(url, reader=self._listing_snapshot)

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

    def _listing_urls(self, feed, window, budget):
        page = self._listing_page(feed.url)
        origin = urlsplit(page["url"])
        title_pattern = "" if window else feed.listing_title_pattern
        urls = {}
        pages_read = 0
        while True:
            try:
                for attempt in range(len(LISTING_RETRY_DELAYS) + 1):
                    if not _on_site(page["url"], origin):
                        raise RestrictedPage("翻页后跳转至其他站点")
                    found = discover_article_urls(page["html"], page["url"], feed.article_path, title_pattern)
                    fresh = any(url not in urls for url in found)
                    if fresh and (urls or window is None):
                        break
                    if attempt < len(LISTING_RETRY_DELAYS):
                        time.sleep(LISTING_RETRY_DELAYS[attempt])
                        page = self._listing_snapshot(origin.hostname)
                if not fresh:
                    raise BrowserError("翻页后未发现新文章链接" if urls else "渲染后的发布列表没有匹配的文章链接")

                urls.update(dict.fromkeys(found))
                pages_read += 1
                report_task("website", feed.id, feed.name, "running", phase="listing", pages=pages_read)
                if window is None and len(urls) >= (feed.max_items or 10):
                    break
                action, ambiguous = _standard_next_page(page)
                if ambiguous:
                    if self.pagination_decider is None:
                        raise BrowserError("未能确认列表的下一页控件")
                    decision = self.pagination_decider(page)
                    action = _pagination(page, decision, False)
                    if action is None:
                        break
                if action is None:
                    break
                # Preserve enough visits to read the article links we already found.
                if budget is not None and budget.limit - budget.count <= len(urls):
                    budget.stopped = True
                    self.listing_error = "剩余访问额度用于已发现的详情页，列表未读完"
                    break
                _advance(self, origin, page["url"], action)
                page = self._listing_snapshot(origin.hostname)
            except (BrowserError, VisitLimitReached) as error:
                if not urls:
                    raise
                self.listing_error = str(error)
                break
        return list(urls), pages_read

    def _page_records(self, page, origin, feed):
        rows = {}
        article_path = re.compile(feed.article_path) if feed.article_path else None
        for record in page.get("articles", ()):
            url = record["url"]
            if not _on_site(url, origin) or (article_path and not article_path.fullmatch(urlsplit(url).path)):
                continue
            if urlsplit(url)._replace(fragment="") == urlsplit(page["url"])._replace(fragment=""):
                continue
            title = record["title"].strip()
            if not title:
                continue
            rows.setdefault(url, (title, record.get("published", ""), bool(record.get("pinned"))))
        scoped = bool(page.get("articles_scoped"))
        if not scoped and not feed.listing_item_selector:
            in_scope = {entry["href"] for entry in page.get("entries", ()) if entry.get("in_scope")}
            for url in discover_article_urls(page["html"], page["url"], feed.article_path, feed.listing_title_pattern):
                if not feed.listing_scope_selector or url in in_scope:
                    rows.setdefault(url, ("", "", False))
        return rows, scoped

    def _next_listing_action(self, page, feed):
        if feed.next_page_selector:
            return _pagination(page, None, True)
        action, ambiguous = _standard_next_page(page)
        if ambiguous:
            if self.pagination_decider is None:
                raise BrowserError("未能确认列表的下一页控件")
            action = _pagination(page, self.pagination_decider(page), False)
        return action

    def _new_detail_browser(self, origin):
        # A detail visit must not replace the current AJAX listing page.
        detail_browser = AgentBrowser(
            self.binary, executable=self.executable, timeout=self.timeout, interval=self.interval,
            hosts=(origin.hostname,), default_timezone=self.default_timezone,
        )
        detail_browser.last_navigation = self.last_navigation
        return detail_browser

    def _detail_article(self, detail_browser, origin, url, feed, source_zone):
        final, html = detail_browser._page(url)
        if not _on_site(final, origin):
            raise RestrictedPage("文章详情跳转至其他站点")
        article, _ = parse_article_with_reason(
            html, final, source_zone, feed.article_date_format, feed.summary_from_body,
            require_summary=False, explicit_publication_only=True,
        )
        return article

    def _fetch_window(self, feed, window):
        page = self._listing_page(feed.url)
        origin = urlsplit(page["url"])
        source_zone = feed.article_timezone or self.default_timezone
        coverage = ListingCoverage(window, source_zone, feed.listing_newest_first)
        seen = {}
        articles = {}
        unresolved = set()
        details_read = 0
        limit = max(feed.max_items, 0)
        detail_browser = None

        try:
            while True:
                try:
                    for attempt in range(len(LISTING_RETRY_DELAYS) + 1):
                        if not _on_site(page["url"], origin):
                            raise RestrictedPage("翻页后跳转至其他站点")
                        rows, scoped = self._page_records(page, origin, feed)
                        fresh = any(url not in seen for url in rows)
                        if fresh and (scoped or self.listing_pages):
                            break
                        if attempt < len(LISTING_RETRY_DELAYS):
                            time.sleep(LISTING_RETRY_DELAYS[attempt])
                            page = self._listing_snapshot(origin.hostname)
                    if not fresh:
                        reason = "翻页后未发现新文章链接" if self.listing_pages else "渲染后的发布列表没有匹配的文章链接"
                        raise BrowserError(reason)

                    self.listing_pages += 1
                    report_task(
                        "website", feed.id, feed.name, "running", phase="listing",
                        pages=self.listing_pages, detail_pages=details_read, items=len(articles),
                    )
                    # A publisher may declare the order either in channel configuration or in the listing markup.
                    if not scoped:
                        coverage = ListingCoverage(window, source_zone, False)
                    elif self.listing_pages == 1 and page.get("publication_descending"):
                        coverage = ListingCoverage(window, source_zone, True)
                    page_dates = []
                    for url, (title, raw_date, pinned) in rows.items():
                        date = _parse_date_candidate(raw_date, source_zone, feed.article_date_format) or ""
                        position = publication_position(date, window, source_zone)
                        if url in seen:
                            if url not in unresolved or position == "uncertain":
                                page_dates.append((seen[url] or date, pinned))
                                continue
                            unresolved.discard(url)
                        detail = None
                        if position == "uncertain" or (position == "inside" and feed.summary_from_body):
                            if detail_browser is None:
                                detail_browser = self._new_detail_browser(origin)
                            report_task(
                                "website", feed.id, feed.name, "running", phase="detail",
                                detail_pages=details_read, items=len(articles),
                            )
                            details_read += 1
                            try:
                                detail = self._detail_article(detail_browser, origin, url, feed, source_zone)
                            except BrowserError:
                                detail = None
                            if position == "uncertain" and detail and detail.published_at:
                                date = detail.published_at
                                position = publication_position(date, window, source_zone)
                        seen[url] = date
                        self.listing_links = len(seen)
                        page_dates.append((date, pinned))
                        if position == "uncertain":
                            unresolved.add(url)
                        elif position == "inside":
                            if detail:
                                detail.published_at = date
                                articles.setdefault(detail.url, detail)
                            elif title:
                                articles.setdefault(url, ParsedRSSItem(title, url, date, guid=url))

                    print(f"[Agent Browser] {feed.name}: 已读第 {self.listing_pages} 页，时间范围内 {len(articles)} 条，回查详情 {details_read} 条")
                    report_task(
                        "website", feed.id, feed.name, "running", phase="listing",
                        detail_pages=details_read, items=len(articles),
                    )
                    if scoped and coverage.covers_start(page_dates):
                        self.listing_stop_reason = "window_covered"
                        break
                    action = self._next_listing_action(page, feed)
                    if action is None:
                        self.listing_exhausted = True
                        self.listing_stop_reason = "listing_exhausted"
                        break
                    if limit and len(articles) >= limit:
                        self.listing_stop_reason = "item_limit"
                        self.listing_error = "达到条数上限，尚未确认已覆盖时间范围"
                        break
                    _advance(self, origin, page["url"], action)
                    page = self._listing_snapshot(origin.hostname)
                except VisitLimitReached as error:
                    self.listing_stop_reason = "visit_limit"
                    self.listing_error = str(error)
                    break
                except BrowserError as error:
                    if not self.listing_pages:
                        raise
                    self.listing_stop_reason = "listing_error"
                    self.listing_error = str(error)
                    break
        finally:
            if detail_browser is not None and detail_browser is not self:
                detail_browser.last_navigation = {}
                detail_browser.close()

        if unresolved:
            warning = f"{len(unresolved)} 条记录的公开发布时间无法核实"
            self.listing_error = f"{self.listing_error}，{warning}" if self.listing_error else warning
        if limit and len(articles) > limit:
            self.listing_stop_reason = "item_limit"
            self.listing_error = self.listing_error or "条数上限截断了时间范围内的结果"
        if self.listing_error:
            print(f"[Agent Browser] {feed.name}: {self.listing_error}")
        return list(articles.values())[:limit or None]

    def fetch(self, feed, *, window=None, budget=None):
        self.listing_error = None
        self.listing_pages = self.listing_links = 0
        self.listing_exhausted = False
        self.listing_stop_reason = ""
        self._listing_options = (
            feed.listing_item_selector, feed.listing_date_selector, feed.listing_scope_selector, feed.next_page_selector,
        )
        if window is not None:
            return self._fetch_window(feed, window)
        urls, pages_read = self._listing_urls(feed, window, budget)
        if self.listing_error:
            print(f"[Agent Browser] {feed.name}: {self.listing_error}")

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
            report_task(
                "website", feed.id, feed.name, "running", phase="detail",
                detail_pages=visited, items=len(articles),
            )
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

        parts = [f"读取 {pages_read} 个列表页", f"匹配 {len(urls)} 个链接"]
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
        report_task("website", feed.id, feed.name, "running", phase="filtering", detail_pages=visited)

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
