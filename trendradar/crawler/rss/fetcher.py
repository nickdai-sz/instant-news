# coding=utf-8
"""
RSS 抓取器

负责从配置的 RSS 源抓取数据并转换为标准格式
"""

import time
import random
import re
from datetime import date, datetime
from typing import List, Dict, Optional, Tuple
from urllib.parse import urlsplit

import requests

from trendradar.core.collection_progress import report_task
from trendradar.core.publication_window import DEFAULT_LOOKBACK_DAYS, PublicationWindow
from trendradar.core.visit_budget import DEFAULT_MAX_VISITS, CountedSession, VisitBudget, validate_max_visits
from trendradar.storage.base import RSSItem, RSSData
from trendradar.utils.time import get_configured_time, DEFAULT_TIMEZONE

from ..source import FeedConfig as RSSFeedConfig
from .parser import RSSParser


class RSSFetcher:
    """RSS 抓取器"""

    def __init__(
        self,
        feeds: List[RSSFeedConfig],
        request_interval: int = 2000,
        timeout: int = 15,
        use_proxy: bool = False,
        proxy_url: str = "",
        timezone: str = DEFAULT_TIMEZONE,
        freshness_enabled: bool = True,
        default_max_age_days: int = 3,
        require_publication_date: bool = False,
        browser_config: Optional[Dict] = None,
        skip_before_date: Optional[date] = None,
        default_max_visits: int = DEFAULT_MAX_VISITS,
        pagination_ai_config: Optional[Dict] = None,
    ):
        """
        初始化抓取器

        Args:
            feeds: RSS 源配置列表
            request_interval: 请求间隔（毫秒）
            timeout: 请求超时（秒）
            use_proxy: 是否使用代理
            proxy_url: 代理 URL
            timezone: 时区配置（如 'Asia/Shanghai'）
            freshness_enabled: 是否启用新鲜度过滤
            default_max_age_days: 默认最大文章年龄（天）
        """
        self.feeds = [f for f in feeds if f.enabled]
        self.request_interval = request_interval
        self.timeout = timeout
        self.use_proxy = use_proxy
        self.proxy_url = proxy_url
        self.timezone = timezone
        self.freshness_enabled = freshness_enabled
        self.default_max_age_days = default_max_age_days
        self.default_max_visits = validate_max_visits(default_max_visits)
        self.visit_stats: dict[tuple[str, str], dict] = {}

        self.parser = RSSParser(require_publication_date=require_publication_date)
        self.session = self._create_session()
        self.browser = None
        browser_feeds = [feed for feed in self.feeds if feed.uses_browser]
        if not browser_feeds:
            return

        from ..agent_browser import AgentBrowser

        browser_config = browser_config or {}
        browser_hosts = [host for feed in browser_feeds if (host := urlsplit(feed.url).hostname)]
        resource_hosts = tuple(dict.fromkeys(host for feed in browser_feeds for host in feed.browser_resource_hosts))
        pagination_decider = None
        listing_decider = None
        if pagination_ai_config and pagination_ai_config.get("MODEL"):
            from trendradar.ai.client import AIClient
            from ..agent_browser.archive_llm import choose_listing, choose_next

            client = AIClient(pagination_ai_config)

            def pagination_decider(page):
                return choose_next(client, page)

            def listing_decider(page):
                return choose_listing(client, page)

        self.browser = AgentBrowser(
            binary=browser_config.get("binary", "agent-browser"),
            executable=browser_config.get("executable", ""),
            timeout=browser_config.get("timeout", 12),
            interval=browser_config.get("interval", 2),
            hosts=browser_hosts,
            resource_hosts=resource_hosts,
            network_policy=browser_config.get("network_policy", "public"),
            dns_providers=browser_config.get("dns_providers"),
            default_timezone=self.timezone,
            skip_before_date=skip_before_date,
            pagination_decider=pagination_decider,
            listing_decider=listing_decider,
        )

    def _create_session(self) -> requests.Session:
        """创建请求会话"""
        session = CountedSession()
        session.headers.update({
            "User-Agent": "TrendRadar/2.0 RSS Reader (https://github.com/trendradar)",
            "Accept": "application/feed+json, application/json, application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        })

        if self.use_proxy and self.proxy_url:
            session.proxies = {
                "http": self.proxy_url,
                "https": self.proxy_url,
            }

        return session

    def fetch_feed(self, feed: RSSFeedConfig, *, now: Optional[datetime] = None) -> Tuple[List[RSSItem], Optional[str]]:
        """
        抓取单个 RSS 源

        Args:
            feed: RSS 源配置

        Returns:
            (条目列表, 错误信息) 元组
        """
        mode = "Agent Browser" if feed.uses_browser else "RSS"
        kind = "website" if feed.uses_browser else "rss"
        budget = VisitBudget(feed.max_visits if feed.max_visits is not None else self.default_max_visits)
        items = []
        completed = False
        progress_error = None
        try:
            now = now or get_configured_time(self.timezone)
            window = PublicationWindow.recent(feed.lookback_days, now) if feed.lookback_days is not None else None
            with budget.activate():
                if feed.uses_browser:
                    parsed_items = self.browser.fetch(feed, window=window, budget=budget)
                else:
                    parsed_items = self._fetch_rss(feed)
                    if window:
                        parsed_items = [item for item in parsed_items if window.includes(item.published_at)]
            if feed.max_items > 0:
                parsed_items = parsed_items[:feed.max_items]
            crawl_time = now.strftime("%H:%M")
            items = [
                RSSItem(
                    title=parsed.title, feed_id=feed.id, feed_name=feed.name, url=parsed.url,
                    guid=parsed.guid or "", published_at=parsed.published_at or "",
                    summary=parsed.summary or "", author=parsed.author or "", content=parsed.content,
                    crawl_time=crawl_time, first_time=crawl_time, last_time=crawl_time,
                )
                for parsed in parsed_items
            ]
            print(f"[{mode}] {feed.name}: 获取 {len(items)} 条")
            listing_error = self.browser.listing_error if feed.uses_browser else None
            progress_error = listing_error or (budget.limit_message if budget.stopped else None)
            completed = True
            return items, progress_error
        except (requests.RequestException, ValueError) as error:
            print(f"[{mode}] {feed.name}: {error}")
            if isinstance(error, requests.RequestException):
                if error.response is not None:
                    progress_error = f"RSS 访问失败（HTTP {error.response.status_code}）"
                else:
                    progress_error = "RSS 请求超时" if isinstance(error, requests.Timeout) else "RSS 请求失败"
            else:
                progress_error = str(error) or "采集失败"
            return [], str(error)
        except Exception:
            progress_error = "采集任务遇到意外错误"
            raise
        finally:
            self.visit_stats[(kind, feed.id)] = budget.summary()
            status = f"，{budget.limit_message}" if budget.stopped else ""
            print(f"[访问] {feed.name}: {budget.count}/{budget.limit}{status}")
            if completed or progress_error:
                state = "partial" if progress_error and items else "failed" if progress_error else "finished"
                fields = {"items": len(items), "visits": budget.count}
                if completed and feed.uses_browser and self.browser.listing_stop_reason:
                    fields["stop_reason"] = self.browser.listing_stop_reason
                if progress_error:
                    fields["error"] = re.sub(r"https?://[^\s]+", "[网址]", progress_error)[:240]
                report_task(kind, feed.id, feed.name, state, **fields)

    def _fetch_rss(self, feed):
        parser = self.parser
        if feed.lookback_days is not None and not parser.require_publication_date:
            parser = RSSParser(require_publication_date=True)
        # 瞬时请求故障只额外尝试一次，不提前重试带 Retry-After 的响应。
        for attempt in range(2):
            try:
                response = self.session.get(feed.url, timeout=self.timeout)
                response.raise_for_status()
                return parser.parse(response.text, feed.url)
            except requests.RequestException as error:
                response = error.response
                retryable = (
                    isinstance(error, (requests.Timeout, requests.ConnectionError))
                    and not isinstance(error, requests.exceptions.SSLError)
                ) or (response is not None and response.status_code in {408, 500, 502, 503, 504})
                if not retryable or attempt == 1 or (response is not None and "Retry-After" in response.headers):
                    raise

    def fetch_all(self) -> RSSData:
        """
        抓取所有 RSS 源

        Returns:
            RSSData 对象
        """
        all_items: Dict[str, List[RSSItem]] = {}
        id_to_name: Dict[str, str] = {}
        failed_ids: List[str] = []
        self.visit_stats.clear()

        # 使用配置的时区
        now = get_configured_time(self.timezone)
        crawl_time = now.strftime("%H:%M")
        crawl_date = now.strftime("%Y-%m-%d")

        print(f"[采集] 开始抓取 {len(self.feeds)} 个渠道")

        try:
            prev_host = None
            for feed in self.feeds:
                kind = "website" if feed.uses_browser else "rss"
                report_task(kind, feed.id, feed.name, "running", phase="opening" if feed.uses_browser else "rss")
                curr_host = (urlsplit(feed.url).hostname or "").lower()
                if not feed.uses_browser and curr_host and curr_host == prev_host and self.request_interval > 0:
                    interval = self.request_interval / 1000
                    time.sleep(interval + random.uniform(-0.2, 0.2) * interval)
                items, error = self.fetch_feed(feed, now=now)
                prev_host = curr_host
                id_to_name[feed.id] = feed.name
                if error:
                    failed_ids.append(feed.id)
                if items or not error:
                    all_items[feed.id] = items
        finally:
            if self.browser:
                self.browser.close()
            self.session.close()

        total_items = sum(len(items) for items in all_items.values())
        successful = len(self.feeds) - len(failed_ids)
        print(f"[采集] 抓取完成: {successful} 个源成功, {len(failed_ids)} 个未完整采集, 共 {total_items} 条")

        return RSSData(
            date=crawl_date,
            crawl_time=crawl_time,
            items=all_items,
            id_to_name=id_to_name,
            failed_ids=failed_ids,
            visit_stats=self.visit_stats.copy(),
        )

    @classmethod
    def from_config(cls, config: Dict) -> "RSSFetcher":
        """
        从配置字典创建抓取器

        Args:
            config: 配置字典，格式如下：
                {
                    "enabled": true,
                    "request_interval": 2000,
                    "freshness_filter": {
                        "enabled": true,
                        "max_age_days": 3
                    },
                    "feeds": [
                        {"id": "hacker-news", "name": "Hacker News", "url": "...", "max_age_days": 1}
                    ]
                }

        Returns:
            RSSFetcher 实例
        """
        # 读取新鲜度过滤配置
        freshness_config = config.get("freshness_filter", {})
        freshness_enabled = freshness_config.get("enabled", True)  # 默认启用
        default_max_age_days = freshness_config.get("max_age_days", 3)  # 默认3天

        feeds = []
        for feed_config in config.get("feeds", []):
            # 读取并验证单个 feed 的 max_age_days（可选）
            max_age_days_raw = feed_config.get("max_age_days")
            max_age_days = None
            if max_age_days_raw is not None:
                try:
                    max_age_days = int(max_age_days_raw)
                    if max_age_days < 0:
                        feed_id = feed_config.get("id", "unknown")
                        print(f"[警告] RSS feed '{feed_id}' 的 max_age_days 为负数，将使用全局默认值")
                        max_age_days = None
                except (ValueError, TypeError):
                    feed_id = feed_config.get("id", "unknown")
                    print(f"[警告] RSS feed '{feed_id}' 的 max_age_days 格式错误：{max_age_days_raw}")
                    max_age_days = None

            feed = RSSFeedConfig.from_channel(feed_config, default_lookback_days=None)
            feed.max_age_days = max_age_days
            if feed.automatic_listing and feed.lookback_days is None:
                feed.lookback_days = config.get("default_lookback_days", DEFAULT_LOOKBACK_DAYS)
            if feed.id and feed.url:
                feeds.append(feed)

        return cls(
            feeds=feeds,
            request_interval=config.get("request_interval", 2000),
            timeout=config.get("timeout", 15),
            use_proxy=config.get("use_proxy", False),
            proxy_url=config.get("proxy_url", ""),
            timezone=config.get("timezone", DEFAULT_TIMEZONE),
            freshness_enabled=freshness_enabled,
            default_max_age_days=default_max_age_days,
            require_publication_date=config.get("daily_admission", False),
            browser_config=config.get("browser"),
            default_max_visits=config.get("default_max_visits", DEFAULT_MAX_VISITS),
        )
