import tempfile
import unittest
from pathlib import Path

from trendradar.crawler.agent_browser.website import parse_article
from trendradar.crawler.rss.parser import RSSParser
from trendradar.storage.base import RSSData, RSSItem, SearchData, SearchItem
from trendradar.storage.local import LocalStorageBackend
from trendradar.utils.article import article_payload, format_article_text
from webhook_receiver.__main__ import Inbox


class ArticlePushTests(unittest.TestCase):
    def test_website_keeps_article_body_outside_paragraph_tags(self):
        page = """
            <meta name="pubdate" content="2026-12-12">
            <article>
                <h1>电网运行简报</h1>
                <div>作者：编辑部</div>
                <p>这是发布方提供的第一段足够长的电网运行说明。</p>
                <div>详情第二段<br>详情第三段</div>
                <footer>网站版权声明</footer>
            </article>
        """
        item = parse_article(page, "https://example.org/news/1234")
        self.assertEqual(item.author, "编辑部")
        self.assertIn("详情第二段\n\n详情第三段", item.content)
        self.assertNotIn("网站版权声明", item.content)
        self.assertNotIn("详情第三段", item.summary)

    def test_rss_preserves_full_content_but_does_not_assume_summary_is_full_text(self):
        feed = """<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
          <channel><title>Energy</title>
            <item><title>Full</title><link>https://example.org/1</link><description>Summary</description>
              <content:encoded><![CDATA[<p>Paragraph one</p><p>Paragraph two</p>]]></content:encoded></item>
            <item><title>Short</title><link>https://example.org/2</link><description>Snippet</description></item>
          </channel>
        </rss>"""
        full, short = RSSParser().parse(feed)
        self.assertEqual(full.summary, "Summary")
        self.assertEqual(full.content, "Paragraph one\nParagraph two")
        self.assertEqual(short.summary, "Snippet")
        self.assertEqual(short.content, "")

    def test_storage_retains_website_content_and_search_author(self):
        with tempfile.TemporaryDirectory() as root:
            backend = LocalStorageBackend(root)
            date = "2026-12-12"
            rss = RSSItem(title="电网", feed_id="grid", url="https://example.org/1", content="完整正文")
            search = SearchItem(title="搜索结果", topic_id="policies", topic_name="Policy", url="https://example.org/2", author="编辑部")
            try:
                self.assertTrue(backend.save_rss_data(RSSData(date, "10:00", {"grid": [rss]})))
                self.assertTrue(backend.save_search_data(SearchData(date, "10:00", {"policies": [search]})))
                rss.content = ""
                search.author = ""
                self.assertTrue(backend.save_rss_data(RSSData(date, "10:00", {"grid": [rss]})))
                self.assertTrue(backend.save_search_data(SearchData(date, "10:00", {"policies": [search]})))
                self.assertEqual(backend.get_latest_rss_data(date).items["grid"][0].content, "完整正文")
                self.assertEqual(backend.get_latest_search_data(date).items["policies"][0].author, "编辑部")
            finally:
                backend.cleanup()

    def test_structured_inbox_keeps_content_searchable_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as root:
            inbox = Inbox(Path(root) / "inbox.db")
            article = article_payload("储能政策", "https://example.org/1", "能源站", "website", "韩编辑", "概要", "第一段\n\n正文第二段")
            text = format_article_text(article)
            self.assertEqual(inbox.save(article["title"], text, article["url"], article["method"], article)[1:], (1, 0))
            self.assertEqual(inbox.save(article["title"], text, article["url"], article["method"], article)[1:], (0, 1))
            result = inbox.search("正文第二段", 1)["items"][0]
            self.assertEqual(result["article"], article)
            self.assertIn("来源：能源站", result["content"])

    def test_structured_inbox_keeps_same_titled_website_articles_at_distinct_urls(self):
        with tempfile.TemporaryDirectory() as root:
            inbox = Inbox(Path(root) / "inbox.db")
            for url, accepted in (
                ("https://example.org/penalty/1", (1, 0)),
                ("https://example.org/penalty/2", (1, 0)),
                ("https://example.org/penalty/1?utm_source=listing", (0, 1)),
            ):
                article = article_payload("行政处罚决定书", url, "监管机构", "website")
                result = inbox.save(article["title"], format_article_text(article), url, "website", article)
                self.assertEqual(result[1:], accepted)
            self.assertEqual(inbox.search("", 1)["total"], 2)
