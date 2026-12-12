# coding=utf-8
"""
联网搜索任务配置文件（search_queries.txt）解析模块

支持语法：
- 空行分隔不同搜索主题块，忽略 # 注释行
- [GLOBAL_FILTER] 全局屏蔽区（排除词、!排除词、-site:域名）
- [SEARCH_TOPICS] 搜索任务区（默认区段）
- [主题名称] 放在段落第一行作为主题展示名
- @provider:名称 覆盖全局搜索引擎
- @frequency:6h 覆盖全局采集频率
- @数字 覆盖全局每主题最大条数
- ~数字d / ~数字D 覆盖全局时效天数（如 ~7d、~0d）
- !词 主题内排除词
- -site:域名 独立行排除网站
"""

import hashlib
import os
import re
from pathlib import Path
from typing import List, Optional, Set, Tuple
from urllib.parse import urlparse

from trendradar.core.collection_schedule import validate_frequency
from trendradar.core.publication_window import validate_lookback_days
from trendradar.core.visit_budget import validate_max_visits
from trendradar.crawler.search.base import SearchTopicConfig

_SECTION_HEADERS = {"GLOBAL_FILTER", "SEARCH_TOPICS"}
_PROVIDER_DIRECTIVE_RE = re.compile(r"^@provider:\s*(\S+)$", re.IGNORECASE)
_MAX_ITEMS_DIRECTIVE_RE = re.compile(r"^@(\d+)$")
_FRESHNESS_DIRECTIVE_RE = re.compile(r"^~(\d+)[dD]$")
_EXCLUDE_SITE_LINE_RE = re.compile(r"^-site:\s*(\S+)$", re.IGNORECASE)
_RESERVED_TOPIC_ID_RE = re.compile(r"# TrendRadar reserved search topic ID: (topic_[0-9a-f]{8}(?:_\d+)?)")
_LINE_BREAK = r"(?:\r\n|\r(?!\n)|(?<!\r)\n)"
_BLOCK_SEPARATOR = re.compile(rf"({_LINE_BREAK}\s*{_LINE_BREAK})")
_INLINE_OPERATOR_RE = re.compile(
    r"(?:^|\s)(?:-?site:|after:|before:|filetype:|inurl:|intitle:)\S+",
    re.IGNORECASE,
)


def _normalize_domain(raw_site: str) -> str:
    """清理域名字符串，去掉协议、路径与首尾点号"""
    site = (raw_site or "").strip()
    if not site:
        return ""
    if "://" in site:
        site = urlparse(site).hostname or ""
    else:
        site = site.split("/", 1)[0].split("?", 1)[0].strip()
    return site.lower().strip(".")


def _append_unique(target: List[str], value: str) -> None:
    """保序去重追加字符串"""
    if value and value not in target:
        target.append(value)


def _derive_topic_name(first_query: str, max_length: int = 28) -> str:
    """当未显式写 [主题名] 时，从第一条搜索词去操作符并截断生成展示名"""
    cleaned = _INLINE_OPERATOR_RE.sub(" ", first_query or "")
    cleaned = " ".join(cleaned.split()).strip()
    if not cleaned:
        cleaned = " ".join((first_query or "").split()).strip()
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip()
    return cleaned or "未命名搜索主题"


def _make_stable_topic_id(seed_text: str, used_ids: Set[str]) -> str:
    """生成稳定的主题 ID（topic_<md5[:8]>），遇到重名主题自动追加序号避免碰撞"""
    digest = hashlib.md5(seed_text.encode("utf-8")).hexdigest()[:8]
    base_id = f"topic_{digest}"
    if base_id not in used_ids:
        used_ids.add(base_id)
        return base_id

    suffix = 2
    while f"{base_id}_{suffix}" in used_ids:
        suffix += 1
    unique_id = f"{base_id}_{suffix}"
    used_ids.add(unique_id)
    return unique_id


def resolve_search_queries_path(queries_file: Optional[str] = None) -> Path:
    """
    解析联网搜索任务文件路径

    优先级：
    1. 显式传入的 queries_file 参数
    2. 环境变量 SEARCH_QUERIES_PATH
    3. 默认路径 config/search_queries.txt

    若直接路径不存在，还会尝试在 config/custom/search/ 目录下查找同名文件。
    """
    raw_path = (queries_file or "").strip()
    if not raw_path:
        raw_path = os.environ.get("SEARCH_QUERIES_PATH", "").strip() or "config/search_queries.txt"

    direct_path = Path(raw_path)
    if direct_path.exists():
        return direct_path

    custom_path = Path("config/custom/search") / raw_path
    if custom_path.exists():
        return custom_path

    return direct_path


def parse_search_queries_content(
    content: str,
) -> Tuple[List[SearchTopicConfig], List[str], List[str]]:
    """
    解析联网搜索任务配置文本内容

    Args:
        content: 配置文件原文

    Returns:
        (topics, global_exclude_words, global_exclude_sites)
    """
    topics, global_exclude_words, global_exclude_sites, _ = _parse_search_blocks(_BLOCK_SEPARATOR.split(content or ""))
    return topics, global_exclude_words, global_exclude_sites


def _parse_search_blocks(blocks):
    topics: List[SearchTopicConfig] = []
    global_exclude_words: List[str] = []
    global_exclude_sites: List[str] = []

    current_section = "SEARCH_TOPICS"
    used_ids: Set[str] = set()
    topic_blocks: dict[str, int] = {}

    for index in range(0, len(blocks), 2):
        raw_lines = [line.strip() for line in re.split(_LINE_BREAK, blocks[index])]
        used_ids.update(match[1] for line in raw_lines if (match := _RESERVED_TOPIC_ID_RE.fullmatch(line)))
        lines = [line for line in raw_lines if line and not line.startswith("#")]
        if not lines:
            continue

        # 检查块首是否为区段标记（[GLOBAL_FILTER] / [SEARCH_TOPICS]）
        if lines[0].startswith("[") and lines[0].endswith("]"):
            header = lines[0][1:-1].strip().upper()
            if header in _SECTION_HEADERS:
                current_section = header
                lines = lines[1:]
                if not lines:
                    continue

        # 处理全局屏蔽区
        if current_section == "GLOBAL_FILTER":
            for line in lines:
                site_match = _EXCLUDE_SITE_LINE_RE.match(line)
                if site_match:
                    domain = _normalize_domain(site_match.group(1))
                    _append_unique(global_exclude_sites, domain)
                elif line.startswith("!"):
                    word = line[1:].strip()
                    _append_unique(global_exclude_words, word)
                else:
                    _append_unique(global_exclude_words, line)
            continue

        # 处理搜索任务区
        topic_name: Optional[str] = None
        if lines[0].startswith("[") and lines[0].endswith("]"):
            candidate_name = lines[0][1:-1].strip()
            if candidate_name.upper() not in _SECTION_HEADERS:
                if candidate_name:
                    topic_name = candidate_name
                lines = lines[1:]

        queries: List[str] = []
        exclude_words: List[str] = []
        exclude_sites: List[str] = []
        max_items: Optional[int] = None
        freshness_days: Optional[int] = None
        provider: Optional[str] = None
        frequency: Optional[str] = None
        max_visits: Optional[int] = None
        lookback_days: Optional[int] = None

        for line in lines:
            if line.lower().startswith("@frequency:"):
                frequency = validate_frequency(line.partition(":")[2].strip(), "联网搜索主题的 @frequency")
                continue
            if line.lower().startswith("@max_visits:"):
                amount = line.partition(":")[2].strip()
                max_visits = validate_max_visits(int(amount) if amount.isdecimal() else amount, "联网搜索主题访问上限")
                continue
            if line.lower().startswith("@lookback_days:"):
                amount = line.partition(":")[2].strip()
                lookback_days = validate_lookback_days(int(amount) if amount.isdecimal() else amount)
                continue

            provider_match = _PROVIDER_DIRECTIVE_RE.match(line)
            if provider_match:
                provider = provider_match.group(1).strip().lower()
                continue

            max_match = _MAX_ITEMS_DIRECTIVE_RE.match(line)
            if max_match:
                val = int(max_match.group(1))
                if val > 0:
                    max_items = val
                continue

            fresh_match = _FRESHNESS_DIRECTIVE_RE.match(line)
            if fresh_match:
                freshness_days = int(fresh_match.group(1))
                continue

            if line.startswith("!"):
                word = line[1:].strip()
                _append_unique(exclude_words, word)
                continue

            site_match = _EXCLUDE_SITE_LINE_RE.match(line)
            if site_match:
                domain = _normalize_domain(site_match.group(1))
                _append_unique(exclude_sites, domain)
                continue

            _append_unique(queries, line)

        if not queries:
            continue

        resolved_name = topic_name or _derive_topic_name(queries[0])
        topic_id = _make_stable_topic_id(resolved_name or queries[0], used_ids)
        topic_blocks[topic_id] = index

        topics.append(
            SearchTopicConfig(
                id=topic_id,
                name=resolved_name,
                queries=queries,
                exclude_words=exclude_words,
                exclude_sites=exclude_sites,
                max_items=max_items,
                freshness_days=freshness_days,
                provider=provider,
                frequency=frequency,
                max_visits=max_visits,
                lookback_days=lookback_days,
            )
        )

    return topics, global_exclude_words, global_exclude_sites, topic_blocks


def update_search_topic_frequency(content: str, topic_id: str, frequency: Optional[str]) -> str:
    """Change only the frequency directive in the selected search topic."""
    if frequency is not None:
        validate_frequency(frequency, "采集频率")
    return _update_search_directive(content, topic_id, "frequency", frequency)


def update_search_topic_max_visits(content: str, topic_id: str, max_visits: Optional[int]) -> str:
    if max_visits is not None:
        validate_max_visits(max_visits)
    return _update_search_directive(content, topic_id, "max_visits", max_visits)


def update_search_topic_lookback_days(content: str, topic_id: str, days: Optional[int]) -> str:
    if days is not None:
        validate_lookback_days(days)
    return _update_search_directive(content, topic_id, "lookback_days", days)


def _update_search_directive(content: str, topic_id: str, field: str, value: str | int | None) -> str:
    directive = f"@{field}:"
    bom = "\ufeff" if content.startswith("\ufeff") else ""
    blocks = _BLOCK_SEPARATOR.split(content.removeprefix("\ufeff"))
    _, _, _, topic_blocks = _parse_search_blocks(blocks)
    index = topic_blocks[topic_id]
    block = blocks[index]
    lines = block.splitlines(keepends=True)
    directive_positions = [
        position for position, line in enumerate(lines) if line.strip().lower().startswith(directive)
    ]
    if directive_positions:
        if value is not None:
            position = directive_positions.pop()
            line = lines[position]
            indent = line[:len(line) - len(line.lstrip(" \t"))]
            ending = line[len(line.rstrip("\r\n")):]
            lines[position] = f"{indent}{directive}{value}{ending}"
        for position in reversed(directive_positions):
            del lines[position]
        blocks[index] = "".join(lines)
        if not block.endswith(("\n", "\r")):
            blocks[index] = blocks[index].rstrip("\r\n")
    elif value is not None:
        match = re.search(_LINE_BREAK, block) or re.search(_LINE_BREAK, content)
        newline = match[0] if match else "\n"
        stripped = block.rstrip("\r\n")
        blocks[index] = f"{stripped}{newline}{directive}{value}{block[len(stripped):]}"
    return bom + "".join(blocks)


def remove_search_topic(content: str, topic_id: str) -> str:
    """Remove one topic while preserving section markers, comments and other topics."""
    bom = "\ufeff" if content.startswith("\ufeff") else ""
    blocks = _BLOCK_SEPARATOR.split(content.removeprefix(bom))
    _, _, _, topic_blocks = _parse_search_blocks(blocks)
    index = topic_blocks[topic_id]
    block = blocks[index]
    parts = re.split(rf"({_LINE_BREAK})", block)
    lines = list(zip(parts[::2], [*parts[1::2], ""]))
    first = next(i for i, (line, _) in enumerate(lines) if line.strip() and not line.lstrip().startswith("#"))
    header = lines[first][0].strip()
    keep_header = header.startswith("[") and header.endswith("]") and header[1:-1].strip().upper() == "SEARCH_TOPICS"
    retained = "".join(
        line + ending for i, (line, ending) in enumerate(lines)
        if line.lstrip().startswith("#") or (i == first and keep_header)
    )

    # A later topic with the same name hash still needs its original ID for collection history and queued runs.
    base_id = "_".join(topic_id.split("_")[:2])
    if any(other_index > index and other_id.startswith(base_id + "_") for other_id, other_index in topic_blocks.items()):
        newline = next((ending for _, ending in lines if ending), "\n")
        if retained and not retained.endswith(("\r", "\n")):
            retained += newline
        retained += f"# TrendRadar reserved search topic ID: {topic_id}{newline}"

    if retained:
        blocks[index] = retained if block.endswith(("\r", "\n")) else retained.rstrip("\r\n")
    elif index:
        final_newline = parts[-2] if index == len(blocks) - 1 and not parts[-1] else ""
        del blocks[index - 1:index + 1]
        if final_newline:
            blocks.append(final_newline)
    else:
        del blocks[:2]
    return bom + "".join(blocks)


def append_search_topic(
    content: str, name: str, queries: list[str], frequency: Optional[str], max_visits: Optional[int] = None,
    *, lookback_days: Optional[int] = None,
) -> tuple[str, SearchTopicConfig]:
    """Append a topic while preserving existing formatting and search rules."""
    if not name or name.upper() in _SECTION_HEADERS or any(char in name for char in "[]\r\n"):
        raise ValueError("请填写有效的搜索主题名称")
    if not queries or any(not query or len(query.splitlines()) != 1 for query in queries):
        raise ValueError("请填写搜索词，每行一条")
    if frequency is not None:
        validate_frequency(frequency, "采集频率")
    if max_visits is not None:
        validate_max_visits(max_visits)

    base = content.removeprefix("\ufeff")
    existing, words, sites = parse_search_queries_content(base)
    if any(topic.name.casefold() == name.casefold() for topic in existing):
        raise ValueError("已有同名搜索主题")

    match = re.search(_LINE_BREAK, content)
    newline = match[0] if match else "\n"
    separator = newline * 2
    prefix = base.rstrip("\r\n") + separator if base.strip() else base
    lines = [f"[{name}]", *dict.fromkeys(queries)]
    if frequency is not None:
        lines.append(f"@frequency:{frequency}")
    if max_visits is not None:
        lines.append(f"@max_visits:{max_visits}")
    if lookback_days is not None:
        lines.append(f"@lookback_days:{validate_lookback_days(lookback_days)}")
    block = newline.join(lines) + newline
    updated = prefix + block
    parsed, new_words, new_sites = parse_search_queries_content(updated)
    if len(parsed) == len(existing):
        updated = prefix + "[SEARCH_TOPICS]" + separator + block
        parsed, new_words, new_sites = parse_search_queries_content(updated)
    if (
        len(parsed) != len(existing) + 1 or parsed[:-1] != existing or parsed[-1].name != name
        or parsed[-1].queries != list(dict.fromkeys(queries)) or parsed[-1].frequency != frequency
        or parsed[-1].max_visits != max_visits
        or parsed[-1].lookback_days != lookback_days
        or (new_words, new_sites) != (words, sites)
    ):
        raise ValueError("搜索词包含独立的配置指令，请每行填写一条搜索语句")
    bom = "\ufeff" if content.startswith("\ufeff") else ""
    return bom + updated, parsed[-1]


def load_search_queries(
    queries_file: Optional[str] = None,
) -> Tuple[List[SearchTopicConfig], List[str], List[str]]:
    """
    从文件加载并解析联网搜索任务配置

    Args:
        queries_file: 指定文件路径或 config/custom/search/ 下的文件名

    Returns:
        (topics, global_exclude_words, global_exclude_sites)

    Raises:
        FileNotFoundError: 搜索任务文件不存在
    """
    file_path = resolve_search_queries_path(queries_file)
    if not file_path.exists():
        raise FileNotFoundError(
            f"找不到联网搜索任务文件：{file_path}，请检查路径配置或先创建 config/search_queries.txt"
        )

    with open(file_path, "r", encoding="utf-8-sig") as f:
        content = f.read()

    return parse_search_queries_content(content)
