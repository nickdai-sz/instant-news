import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from trendradar.crawler.agent_browser import AgentBrowser, BrowserError, RestrictedPage
from trendradar.crawler.agent_browser.website import (
    discover_article_urls, extract_url_date, parse_article, parse_article_with_reason,
)
from trendradar.crawler.rss.admission import admit_articles, publication_state
from trendradar.crawler.rss.fetcher import RSSFeedConfig, RSSFetcher
from trendradar.crawler.rss.parser import RSSParser
from trendradar.storage.base import RSSData, RSSItem
from trendradar.utils.time import format_iso_time_friendly


ZONE = ZoneInfo("Asia/Shanghai")
DAY = date(2026, 12, 7)
NOW = datetime(2026, 12, 7, 20, tzinfo=ZONE)
RULES = ([{"required": [], "normal": ["储能"], "filter": []}], [], [])


class PublicationDateTests(unittest.TestCase):
    def test_uses_shanghai_natural_day(self):
        cases = {
            "2026-12-06T15:59:59+00:00": "other_day",
            "2026-12-06T16:00:00+00:00": "today",
            "2026-12-07T11:59:59+00:00": "today",
            "2026-12-07T12:00:01+00:00": "future",
            "2026-12-07T16:00:00+00:00": "other_day",
            "2026-12-07": "today",
            "2026-12-06": "other_day",
            "": "missing_date",
            "2026-02-30": "missing_date",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(publication_state(source, DAY, NOW, ZONE), expected)

    def test_atom_updated_only_is_not_publication_date(self):
        feed = """<feed xmlns="http://www.w3.org/2005/Atom">
            <title>Updates</title>
            <entry><title>Article</title><id>article</id>
                <link href="https://example.org/news/one"/>
                <updated>2026-12-07T09:00:00Z</updated>
            </entry></feed>"""
        self.assertIsNone(RSSParser(require_publication_date=True).parse(feed)[0].published_at)
        self.assertTrue(RSSParser().parse(feed)[0].published_at)

    def test_date_only_display_does_not_add_a_time(self):
        self.assertEqual(format_iso_time_friendly("2026-12-07", ZONE.key), "12-07")
        self.assertEqual(format_iso_time_friendly("2026-12-07", ZONE.key, include_date=False), "")

    def test_browser_discovery_uses_same_origin_and_release_path(self):
        html = """<a href="/news/first?utm_source=x">储能项目</a>
            <a href="https://external.example/news/second">储能公司</a>
            <a href="/about/third">储能会议</a>
            <a href="/news/fourth">其他内容</a>"""
        self.assertEqual(
            discover_article_urls(html, "https://example.org/releases", r"/news/[^/]+", "储能"),
            ["https://example.org/news/first"],
        )

    def test_automatic_browser_discovery_prioritizes_articles_and_keeps_query_ids(self):
        listing = "https://example.org/news/"
        body = """<nav><a href="/news/about">About our energy news coverage</a></nav>
            <main><a href="?page=2" rel="next">Next page of articles</a>
            <article><h2><a href="/power/expansion">电网扩建新计划</a></h2></article>
            <h2><a href="?id=123">港口储能正式投产</a></h2>
            <a href="/news/report.pdf">储能项目投资报告</a>
            <a href="/site/term/993.html">核能可持续发展论坛</a>
            <a href="https://another.example/news/new">新能源投资项目</a></main>"""
        self.assertEqual(discover_article_urls(body, listing), [
            "https://example.org/power/expansion", "https://example.org/news/?id=123",
        ])

    def test_website_routes_to_browser_with_no_path_rule(self):
        feed = RSSFeedConfig("grid", "电网资讯", "https://example.org/releases/", kind="website")
        fetcher = RSSFetcher([feed])
        article = """<article><h1>电网扩建</h1><div>发布日期：2026年12月7日</div>
            <p>本次公布的电网扩建计划具体说明了建设周期、覆盖范围、投资额以及接入可再生能源的规划安排。</p></article>"""
        listing = '<article><h2><a href="/releases/grid">电网扩建</a></h2></article>'
        with patch.object(fetcher.browser, "_listing_page", return_value={"url": feed.url, "html": listing}), patch.object(
            fetcher.browser, "_page", return_value=("https://example.org/releases/grid", article),
        ), patch.object(fetcher.session, "get") as rss_request:
            items, error = fetcher.fetch_feed(feed)
        self.assertIsNone(error)
        self.assertEqual([(item.title, item.published_at) for item in items], [("电网扩建", "2026-12-07")])
        rss_request.assert_not_called()

    def test_browser_does_not_use_an_explicit_update_time(self):
        html = """<article><h1>储能项目</h1><time itemprop="dateModified"
            datetime="2026-12-07">12 月 7 日更新</time>
            <p>储能项目详细说明，包含项目实施时间、适用范围、投资计划、市场背景和预期的行业影响。</p></article>"""
        self.assertIsNone(parse_article(html, "https://example.org/news/project"))
        result = parse_article(html.replace("dateModified", "datePublished"), "https://example.org/news/project")
        self.assertEqual(result.published_at, "2026-12-07")

    def test_reads_original_publication_metadata_and_author(self):
        html = """<head><meta name="firstpublishedtime" content="2026-12-07-11:10:00">
            <meta name="lastmodifiedtime" content="2026-12-07-17:10:00">
            <meta name="author" content="王敏">
            <meta name="description" content="本次会议发布电价政策和适用范围。"></head>
            <h1 id="ti">电价政策发布</h1>"""
        item = parse_article(html, "https://example.org/news/policy", ZONE.key)
        self.assertEqual((item.title, item.published_at, item.author), (
            "电价政策发布", "2026-12-07T11:10:00+08:00", "王敏",
        ))

    def test_auto_parses_body_time_element_and_requires_format_for_ambiguous_slash_date(self):
        body_time = """<article><h1>核电项目</h1><aside><time datetime="2026年12月01日">旧闻</time></aside>
            <time datetime="2026年12月07日">2026年12月07日</time>
            <p>本次公布的核电项目详细介绍了机组容量、建设周期、安全评审进展及并网时间表。</p></article>"""
        self.assertEqual(parse_article(body_time, "https://example.org/news/nuclear").published_at, "2026-12-07")

        us_slash = """<article><h1>CAISO Notice</h1><time datetime="12/03/2026">12/03/2026</time>
            <p>Detailed announcement covering transmission reliability, market dispatch rules, and grid upgrades.</p></article>"""
        self.assertIsNone(parse_article(us_slash, "https://example.org/news/caiso"))
        self.assertEqual(
            parse_article(us_slash, "https://example.org/news/caiso", article_date_format="%m/%d/%Y").published_at,
            "2026-12-03",
        )

    def test_browser_defaults_naive_timestamps_to_fetcher_timezone(self):
        listing = '<article><h2><a href="/news/item">电价通知</a></h2></article>'
        naive_article = """<head><meta name="publishdate" content="2026-12-07 09:30:00">
            <meta name="description" content="关于完善分时电价机制与储能调度补偿政策的详细说明。"></head>
            <article><h1>电价通知</h1></article>"""
        utc_article = naive_article.replace("2026-12-07 09:30:00", "2026-12-07T09:30:00+00:00")

        default_feed = RSSFeedConfig("cn", "国内站", "https://example.org/news/", kind="website")
        us_feed = RSSFeedConfig(
            "us", "海外站", "https://example.org/news/", kind="website", article_timezone="America/Los_Angeles",
        )
        fetcher = RSSFetcher([default_feed, us_feed], timezone=ZONE.key)
        with patch.object(fetcher.browser, "_listing_page", return_value={"url": default_feed.url, "html": listing}), patch.object(
            fetcher.browser, "_page", side_effect=[
                ("https://example.org/news/item", naive_article),
                ("https://example.org/news/item", naive_article),
                ("https://example.org/news/item", utc_article),
            ],
        ):
            cn_items, _ = fetcher.fetch_feed(default_feed)
            us_items, _ = fetcher.fetch_feed(us_feed)
            utc_items, _ = fetcher.fetch_feed(default_feed)
        self.assertEqual(cn_items[0].published_at, "2026-12-07T09:30:00+08:00")
        self.assertEqual(us_items[0].published_at, "2026-12-07T09:30:00-08:00")
        self.assertEqual(utc_items[0].published_at, "2026-12-07T09:30:00+00:00")

    def test_automatic_discovery_preserves_dom_order_and_dedups_variants(self):
        listing = "https://example.org/news/"
        html = """<main>
            <article><h2><a href="/news/newest/">12月电价通知</a></h2></article>
            <article><h2><a href="/news/newest">12月电价通知</a></h2></article>
            <article><h2><a href="/news/older">这是一条发布时间更早但是标题非常非常长的新闻公告用来验证不会被提权</a></h2></article>
            <article><h2><a href="/news/view?id=99&amp;utm_source=home">储能并网细则发布</a></h2></article>
            <article><h2><a href="/news/view?id=99&amp;ref=top">储能并网细则发布</a></h2></article>
            <a href="/category/energy/solar">光伏行业分类专题页面链接</a>
            <a href="/news/page/2">下一页更多能源资讯列表</a>
        </main>"""
        self.assertEqual(discover_article_urls(html, listing), [
            "https://example.org/news/view?id=99",
            "https://example.org/news/newest/",
            "https://example.org/news/older",
        ])

    def test_path_pattern_demotes_chrome_links_and_keeps_article_query_ids(self):
        listing = "https://example.org/news/"
        html = """<aside><a href="/news/hot">热门旧文</a></aside>
            <main>
                <a href="/news/fresh">最新政策</a>
                <a href="/news/detail.jsp?id=42&amp;utm_source=x">详情公告</a>
                <a href="/news/hot">热门旧文</a>
            </main>"""
        self.assertEqual(
            discover_article_urls(html, listing, r"/news/[^/]+"),
            [
                "https://example.org/news/fresh",
                "https://example.org/news/detail.jsp?id=42",
                "https://example.org/news/hot",
            ],
        )

    def test_body_scope_resets_and_ignores_script_style_and_flushes_unclosed_paragraphs(self):
        html = """<html><head>
            <script type="application/ld+json; charset=utf-8">
                {"@type": "PressRelease", "headline": "   ", "datePublished": " ", "description": " "}
            </script>
            <meta name="author" content=" &lt;b&gt;张华&lt;/b&gt; ">
        </head><body>
            <div class="article_con">
                <h1>电网调度<style>.x{display:none}</style>新规</h1>
                <div>更新时间：2026-12-08</div>
                <div><span>发布时间：</span><span>2026-12-07&nbsp;09:15</span></div>
                <p>第一段未闭合的正文内容介绍<script>alert("noise")</script>全国电网调度与储能协同机制。
                <p>第二段补充说明执行周期与考核口径。</p>
            </div>
            <div class="footer"><time datetime="2026-12-01">页脚</time><p>版权所有未经许可禁止转载这段很长的免责声明文本。</p></div>
        </body></html>"""
        item, reason = parse_article_with_reason(html, "https://example.org/news/1", ZONE.key)
        self.assertEqual(reason, "")
        self.assertEqual(item.title, "电网调度新规")
        self.assertEqual(item.published_at, "2026-12-07T09:15:00+08:00")
        self.assertIn("第一段未闭合的正文内容介绍", item.summary)
        self.assertNotIn("alert", item.summary)
        self.assertNotIn("版权所有", item.summary)
        self.assertEqual(item.author, "张华")

    def test_skips_non_date_time_and_handles_inline_chinese_metadata_and_generic_page(self):
        html = """<section class="custom-wrapper">
            <h1>光伏装机统计</h1>
            <time datetime="PT5M">5 min read</time>
            <div>发布时间：2026.12.7\xa008:05 来源：国家能源局</div>
            <p>今年前十一个月全国新增光伏并网容量保持稳步增长态势。</p>
        </section>"""
        item = parse_article(html, "https://example.org/news/pv", ZONE.key)
        self.assertEqual(item.published_at, "2026-12-07T08:05:00+08:00")
        self.assertEqual(item.title, "光伏装机统计")

        missing_date, reason = parse_article_with_reason(
            "<article><h1>无日期文章</h1><p>这是一段足够长的中文正文摘要内容用于测试诊断信息。</p></article>",
            "https://example.org/news/nodate",
        )
        self.assertIsNone(missing_date)
        self.assertEqual(reason, "缺少发布日期")

        bad_date, reason = parse_article_with_reason(
            '<article><h1>怪日期</h1><time datetime="12/03/2026">x</time><p>这是一段足够长的中文正文摘要内容。</p></article>',
            "https://example.org/news/baddate",
        )
        self.assertIsNone(bad_date)
        self.assertEqual(reason, "日期无法解析(12/03/2026)")

    def test_extract_url_date_and_skips_stale_candidates_without_error(self):
        self.assertEqual(extract_url_date("https://www.nea.gov.cn/20261125/abc/c.html"), date(2026, 11, 25))
        self.assertEqual(extract_url_date("https://www.ndrc.gov.cn/xxgk/202608/t20260803_12345.html"), date(2026, 8, 3))
        self.assertEqual(extract_url_date("https://overview.cneeex.com/c/2026-12-01/99.shtml"), date(2026, 12, 1))
        self.assertIsNone(extract_url_date("https://www.iea.org/news/world-energy-outlook-2025-10-01-summary"))
        self.assertIsNone(extract_url_date("https://example.org/20260230/invalid/c.html"))

        feed = RSSFeedConfig("ndrc", "发改委", "https://example.org/tz/", kind="website", article_path=r"/tz/\d{6}/t\d{8}_\d+\.html")
        fetcher = RSSFetcher([feed], skip_before_date=date(2026, 12, 5))
        listing = '<a href="/tz/202608/t20260803_1.html">旧通知</a>'
        with patch.object(fetcher.browser, "_listing_page", return_value={"url": feed.url, "html": listing}), patch.object(
            fetcher.browser, "_page",
        ) as page_mock:
            items, error = fetcher.fetch_feed(feed)
        self.assertIsNone(error)
        self.assertEqual(items, [])
        page_mock.assert_not_called()

    def test_browser_handles_malformed_payloads_www_redirects_chinese_waf_and_retries(self):
        browser = AgentBrowser("agent-browser", hosts=["example.org"], interval=0)
        self.assertEqual(browser.hosts, "example.org,www.example.org")

        with patch.object(browser, "_run", side_effect=[
            BrowserError("Navigation failed: net::ERR_NETWORK_CHANGED"),
            {"url": "https://www.example.org/news/"},
            {"result": json.dumps({"url": "https://www.example.org/news/", "title": "News", "status": 200, "html": "<html/>"})},
        ]), patch("trendradar.crawler.agent_browser.browser.time.sleep"):
            final_url, html = browser._page("https://example.org/news/")
        self.assertEqual((final_url, html), ("https://www.example.org/news/", "<html/>"))

        with patch.object(browser, "_run", side_effect=[
            {"url": "https://example.org/news/"},
            {"result": json.dumps({"url": "https://example.org/news/", "title": None, "status": 200})},
        ]):
            with self.assertRaises(BrowserError):
                browser._page("https://example.org/news/")

        with patch.object(browser, "_run", side_effect=[
            {"url": "https://example.org/news/"},
            {"result": json.dumps({"url": "https://example.org/news/", "title": "安全验证 - 请完成人机验证", "status": 200, "html": "<html/>"})},
        ]):
            with self.assertRaises(RestrictedPage):
                browser._page("https://example.org/news/")

        with patch.object(browser, "_run", return_value={"url": "https://evil.example/phish"}):
            with self.assertRaises(RestrictedPage):
                browser._page("https://example.org/news/")

        browser.close()

    def test_fetcher_handles_missing_host_and_from_config_forwards_browser_options(self):
        bad_feed = RSSFeedConfig("bad", "Bad", "not-a-url", kind="website")
        fetcher = RSSFetcher([bad_feed])
        items, error = fetcher.fetch_feed(bad_feed)
        self.assertEqual(items, [])
        self.assertIn("域名", error)

        configured = RSSFetcher.from_config({
            "daily_admission": True,
            "browser": {"binary": "/custom/agent-browser", "timeout": 20, "interval": 3},
            "feeds": [{"id": "site", "name": "Site", "kind": "website", "url": "https://example.org/news/"}],
        })
        self.assertTrue(configured.parser.require_publication_date)
        self.assertEqual(configured.browser.binary, "/custom/agent-browser")
        self.assertEqual((configured.browser.timeout, configured.browser.interval), (20, 3))


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "decisions.db"
        self.client = Mock(model="test/model")

    def _data(self, *items):
        return RSSData(DAY.isoformat(), "20:00", {"source": list(items)})

    def _item(self, suffix, title="电网项目", summary="新增储能项目", published="2026-12-07T09:00:00Z"):
        return RSSItem(title, "source", url=f"https://example.org/{suffix}", published_at=published, summary=summary)

    def _admit(self, *items):
        batch = self._data(*items)
        stats = admit_articles(batch, self.client, RULES, ZONE.key, NOW, self.db)
        return batch, stats

    def test_only_publishes_ai_accepts_and_reuses_completed_judgments(self):
        self.client.chat.return_value = json.dumps({"items": [
            {"id": 0, "decision": "accept", "reason": "项目"},
            {"id": 1, "decision": "reject", "reason": "广告"},
            {"id": 2, "decision": "review", "reason": "证据有限"},
        ]})
        items = (
            self._item("today"), self._item("reject"), self._item("review"),
            self._item("today?utm_source=example"),
            self._item("old", published="2026-12-06T15:00:00Z"),
            self._item("no-date", published=""), self._item("off-topic", summary="货币市场"),
            self._item("no-summary", summary=""),
        )
        batch, stats = self._admit(*items)
        self.assertEqual([item.url for item in batch.items["source"]], ["https://example.org/today"])
        self.assertEqual((stats["today"], stats["candidates"], stats["reject"], stats["review"]), (6, 3, 1, 1))
        self.assertEqual(len(json.loads(self.client.chat.call_args.args[0][1]["content"])), 3)
        _, second = self._admit(*items)
        self.assertEqual(second["cache_hit"], 3)
        self.client.chat.assert_called_once()

    def test_failed_or_ambiguous_judgments_do_not_enter_storage(self):
        self.client.chat.side_effect = [
            TimeoutError(),
            json.dumps({"items": [
                {"id": 0, "decision": "accept", "reason": "项目"},
                {"id": 0, "decision": "reject", "reason": "广告"},
            ]}),
            json.dumps({"items": [{"id": 0, "decision": "accept", "reason": "项目"}]}),
        ]
        for _ in range(2):
            batch, stats = self._admit(self._item("candidate"))
            self.assertEqual(batch.items["source"], [])
            self.assertEqual(stats["model_pending"], 1)
        batch, _ = self._admit(self._item("candidate"))
        self.assertEqual(batch.get_total_count(), 1)


if __name__ == "__main__":
    unittest.main()
