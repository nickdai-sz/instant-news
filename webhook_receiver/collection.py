"""Read and edit collection settings without rewriting the rest of the configuration."""

import json
import sqlite3
from pathlib import Path
from threading import Lock

import yaml
from yaml.nodes import MappingNode

from trendradar.core.collection_schedule import validate_frequency
from trendradar.core.loader import (
    _load_storage_config, _load_web_search_config, load_collection_frequency, load_collection_max_visits,
)
from trendradar.core.visit_budget import load_visit_stats, validate_max_visits
from trendradar.crawler.search.query_parser import (
    append_search_topic,
    parse_search_queries_content,
    remove_search_topic,
    resolve_search_queries_path,
    update_search_topic_frequency,
    update_search_topic_max_visits,
)
from trendradar.utils.config_file import replace_config_text


_CONFIG_LOCK = Lock()


def _search_config(data: dict) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("web_search") or {}, dict):
        raise ValueError("主配置和 web_search 须为 YAML 对象")
    return _load_web_search_config(data)


def read_settings(config: Path, *, work_dir: Path | None = None) -> dict:
    data = yaml.safe_load(config.read_bytes())
    search = _search_config(data)
    frequency = load_collection_frequency(data)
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
        "default_frequency": frequency,
        "default_max_visits": load_collection_max_visits(data),
        "visit_stats": {f"{kind}:{task_id}": row for (kind, task_id), row in stats.items()},
        "search_enabled": search["ENABLED"],
        "search_topics": (
            [{"id": topic.id, "name": topic.name, "frequency": topic.frequency, "max_visits": topic.max_visits} for topic in topics]
            if topics is not None else None
        ),
    }


def change_settings(config: Path, payload: dict) -> None:
    with _CONFIG_LOCK:
        if payload.keys() == {"frequency"}:
            frequency = validate_frequency(payload["frequency"], "默认采集频率")
            _update_collection_default(config, "default_frequency", frequency)
            return
        if payload.keys() == {"max_visits"}:
            _update_collection_default(config, "default_max_visits", validate_max_visits(payload["max_visits"]))
            return
        if not isinstance(payload.get("topic_id"), str) or payload.keys() not in (
            {"frequency", "topic_id"}, {"max_visits", "topic_id"},
        ):
            raise ValueError("请填写有效的采集设置")
        search = _search_config(yaml.safe_load(config.read_bytes()))
        path = resolve_search_queries_path(search["QUERIES_FILE"]).resolve()
        content = path.read_bytes().decode("utf-8")
        if "frequency" in payload:
            updated = update_search_topic_frequency(content, payload["topic_id"], payload["frequency"])
        else:
            updated = update_search_topic_max_visits(content, payload["topic_id"], payload["max_visits"])
        if updated != content:
            replace_config_text(path, updated)


def add_search_topic(config: Path, payload: dict) -> dict:
    name, queries, frequency = payload.get("name"), payload.get("queries"), payload.get("frequency")
    if payload.keys() - {"kind", "name", "queries", "frequency", "max_visits"} or not isinstance(name, str) or (
        not isinstance(queries, list) or not all(isinstance(query, str) for query in queries)
    ):
        raise ValueError("请填写搜索主题名称和搜索词")
    with _CONFIG_LOCK:
        config_data = yaml.safe_load(config.read_bytes())
        search = _search_config(config_data)
        max_visits = payload.get("max_visits")
        if max_visits is None:
            max_visits = load_collection_max_visits(config_data)
        path = resolve_search_queries_path(search["QUERIES_FILE"]).resolve()
        content = path.read_bytes().decode("utf-8")
        updated, topic = append_search_topic(content, name.strip(), [query.strip() for query in queries], frequency, max_visits)
        replace_config_text(path, updated)
    return {"id": topic.id, "name": topic.name, "frequency": topic.frequency, "max_visits": topic.max_visits}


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


def _update_collection_default(config: Path, field_name: str, value: str | int) -> None:
    text = config.read_bytes().decode("utf-8")
    raw = yaml.safe_load(text)
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    if not isinstance(raw, dict) or not isinstance(root, MappingNode):
        raise ValueError("主配置须为 YAML 对象")
    load_collection_frequency(raw)
    load_collection_max_visits(raw)
    collection = _mapping_value(root, "collection")
    serialized = json.dumps(value)
    entry = f"{{{field_name}: {serialized}}}"
    if collection is None:
        updated = _insert_yaml_field(text, root, "collection", entry)
    elif not isinstance(collection, MappingNode):
        start, end = collection.start_mark.index, collection.end_mark.index
        prefix = " " if text[start - 1:start] == ":" else ""
        updated = text[:start] + prefix + entry + text[end:]
    elif (field := _mapping_value(collection, field_name)) is None:
        updated = _insert_yaml_field(text, collection, field_name, serialized)
    else:
        updated = text[:field.start_mark.index] + serialized + text[field.end_mark.index:]
    expected = {**raw, "collection": {**(raw.get("collection") or {}), field_name: value}}
    if yaml.safe_load(updated) != expected:
        raise ValueError("主配置的采集设置无法单独更新")
    if updated != text:
        replace_config_text(config, updated)
