"""Read and edit collection settings without rewriting the rest of the configuration."""

import json
import sqlite3
from pathlib import Path
from threading import Lock

import yaml
from yaml.nodes import MappingNode

from trendradar.core.collection_schedule import validate_frequency
from trendradar.core.loader import (
    _load_rss_config, _load_storage_config, _load_web_search_config, load_collection_frequencies,
    load_collection_frequency, load_collection_lookback_days, load_collection_max_visits,
)
from trendradar.core.publication_window import validate_lookback_days
from trendradar.core.visit_budget import load_visit_stats, validate_max_visits
from trendradar.crawler.search.query_parser import (
    append_search_topic,
    parse_search_queries_content,
    remove_search_topic,
    resolve_search_queries_path,
    update_search_topic_frequency,
    update_search_topic_lookback_days,
    update_search_topic_max_visits,
)
from trendradar.utils.config_file import replace_config_text


_CONFIG_LOCK = Lock()


def _search_config(data: dict) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("web_search") or {}, dict):
        raise ValueError("主配置和 web_search 须为 YAML 对象")
    return _load_web_search_config(data)


def read_channel_defaults(config: Path) -> tuple[int, int]:
    try:
        data = yaml.safe_load(config.read_bytes())
    except FileNotFoundError:
        data = {}
    except yaml.YAMLError as error:
        raise ValueError("主配置格式有误") from error
    if not isinstance(data, dict):
        raise ValueError("主配置须为 YAML 对象")
    return load_collection_max_visits(data), load_collection_lookback_days(data)


def read_settings(config: Path, *, work_dir: Path | None = None) -> dict:
    try:
        data = yaml.safe_load(config.read_bytes())
    except yaml.YAMLError as error:
        raise ValueError("主配置格式有误") from error
    search = _search_config(data)
    lookback_days = load_collection_lookback_days(data)
    queries = resolve_search_queries_path(search["QUERIES_FILE"])
    try:
        topics, _, _ = parse_search_queries_content(queries.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        topics = None
    stats = {}
    if work_dir is not None:
        data_dir = work_dir / _load_storage_config(data)["LOCAL"]["DATA_DIR"]
        try:
            stats = load_visit_stats(data_dir)
        except sqlite3.Error:
            pass
    return {
        "default_frequency": load_collection_frequency(data),
        "default_frequencies": load_collection_frequencies(data),
        "default_max_visits": load_collection_max_visits(data),
        "default_lookback_days": lookback_days,
        "visit_stats": {f"{kind}:{task_id}": row for (kind, task_id), row in stats.items()},
        "site_channels_enabled": bool(_load_rss_config(data)["ENABLED"]),
        "search_enabled": search["ENABLED"],
        "search_topics": (
            [_public_search_topic(topic, lookback_days) for topic in topics]
            if topics is not None else None
        ),
    }


def _public_search_topic(topic, default_lookback_days: int) -> dict:
    return {
        "id": topic.id, "name": topic.name, "frequency": topic.frequency, "max_visits": topic.max_visits,
        "lookback_days": topic.lookback_days if topic.lookback_days is not None else default_lookback_days,
        "inherits_lookback": topic.lookback_days is None,
    }


def change_settings(config: Path, payload: dict) -> None:
    with _CONFIG_LOCK:
        if payload.keys() == {"max_visits"}:
            _update_collection_defaults(config, {"default_max_visits": validate_max_visits(payload["max_visits"])})
            return
        if payload.keys() == {"kind", "frequency"}:
            kind = payload["kind"]
            if kind not in ("rss", "website", "search"):
                raise ValueError("请选择 RSS、网站或搜索的默认采集频率")
            frequency = validate_frequency(payload["frequency"], "默认采集频率")
            _update_collection_defaults(config, {}, frequency_override=(kind, frequency))
            return
        if payload and payload.keys() <= {"frequency", "lookback_days"}:
            values = {}
            if "frequency" in payload:
                values["default_frequency"] = validate_frequency(payload["frequency"], "默认采集频率")
            if "lookback_days" in payload:
                values["default_lookback_days"] = validate_lookback_days(payload["lookback_days"])
            _update_collection_defaults(config, values)
            return
        if not isinstance(payload.get("topic_id"), str) or payload.keys() not in (
            {"frequency", "topic_id"}, {"max_visits", "topic_id"}, {"lookback_days", "topic_id"},
            {"frequency", "lookback_days", "topic_id"},
        ):
            raise ValueError("请填写有效的采集设置")
        search = _search_config(yaml.safe_load(config.read_bytes()))
        path = resolve_search_queries_path(search["QUERIES_FILE"]).resolve()
        content = path.read_bytes().decode("utf-8")
        updated = content
        topic_id = payload["topic_id"]
        if "frequency" in payload:
            updated = update_search_topic_frequency(updated, topic_id, payload["frequency"])
        if "max_visits" in payload:
            updated = update_search_topic_max_visits(updated, topic_id, payload["max_visits"])
        if "lookback_days" in payload:
            updated = update_search_topic_lookback_days(updated, topic_id, payload["lookback_days"])
        if updated != content:
            replace_config_text(path, updated)


def add_search_topic(config: Path, payload: dict) -> dict:
    name, queries, frequency = payload.get("name"), payload.get("queries"), payload.get("frequency")
    if payload.keys() - {"kind", "name", "queries", "frequency", "max_visits", "lookback_days"} or not isinstance(name, str) or (
        not isinstance(queries, list) or not all(isinstance(query, str) for query in queries)
    ):
        raise ValueError("请填写搜索主题名称和搜索词")
    lookback_days = validate_lookback_days(payload["lookback_days"]) if "lookback_days" in payload else None
    with _CONFIG_LOCK:
        config_data = yaml.safe_load(config.read_bytes())
        search = _search_config(config_data)
        default_lookback_days = load_collection_lookback_days(config_data)
        max_visits = payload.get("max_visits")
        if max_visits is None:
            max_visits = load_collection_max_visits(config_data)
        path = resolve_search_queries_path(search["QUERIES_FILE"]).resolve()
        content = path.read_bytes().decode("utf-8")
        updated, topic = append_search_topic(
            content, name.strip(), [query.strip() for query in queries], frequency, max_visits, lookback_days=lookback_days,
        )
        replace_config_text(path, updated)
    return _public_search_topic(topic, default_lookback_days)


def delete_search_topic(config: Path, topic_id: str) -> None:
    with _CONFIG_LOCK:
        search = _search_config(yaml.safe_load(config.read_bytes()))
        path = resolve_search_queries_path(search["QUERIES_FILE"]).resolve()
        content = path.read_bytes().decode("utf-8")
        updated = remove_search_topic(content, topic_id)
        replace_config_text(path, updated)


def _mapping_value(mapping: MappingNode, key: str):
    return next((value for name, value in reversed(mapping.value) if name.value == key), None)


def _insert_yaml_field(text: str, mapping: MappingNode, field: str, value: str) -> str:
    if mapping.flow_style:
        offset = mapping.end_mark.index - 1
        prefix = ", " if mapping.value and not text[:offset].rstrip().endswith(",") else ""
        return text[:offset] + f"{prefix}{field}: {value}" + text[offset:]
    offset = mapping.start_mark.index
    newline = "\r\n" if "\r\n" in text else "\n"
    indent = " " * mapping.start_mark.column
    return text[:offset] + f"{field}: {value}{newline}{indent}" + text[offset:]


def _set_yaml_field(text: str, fields: tuple[str, ...], value: str | int) -> str:
    mapping = yaml.compose(text, Loader=yaml.SafeLoader)
    if not isinstance(mapping, MappingNode):
        raise ValueError("主配置须为 YAML 对象")
    while len(fields) > 1:
        child = _mapping_value(mapping, fields[0])
        if not isinstance(child, MappingNode):
            break
        mapping = child
        fields = fields[1:]

    field_name, *nested = fields
    serialized = json.dumps(value)
    for name in reversed(nested):
        serialized = f"{{{name}: {serialized}}}"
    field = _mapping_value(mapping, field_name)
    if field is None:
        return _insert_yaml_field(text, mapping, field_name, serialized)
    start, end = field.start_mark.index, field.end_mark.index
    prefix = " " if start == end and text[start - 1:start] == ":" else ""
    return text[:start] + prefix + serialized + text[end:]


def _update_collection_defaults(
    config: Path, values: dict[str, str | int], *, frequency_override: tuple[str, str] | None = None,
) -> None:
    text = config.read_bytes().decode("utf-8")
    raw = yaml.safe_load(text)
    if not isinstance(raw, dict):
        raise ValueError("主配置须为 YAML 对象")
    load_collection_frequencies(raw)
    load_collection_max_visits(raw)
    load_collection_lookback_days(raw)
    updated = text
    for key, value in values.items():
        updated = _set_yaml_field(updated, ("collection", key), value)
    collection = {**(raw.get("collection") or {}), **values}
    if frequency_override:
        kind, frequency = frequency_override
        updated = _set_yaml_field(updated, ("collection", "default_frequencies", kind), frequency)
        collection["default_frequencies"] = {**(collection.get("default_frequencies") or {}), kind: frequency}
    expected = {**raw, "collection": collection}
    if yaml.safe_load(updated) != expected:
        raise ValueError("主配置的采集设置无法单独更新")
    if updated != text:
        replace_config_text(config, updated)
