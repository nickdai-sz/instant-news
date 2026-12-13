"""Choose, validate and execute pagination on a rendered listing."""

import re
import unicodedata
from urllib.parse import urlsplit

from .browser_policy import BrowserError, _on_site, _public_address


PAGINATION_REGION = re.compile(r"\b(?:pagination|paginator|pager|paging|page[-_](?:div|nav|links|number))\b", re.I)
CURRENT_PAGE_CLASS = re.compile(r"(?:^|\s)(?:active|current|cur)(?:$|\s)", re.I)
NEXT_CONTROL_CLASS = re.compile(r"(?:^|\s)next(?:[-_](?:page|button|btn))?(?:$|\s)", re.I)
DISABLED_CONTROL_CLASS = re.compile(r"(?:^|\s)(?:disabled|is-disabled)(?:$|\s)", re.I)
PAGE_SUBMIT_LABELS = {"go", "confirm", "确定", "確認", "确认", "跳转", "跳轉"}
NEXT_LABELS = {
    "next", "next page", "load more", "show more articles", "下一页", "下一頁", "下页", "下頁", "加载更多", "載入更多",
}
LAST_PAGE_LABELS = {"last page", "最后一页", "最後一頁", "末页", "末頁"}
TOTAL_PAGES = re.compile(r"\b(\d+)\s+pages?\b|(?:共|总计|總計)\s*(\d+)\s*[页頁]", re.I)
PAGE_OF_TOTAL = re.compile(r"\bpage\s+(\d+)\s+of\s+(\d+)\b|第\s*(\d+)\s*/\s*(\d+)\s*[页頁]", re.I)


def _control_label(entry):
    return unicodedata.normalize("NFKC", entry["label"]).casefold().strip(" ‹›«»←→<>")


def _pagination_groups(page):
    return {group["id"] for group in page.get("groups", []) if PAGINATION_REGION.search(group["markup"])}


def _current_page(entry, groups):
    return entry["current"] in {"page", "true"} or (
        groups.intersection(entry["group"]) and CURRENT_PAGE_CLASS.search(entry["markup"])
    )


def _is_enabled(entry):
    return entry["enabled"] and not DISABLED_CONTROL_CLASS.search(entry.get("markup", ""))


def _is_forward_control(entry, groups):
    label = _control_label(entry)
    return label in NEXT_LABELS or (
        not label and groups.intersection(entry["group"]) and NEXT_CONTROL_CLASS.search(entry["markup"])
    )


def _visible_control(entries, identifier, *, input_control=False):
    entry = entries.get(identifier) if type(identifier) is int else None
    if entry is None or not _is_enabled(entry) or (entry["kind"] == "input") != input_control:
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
        return next(((entry,) for entry in entries.values() if entry["selected"] and _is_enabled(entry)), None)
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
        browser._run("scrollintoview", entry["selector"])
        browser._run("fill", entry["selector"], str(number))
        browser._run("scrollintoview", submit["selector"])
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
    browser._run("scrollintoview", control["selector"])
    browser._run("click", control["selector"])


def _standard_next_page(page):
    """Return a deterministic action and whether actionable paging evidence remains ambiguous."""
    entries = page.get("entries", [])
    groups = _pagination_groups(page)
    available = [entry for entry in entries if _is_enabled(entry) and entry["kind"] == "element"]
    links = [entry for entry in available if "next" in entry["rel"].casefold().split()]
    if links:
        # A head link and a visible control can lead to the same next page.
        by_target = {entry["href"] or entry["selector"]: entry for entry in links}
        if len(by_target) == 1:
            return (next(iter(by_target.values())),), False
        return None, True

    labelled = [entry for entry in available if _is_forward_control(entry, groups)]
    linked = [entry for entry in labelled if _public_address(entry["href"])]
    if len(linked) == 1:
        return (linked[0],), False

    # A numeric target and the current marker must belong to the same pager.
    current = [
        entry for entry in entries if entry["label"].isdecimal()
        and _current_page(entry, groups)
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
            entry for entry in entries if _is_enabled(entry) and entry["kind"] == "input"
            and pager.intersection(entry["group"], target["group"])
        ]
        submits = [
            entry for entry in available if _control_label(entry) in PAGE_SUBMIT_LABELS
            and pager.intersection(entry["group"], target["group"])
        ]
        if len(forms) == len(submits) == 1:
            return _pagination(page, {
                "input": forms[0]["id"], "submit": submits[0]["id"],
                "current": marker["id"], "target": target["id"],
            }, False), False
        if len(labelled) <= 1:
            next_control = labelled[0] if labelled and pager.intersection(labelled[0]["group"]) else target
            return (next_control,), False
    if len(labelled) == 1:
        return (labelled[0],), False
    if len(labelled) > 1:
        return None, True
    disabled_next = any(
        (_is_forward_control(entry, groups) or "next" in entry["rel"].casefold().split())
        and not _is_enabled(entry) for entry in entries
    )
    return None, bool(groups and not disabled_next and available)


def pagination_end_confirmed(page):
    """Require positive evidence that the current list has reached its final page."""
    entries = page.get("entries", [])
    groups = _pagination_groups(page)
    forward_controls = [
        entry for entry in entries
        if "next" in entry["rel"].casefold().split() or (
            groups.intersection(entry["group"]) and _is_forward_control(entry, groups)
        )
    ]
    enabled_forward = [entry for entry in forward_controls if _is_enabled(entry)]
    current_url = urlsplit(page.get("url", ""))._replace(fragment="")
    if any((target := _public_address(entry["href"])) and target._replace(fragment="") != current_url
           for entry in enabled_forward):
        return False

    labels = {group["id"]: group.get("text", "") for group in page.get("groups", [])}
    last_page = False
    for entry in entries:
        if not _current_page(entry, groups):
            continue
        label = _control_label(entry)
        if label in LAST_PAGE_LABELS:
            last_page = True
        if not label.isdecimal():
            continue
        number = int(label)
        pager = groups.intersection(entry["group"]) or set(entry["group"])
        if any(_is_enabled(other) and other["kind"] == "element" and other["label"].isdecimal()
               and int(other["label"]) > number
               and pager.intersection(other["group"]) for other in entries):
            return False
        for identifier in pager:
            context = unicodedata.normalize("NFKC", labels.get(identifier, ""))
            totals = {int(first or second) for first, second in TOTAL_PAGES.findall(context)}
            for first, total, localized_first, localized_total in PAGE_OF_TOTAL.findall(context):
                if int(first or localized_first) == number:
                    totals.add(int(total or localized_total))
            if totals and totals != {number}:
                return False
            if number > 0 and totals:
                last_page = True
    return last_page or (bool(forward_controls) and not enabled_forward)


def resolve_next_page(page, *, explicit_next=False, decider=None):
    if explicit_next:
        return _pagination(page, None, True)
    if pagination_end_confirmed(page):
        return None
    action, ambiguous = _standard_next_page(page)
    if ambiguous:
        if decider is None:
            raise BrowserError("未能确认列表的下一页控件")
        return _pagination(page, decider(page), False)
    return action
