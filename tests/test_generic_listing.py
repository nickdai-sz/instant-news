import unittest
from urllib.parse import urlsplit

from trendradar.crawler.agent_browser.listing_records import is_listing_document, page_records
from trendradar.crawler.source import FeedConfig


ENTRY = "https://publisher.example.org/releases"


class GenericListingRecordsTests(unittest.TestCase):
    def setUp(self):
        self.feed = FeedConfig("website", "Publisher", ENTRY, kind="website")

    def read(self, articles=(), *, scope="semantic", html=""):
        return page_records({
            "url": ENTRY,
            "html": html,
            "articles": articles,
            "article_scope": scope,
            "articles_scoped": scope == "semantic",
        }, urlsplit(ENTRY), self.feed)

    def test_keeps_dated_documents_with_original_external_urls(self):
        document = "http://files.example.org/records/1.PDF?version=2"
        records, scoped = self.read([{
            "url": document, "title": "公告补充材料", "published": "2026-12-11",
        }])
        self.assertTrue(scoped)
        self.assertEqual(records, {document: ("公告补充材料", "2026-12-11", False)})

    def test_requires_publication_evidence_for_external_documents(self):
        document = "https://archive.example.net/new.docx"
        external_page = "https://archive.example.net/news"
        records, scoped = self.read([
            {"url": document, "title": "没有日期"},
            {"url": external_page, "title": "外部导航", "published": "2026-12-11"},
        ])
        self.assertFalse(scoped)
        self.assertEqual(records, {})

    def test_preserves_titled_rows_when_their_date_needs_detail_verification(self):
        detail = "https://publisher.example.org/releases/2"
        records, scoped = self.read([{"url": detail, "title": "短讯"}])
        self.assertTrue(scoped)
        self.assertEqual(records, {detail: ("短讯", "", False)})

    def test_does_not_guess_from_navigation_when_listing_groups_are_ambiguous(self):
        html = '<main><h2><a href="/releases/article.html">Visible article link</a></h2></main>'
        records, scoped = self.read(scope="ambiguous", html=html)
        self.assertFalse(scoped)
        self.assertFalse(records)

    def test_does_not_identify_local_or_credentialed_urls_as_documents(self):
        for address in (
            "http://localhost/one.pdf", "https://127.0.0.1/one.pdf",
            "http://[::1]/one.pdf", "https://account@archive.example.com/one.pdf",
        ):
            with self.subTest(address=address):
                self.assertFalse(is_listing_document(address))


if __name__ == "__main__":
    unittest.main()
