"""Shared collection source configuration."""

from dataclasses import dataclass
from typing import Optional


@dataclass
class FeedConfig:
    """Collection settings for feed and website channels."""
    id: str                     # 源 ID
    name: str                   # 显示名称
    url: str                    # 渠道采集地址
    max_items: int = 0          # 最大条目数（RSS: 0=不限制；网页渠道: 0=默认10条）
    enabled: bool = True        # 是否启用
    max_age_days: Optional[int] = None  # 文章最大年龄（天），覆盖全局设置；None=使用全局，0=禁用过滤
    article_path: str = ""              # 网页渠道可选文章路径规则，空值自动发现
    article_timezone: str = ""          # 官网未带时区时使用该发布者时区
    listing_title_pattern: str = ""     # 混合发布页的标题预筛规则
    article_date_format: str = ""       # 官网采用非 ISO 日期时的日期格式
    summary_from_body: bool = False     # 发布页元描述是站点通用文案时，从正文提取摘要
    kind: str = ""
    frequency: Optional[str] = None
    max_visits: Optional[int] = None
    lookback_days: Optional[int] = None
    listing_item_selector: str = ""
    listing_date_selector: str = ""
    listing_newest_first: bool = False
    listing_scope_selector: str = ""
    next_page_selector: str = ""
    browser_resource_hosts: tuple[str, ...] = ()
    listing_document_hosts: tuple[str, ...] = ()  # 从列表采集指定域名的 PDF 及披露日期
    automatic_listing: bool = False
    infer_listing_order: bool = True

    @classmethod
    def from_channel(cls, channel: dict, default_lookback_days: int | None) -> "FeedConfig":
        """Build a scheduled or manual task from the channel catalog."""
        kind = channel.get("kind") or ("website" if channel.get("article_path") else "")
        return cls(
            id=channel.get("id", ""),
            name=channel.get("name", ""),
            url=channel.get("url", ""),
            max_items=channel.get("max_items", 0),
            enabled=channel.get("enabled", True),
            kind=kind,
            frequency=channel.get("frequency"),
            max_visits=channel.get("max_visits"),
            lookback_days=channel.get("lookback_days", default_lookback_days),
            automatic_listing=kind == "website",
        )

    @property
    def uses_browser(self) -> bool:
        # 兼容早期使用 article_path 表示网页渠道的内联配置。
        return self.kind == "website" or (not self.kind and bool(self.article_path))


def website_channel_ids(feeds) -> set[str]:
    """Identify website rows in the storage shared with RSS feeds."""
    return {
        feed["id"] for feed in feeds
        if feed.get("id") and (feed.get("kind") == "website" or not feed.get("kind") and feed.get("article_path"))
    }
