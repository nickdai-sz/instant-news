"""Export a date range from a website's public article listing."""

import json
import re
import time
import unicodedata
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from trendradar.core.visit_budget import VisitBudget, VisitLimitReached

from .archive_llm import choose_articles, choose_detail, choose_next
from .archive_view import DETAIL_VIEW, LISTING_VIEW, READ_NODES
from .browser import AgentBrowser, BrowserError, RestrictedPage, _same_site_host
from .website import _parse_date_candidate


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


def _read_site(browser, origin, script):
    page = browser._read_page(origin.hostname, script)
    if not _on_site(page["url"], origin):
        raise RestrictedPage("跳转至其他站点，请核对渠道入口")
    return page


def _wait_for_listing(browser, origin, script, article_path, previous=None, *, unchanged="翻页后列表未更新"):
    deadline = time.monotonic() + browser.timeout
    problem = "发布列表没有可读取的公开文章链接"
    while True:
        try:
            page = _read_site(browser, origin, script)
            entries = page["entries"]
            links = {
                entry["id"]: entry["href"] for entry in entries
                if entry["in_scope"] and entry["href"] != page["url"] and _on_site(entry["href"], origin)
                and (not article_path or article_path.fullmatch(urlsplit(entry["href"]).path))
            }
            if links and (previous is None or set(links.values()) - previous):
                return page, links
            if page.get("scope_found") is False:
                problem = "未找到可见的发布列表区域"
            elif previous is not None:
                problem = unchanged
        except RestrictedPage:
            raise
        except BrowserError as error:
            problem = str(error)
        if time.monotonic() >= deadline:
            raise BrowserError(problem)
        time.sleep(0.4)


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


def _in_window(value: str, start: date, now: datetime) -> bool:
    if len(value) == 10:
        return start <= date.fromisoformat(value) <= now.date()
    published = datetime.fromisoformat(value)
    if published.tzinfo is None:
        published = published.replace(tzinfo=now.tzinfo)
    return start <= published.astimezone(now.tzinfo).date() and published <= now


def _publication(choice, fields, article_zone, date_format):
    if choice is None:
        raise BrowserError("页面未确认原始发布时间")
    field = fields[choice["id"]]
    evidence = " ".join(choice["text"].split())
    source = " ".join(field.get("value", field["text"]).split())
    if not evidence or evidence not in source:
        raise BrowserError("LLM 引用的发布时间无法在原文中核对")
    published = _parse_date_candidate(evidence, article_zone, date_format)
    if published:
        return published
    published = _parse_date_candidate(choice["iso"], article_zone)
    if not published or published[:4] not in unicodedata.normalize("NFKC", evidence):
        raise BrowserError("原文发布时间无法转为有效的日期")
    return published


def _read_fields(browser, fields):
    nodes = [field["selector"] for field in fields if field["kind"] == "node"]
    try:
        values = json.loads(browser._run("eval", f"({READ_NODES})({json.dumps(nodes)})")["result"]) if nodes else []
        if not isinstance(values, list) or len(values) != len(nodes) or any(value is not None and not isinstance(value, str) for value in values):
            raise ValueError("fields")
    except (KeyError, TypeError, ValueError) as error:
        raise BrowserError("无法读取 LLM 选中的原文节点") from error
    visible = dict(zip(nodes, values))
    return {
        field["id"]: (visible.get(field.get("selector")) or field.get("value", "")).strip()
        for field in fields
    }


def _collect_detail(browser, client, origin, url, confirmed, script, article_zone, date_format, start, observed):
    browser._navigate(url)
    page = _read_site(browser, origin, script)
    fields = {field["id"]: field for field in page["fields"]}
    choice = choose_detail(client, page["url"], page["fields"])
    if choice is None:
        if confirmed:
            raise BrowserError("列表和详情判断不一致，未能确认该链接是否为文章")
        return None
    published_at = _publication(choice.get("published"), fields, article_zone, date_format)
    if not _in_window(published_at, start, observed):
        return None
    body = [fields[identifier] for identifier in sorted(choice["body"])]
    selectors = {field["selector"] for field in body}
    body = [field for field in body if not any(field["selector"].startswith(selector + " > ") for selector in selectors)]
    title_id, author_id = choice.get("title"), choice.get("author")
    selected = [fields[identifier] for identifier in (title_id, author_id) if identifier is not None] + body
    values = _read_fields(browser, selected)
    if not values.get(title_id):
        raise BrowserError("未取得原文标题")
    if any(not values[field["id"]] for field in body):
        raise BrowserError("无法读取 LLM 选中的完整原文节点")
    record = {
        "title": values[title_id], "published_at": published_at, "url": page["url"],
        "content": "\n\n".join(values[field["id"]] for field in body if values[field["id"]]),
    }
    if author := values.get(author_id):
        record["author"] = author
    if attachments := [
        {"title": fields[identifier]["label"] or fields[identifier]["text"], "url": fields[identifier]["href"]}
        for identifier in choice["attachments"] if _public_address(fields[identifier]["href"])
    ]:
        record["attachments"] = attachments
    return record


def collect_archive(
    browser: AgentBrowser, listing_url: str, days: int, timezone: str = "Asia/Shanghai", *, client,
    article_path: str = "", listing_selector: str = "", next_selector: str = "",
    published_selector: str = "", content_selector: str = "", article_date_format: str = "",
    article_timezone: str = "", now: datetime | None = None, budget: VisitBudget | None = None,
) -> dict:
    origin = _public_address(listing_url)
    if not origin or origin.scheme != "https":
        raise ValueError("发布列表须使用 HTTPS 地址")
    zone = ZoneInfo(timezone)
    article_zone = ZoneInfo(article_timezone) if article_timezone else zone
    observed = now.astimezone(zone) if now else datetime.now(zone)
    if not 1 <= days <= observed.date().toordinal():
        raise ValueError("日期范围须为正整数天数，且起始日期有效")
    try:
        path_rule = re.compile(article_path) if article_path else None
    except re.error as error:
        raise ValueError(f"文章路径规则无效：{error}") from error
    start = observed.date() - timedelta(days=days - 1)
    listing_script = f"({LISTING_VIEW})({json.dumps(listing_selector)}, {json.dumps(next_selector)})"
    detail_script = f"({DETAIL_VIEW})({json.dumps(published_selector)}, {json.dumps(content_selector)})"
    urls: dict[str, bool] = {}
    seen_pages = set()
    errors = []
    articles = []
    listing_exhausted = False
    current_url = listing_url

    try:
        try:
            browser._navigate(listing_url)
            previous = None
            while True:
                first_snapshot = previous is None
                page, links = _wait_for_listing(
                    browser, origin, listing_script, path_rule, previous,
                    unchanged="等待列表加载后仍未识别出文章链接" if not seen_pages else "翻页后列表未更新",
                )
                current_url = page["url"]
                previous = frozenset(links.values())
                if previous in seen_pages:
                    raise BrowserError("翻页返回了已经读取的列表")
                seen_pages.add(previous)
                selected, confirmed = choose_articles(client, page, set(links))
                for identifier, url in links.items():
                    if identifier in selected:
                        urls[url] = urls.get(url, False) or identifier in confirmed
                decision = choose_next(client, page) if not next_selector else None
                action = _pagination(page, decision, bool(next_selector))
                if action is None:
                    if not urls:
                        if first_snapshot:
                            seen_pages.remove(previous)
                            continue
                        raise BrowserError("LLM 未在发布列表中识别出文章链接")
                    listing_exhausted = True
                    break
                if budget is not None and urls and budget.limit - budget.count <= len(urls):
                    budget.stopped = True
                    errors.append({"stage": "listing", "url": current_url, "reason": "本次访问额度优先用于已识别的文章，停止翻页"})
                    break
                _advance(browser, origin, current_url, action)
        except (BrowserError, VisitLimitReached) as error:
            errors.append({"stage": "listing", "url": current_url, "reason": str(error)})

        for url, confirmed in urls.items():
            try:
                record = _collect_detail(browser, client, origin, url, confirmed, detail_script, article_zone.key,
                                         article_date_format, start, observed)
                if record is not None:
                    articles.append(record)
                    if not record["content"]:
                        raise BrowserError("未取得网页正文")
            except VisitLimitReached as error:
                errors.append({"stage": "article", "url": url, "reason": str(error)})
                break
            except BrowserError as error:
                errors.append({"stage": "article", "url": url, "reason": str(error)})
    finally:
        browser.close()

    return {
        "listing_url": listing_url, "timezone": timezone, "start_date": start.isoformat(),
        "end_date": observed.date().isoformat(), "pages_scanned": len(seen_pages), "links_found": len(urls),
        "listing_exhausted": listing_exhausted, "complete": listing_exhausted and not errors,
        "articles": articles, "errors": errors,
    }
