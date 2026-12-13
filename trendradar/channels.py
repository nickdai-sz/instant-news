"""Versioned channel catalog shared by the collector and the local dashboard."""

import json
import re
from hashlib import sha256
from pathlib import Path
from threading import Lock
from urllib.parse import SplitResult, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from trendradar.core.collection_schedule import validate_frequency
from trendradar.core.publication_window import DEFAULT_LOOKBACK_DAYS, validate_lookback_days
from trendradar.core.visit_budget import DEFAULT_MAX_VISITS, validate_max_visits
from trendradar.utils.config_file import replace_config_text

CHANNEL_KINDS = {"hotlist", "rss", "website", "dataset"}
PUBLIC_FIELDS = ("id", "name", "kind", "category", "homepage", "enabled")
EDITABLE_KINDS = {"rss", "website"}
WEBSITE_SELECTOR_FIELDS = {"listing_item_selector", "listing_date_selector", "listing_scope_selector", "next_page_selector"}
WEBSITE_HOST_FIELDS = {"browser_resource_hosts", "listing_document_hosts"}
WEBSITE_FIELDS = {
    "article_path", "article_timezone", "listing_title_pattern", "article_date_format", "summary_from_body",
    "listing_newest_first",
} | WEBSITE_SELECTOR_FIELDS | WEBSITE_HOST_FIELDS
CREATE_FIELDS = set(PUBLIC_FIELDS) | {"url", "max_items", "max_age_days", "max_visits", "frequency", "lookback_days"}
_WRITE_LOCK = Lock()


class ChannelConflict(ValueError):
    pass


class CatalogError(ValueError):
    pass


def load_channels(path: Path) -> list[dict]:
    return _validate_catalog(json.loads(path.read_text(encoding="utf-8")))


def _validate_catalog(catalog: dict) -> list[dict]:
    if not isinstance(catalog, dict) or catalog.get("version") != 1 or not isinstance(catalog.get("channels"), list):
        raise ValueError("渠道清单须使用 version 1 并包含 channels 列表")

    channels = []
    seen = set()
    for channel in catalog["channels"]:
        if not isinstance(channel, dict):
            raise ValueError("渠道须为对象")
        if not all(isinstance(channel.get(field), str) and channel[field].strip() for field in PUBLIC_FIELDS[:-1]):
            raise ValueError("渠道须填写 id、name、kind、category 和 homepage")
        channel_id = channel["id"]
        kind = channel["kind"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", channel_id) or channel_id in seen:
            raise ValueError(f"渠道 ID 无效或重复：{channel_id}")
        if kind not in CHANNEL_KINDS or not isinstance(channel.get("enabled", True), bool):
            raise ValueError(f"渠道类型或启用状态无效：{channel_id}")
        _check_url(channel["homepage"], channel_id)
        if kind in {"rss", "website"}:
            _check_url(channel.get("url"), channel_id)
            if "frequency" in channel:
                validate_frequency(channel["frequency"], f"渠道 {channel_id} 的 frequency")
            if "lookback_days" in channel:
                validate_lookback_days(channel["lookback_days"])
            if channel.get("max_visits") is not None:
                validate_max_visits(channel["max_visits"], f"渠道 {channel_id} 的访问上限")
            max_items = channel.get("max_items")
            if "max_items" in channel and (type(max_items) is not int or max_items < 0):
                raise ValueError(f"最大采集条数须为非负整数：{channel_id}")
            max_age = channel.get("max_age_days")
            if max_age is not None and (type(max_age) is not int or max_age < 0):
                raise ValueError(f"渠道时效须为非负整数：{channel_id}")
        if kind == "dataset" and channel.get("enabled", True):
            raise ValueError(f"结构化数据源尚未配置适配器：{channel_id}")
        if kind == "website":
            if any(not isinstance(channel.get(field, ""), str) for field in WEBSITE_SELECTOR_FIELDS):
                raise ValueError(f"网页渠道的列表选择器须为字符串：{channel_id}")
            for field in WEBSITE_HOST_FIELDS & channel.keys():
                hosts = channel[field]
                if not isinstance(hosts, list) or any(
                    not isinstance(host, str) or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host, re.I | re.ASCII)
                    for host in hosts
                ):
                    raise ValueError(f"网页渠道的 {field} 须填写有效域名列表：{channel_id}")
            if channel.get("listing_document_hosts"):
                if not channel.get("listing_item_selector") or not channel.get("listing_date_selector"):
                    raise ValueError(f"网页渠道的披露文件须配置列表行与披露日期选择器：{channel_id}")
            if not isinstance(channel.get("listing_newest_first", False), bool):
                raise ValueError(f"网页渠道的列表排序须为 true 或 false：{channel_id}")
            path_pattern = channel.get("article_path", "")
            if not isinstance(path_pattern, str) or (path_pattern and not path_pattern.startswith("/")):
                raise ValueError(f"文章路径规则须以 / 开头：{channel_id}")
            if not isinstance(channel.get("article_date_format", ""), str) or not isinstance(channel.get("summary_from_body", False), bool):
                raise ValueError(f"网页渠道日期或摘要规则无效：{channel_id}")
            if label_pattern := channel.get("listing_title_pattern"):
                if not isinstance(label_pattern, str):
                    raise ValueError(f"网页渠道标题筛选规则无效：{channel_id}")
            try:
                if path_pattern:
                    re.compile(path_pattern)
                if label_pattern:
                    re.compile(label_pattern)
            except re.error as error:
                raise ValueError(f"网页渠道筛选正则无效：{channel_id}") from error
            if zone := channel.get("article_timezone"):
                if not isinstance(zone, str):
                    raise ValueError(f"网页渠道时区无效：{channel_id}")
                try:
                    ZoneInfo(zone)
                except ZoneInfoNotFoundError as error:
                    raise ValueError(f"网页渠道时区无效：{channel_id}") from error
        seen.add(channel_id)
        channels.append({**channel, "enabled": channel.get("enabled", True)})
    return channels


def _check_url(url: object, channel_id: str) -> SplitResult:
    parts = urlsplit(url) if isinstance(url, str) else None
    if not parts or parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
        raise ValueError(f"渠道 URL 无效：{channel_id}")
    return parts


def public_channels(
    path: Path, *, kinds: set[str] | None = None, default_lookback_days: int = DEFAULT_LOOKBACK_DAYS,
) -> dict:
    return {
        "version": 1,
        "items": [
            _public_channel(item, default_lookback_days)
            for item in load_channels(path) if kinds is None or item["kind"] in kinds
        ],
    }


def _public_channel(channel: dict, default_lookback_days: int) -> dict:
    public = {**{field: channel[field] for field in PUBLIC_FIELDS[:-1]}, "enabled": channel.get("enabled", True)}
    if channel["kind"] in EDITABLE_KINDS:
        public["source_url"] = channel["url"]
        public["frequency"] = channel.get("frequency")
        public["max_visits"] = channel.get("max_visits")
        public["lookback_days"] = channel.get("lookback_days", default_lookback_days)
        public["inherits_lookback"] = "lookback_days" not in channel
    return public


def change_channel(
    path: Path, operation: str, channel_id: str = "", payload: dict | None = None,
    *, allowed_kinds: set[str] | None = None, default_max_visits: int = DEFAULT_MAX_VISITS,
    default_lookback_days: int = DEFAULT_LOOKBACK_DAYS,
) -> dict:
    """Validate the complete catalog and replace it atomically after a local edit."""
    with _WRITE_LOCK:
        try:
            catalog = json.loads(path.read_text(encoding="utf-8"))
            _validate_catalog(catalog)
        except ValueError as error:
            raise CatalogError("现有渠道配置格式有误，无法保存更改") from error

        records = catalog["channels"]
        if operation == "add":
            if isinstance(payload, dict) and payload.keys() & WEBSITE_FIELDS:
                raise ValueError("网页渠道使用通用采集规则，请填写发布列表地址")
            if not isinstance(payload, dict) or payload.keys() - CREATE_FIELDS:
                raise ValueError("请提交有效的渠道字段")
            kind = payload.get("kind")
            if not isinstance(kind, str) or kind not in EDITABLE_KINDS:
                raise ValueError("可新增 RSS 或 Agent Browser 渠道")
            if allowed_kinds is not None and kind not in allowed_kinds:
                raise ValueError("该接入方式不可添加到渠道清单")
            record = {key: value.strip() if isinstance(value, str) else value for key, value in payload.items()}
            if record.get("max_visits") is None:
                record["max_visits"] = validate_max_visits(default_max_visits)
            source = _check_url(record.get("url"), record.get("id", ""))
            if kind == "website" and source.scheme != "https":
                raise ValueError("Agent Browser 发布列表须使用 HTTPS 地址")
            if record.get("id", "") == "":
                if any(item["kind"] == kind and item.get("url") == record["url"] for item in records):
                    raise ChannelConflict("该采集地址已存在")
                identity = source._replace(netloc=source.netloc.lower(), path=source.path or "/", fragment="").geturl()
                record["id"] = f"{kind}-{sha256(identity.encode()).hexdigest()[:16]}"
            if any(item["id"] == record["id"] for item in records):
                raise ChannelConflict("该渠道已存在")
            if record.get("category", "") == "":
                record["category"] = "未分类"
            if record.get("homepage", "") == "":
                record["homepage"] = source._replace(path="/", query="", fragment="").geturl()
            records.append(record)
        else:
            index = next((i for i, item in enumerate(records) if item["id"] == channel_id), None)
            if index is None:
                raise KeyError(channel_id)
            record = records[index]
            if allowed_kinds is not None and record["kind"] not in allowed_kinds:
                raise KeyError(channel_id)
            if operation == "delete":
                records.pop(index)
            elif operation == "toggle":
                if not isinstance(payload, dict) or set(payload) != {"enabled"} or type(payload["enabled"]) is not bool:
                    raise ValueError("启用状态须为 true 或 false")
                if record.get("enabled", True) == payload["enabled"]:
                    return _public_channel(record, default_lookback_days)
                record["enabled"] = payload["enabled"]
            elif operation in {"timing", "frequency", "lookback_days"}:
                fields = {"frequency", "lookback_days"} if operation == "timing" else {operation}
                if record["kind"] not in EDITABLE_KINDS or not isinstance(payload, dict) or payload.keys() != fields:
                    raise ValueError("请填写渠道的采集设置")
                for field, value in payload.items():
                    if value is None:
                        record.pop(field, None)
                    else:
                        record[field] = value
            elif operation == "max_visits":
                if record["kind"] not in EDITABLE_KINDS or not isinstance(payload, dict) or set(payload) != {"max_visits"}:
                    raise ValueError("请填写渠道访问上限")
                max_visits = payload["max_visits"]
                if max_visits is None:
                    record.pop("max_visits", None)
                else:
                    record["max_visits"] = validate_max_visits(max_visits)
            else:
                raise ValueError("未知的渠道操作")

        _validate_catalog(catalog)
        replace_config_text(path, json.dumps(catalog, ensure_ascii=False, indent=2) + "\n")
        return _public_channel(record, default_lookback_days)
