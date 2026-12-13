import json
import unittest
from datetime import datetime
from unittest.mock import Mock, call
from zoneinfo import ZoneInfo

from trendradar.crawler.agent_browser import BrowserError
from trendradar.crawler.agent_browser.archive import collect_archive


LISTING = "https://example.org/releases/"
NOW = datetime(2026, 12, 12, 20, tzinfo=ZoneInfo("Asia/Shanghai"))


def article_url(path):
    return f"https://example.org/doc/{path}"


def entry(identifier, *, href="", label="", **attributes):
    return {
        "id": identifier, "href": href, "label": label, "kind": "element", "enabled": True,
        "selector": f"#item-{identifier}", "group": [1], "in_scope": True,
        "selected": False, "markup": "a", "landmark": "main", "rel": "", "current": "",
        **attributes,
    }


def listing(*entries, url=LISTING):
    return {"url": url, "entries": list(entries)}


def detail(path, title, published, *, has_attachment=False):
    fields = [
        {"id": 1, "kind": "metadata", "value": title, "text": title},
        {"id": 2, "kind": "metadata", "value": published, "text": published},
        {"id": 3, "kind": "node", "selector": "#copy", "text": "原文开头…"},
    ]
    if has_attachment:
        fields.append({"id": 4, "kind": "node", "href": article_url("file?id=4"), "label": "文件", "text": "文件"})
    return {"url": article_url(path), "fields": fields}


def links(*articles, uncertain=(), other=()):
    return {"articles": list(articles), "uncertain": list(uncertain), "other": list(other)}


def next_page(**action):
    return {"next": action or None}


def article(published, *, iso="", body=(3,), attachments=()):
    return {
        "article": True, "title": 1, "published": {"id": 2, "text": published, "iso": iso} if published else None,
        "body": list(body), "attachments": list(attachments),
    }


def model(*responses):
    client = Mock()
    client.chat.side_effect = [json.dumps(response) for response in responses]
    return client


class WebsiteArchiveTests(unittest.TestCase):
    def test_waits_for_articles_when_the_initial_snapshot_only_has_navigation(self):
        browser = Mock(timeout=0)
        navigation = entry(1, href="https://example.org/", label="主页")
        browser._read_page.side_effect = [
            listing(navigation),
            listing(navigation, entry(2, href=article_url("x"))),
            detail("x", "标题", "2026-12-10"),
        ]
        browser._run.return_value = {"result": json.dumps(["正文"])}
        client = model(links(other=(1,)), next_page(), links(2, other=(1,)), next_page(), article("2026-12-10"))

        result = collect_archive(browser, LISTING, 7, client=client, now=NOW)

        self.assertTrue(result["complete"])
        self.assertEqual(result["pages_scanned"], 1)
        self.assertEqual([item["title"] for item in result["articles"]], ["标题"])
        browser._navigate.assert_any_call(LISTING)
        self.assertEqual(browser._navigate.call_count, 2)

    def test_model_controls_listing_and_detail_for_one_and_three_calendar_days(self):
        published = ("2026-12-12T10:00:00+08:00", "2026-12-09", "2026-12-09T16:00:00Z", "2026-12-12T23:00:00+08:00")
        for days, titles in ((1, ["今日"]), (3, ["今日", "窗口起点"])):
            with self.subTest(days=days):
                browser = Mock(timeout=0)
                browser._read_page.side_effect = [
                    listing(entry(1, href=article_url("a"), label="甲"), entry(2, href=article_url("b")),
                            entry(3, label="⋯↝"), entry(4, href=article_url("directory"), label="文章汇总"),
                            entry(5, href=article_url("reference"), label="参考资料", group=[2])),
                    listing(entry(1, href=article_url("c")), entry(2, href=article_url("d"))),
                    detail("a", "今日", published[0]), detail("b", "旧文", published[1]),
                    {"url": article_url("directory"), "fields": []},
                    detail("c", "窗口起点", published[2], has_attachment=True), detail("d", "未来", published[3]),
                ]
                browser._run.return_value = {"result": json.dumps(["全部原文\n\n第二段"])}
                client = model(
                    links(1, 2, uncertain=(4,), other=(5,)), next_page(control=3), links(2, uncertain=(1,)), next_page(),
                    article(published[0]), article(published[1]), {"article": False},
                    article(published[2], attachments=(4, 99)), article(published[3]),
                )
                result = collect_archive(browser, LISTING, days, client=client, now=NOW)
                self.assertTrue(result["complete"])
                self.assertEqual((result["pages_scanned"], result["links_found"]), (2, 5))
                self.assertEqual([item["title"] for item in result["articles"]], titles)
                self.assertEqual(result["articles"][0]["content"], "全部原文\n\n第二段")
                self.assertEqual(browser._run.call_args_list[:2], [
                    call("scrollintoview", "#item-3"), call("click", "#item-3"),
                ])
                browser.close.assert_called_once()
                if days == 3:
                    self.assertEqual(result["articles"][1]["attachments"], [
                        {"title": "文件", "url": article_url("file?id=4")},
                    ])

    def test_reports_missing_body_date_and_failed_navigation_with_partial_articles(self):
        browser = Mock(timeout=0)
        first = listing(entry(1, href=article_url("file")), entry(2, href=article_url("no-date")),
                        entry(3, href=article_url("unavailable")), entry(4, label="→"))
        browser._read_page.side_effect = [
            first, first, detail("file", "处罚文书", "2026-12-12", has_attachment=True),
            detail("no-date", "日期缺失", ""),
        ]
        browser._navigate.side_effect = [None, None, None, BrowserError("HTTP 503")]
        client = model(links(1, 2, 3), next_page(control=4), article("2026-12-12", body=(), attachments=(4,)), article(""))

        result = collect_archive(browser, LISTING, 3, client=client, now=NOW)

        self.assertFalse(result["listing_exhausted"])
        self.assertFalse(result["complete"])
        self.assertEqual([error["reason"] for error in result["errors"]], [
            "翻页后列表未更新", "未取得网页正文", "页面未确认原始发布时间", "HTTP 503",
        ])
        self.assertEqual(result["articles"][0]["content"], "")
        self.assertEqual(result["articles"][0]["attachments"][0]["url"], article_url("file?id=4"))

    def test_empty_window_with_an_older_article_is_complete(self):
        browser = Mock(timeout=0)
        browser._read_page.side_effect = [listing(entry(1, href=article_url("older"))), detail("older", "往期文章", "2026-12-08")]

        result = collect_archive(browser, LISTING, 3, client=model(links(1), next_page(), article("2026-12-08")), now=NOW)

        self.assertTrue(result["complete"])
        self.assertEqual(result["start_date"], "2026-12-10")
        self.assertEqual(result["articles"], [])
        browser._run.assert_not_called()

    def test_model_can_choose_the_site_next_url(self):
        page_two = LISTING + "?page=2"
        browser = Mock(timeout=0)
        browser._read_page.side_effect = [
            listing(entry(1, href=article_url("older")), entry(2, href=page_two, rel="next", in_scope=False)),
            listing(entry(1, href=article_url("new")), url=page_two),
            detail("older", "往期文章", "2026-12-08"), detail("new", "今日文章", "2026-12-12"),
        ]
        browser._run.return_value = {"result": json.dumps(["正文"])}
        client = model(links(1), next_page(control=2), links(1), next_page(), article("2026-12-08"), article("2026-12-12"))

        result = collect_archive(browser, LISTING, 1, client=client, now=NOW)

        self.assertTrue(result["complete"])
        self.assertEqual([item["title"] for item in result["articles"]], ["今日文章"])
        self.assertEqual(browser._navigate.call_args_list[1], call(page_two))

    def test_uses_the_date_evidence_and_configured_source_timezone(self):
        for raw, format_string, iso in (
            ("12/09/2026 11:30 AM", "%m/%d/%Y %I:%M %p", "2026-12-12"),
            ("December 9, 2026 at 11:30 AM", "", "2026-12-09T11:30"),
        ):
            with self.subTest(raw=raw):
                browser = Mock(timeout=0)
                browser._read_page.side_effect = [listing(entry(1, href=article_url("x"))), detail("x", "标题", raw)]
                browser._run.return_value = {"result": json.dumps(["正文"])}

                result = collect_archive(
                    browser, LISTING, 3, client=model(links(1), next_page(), article(raw, iso=iso)), now=NOW,
                    article_date_format=format_string, article_timezone="America/New_York",
                )

                self.assertTrue(result["complete"])
                self.assertEqual(result["articles"], [{
                    "title": "标题", "published_at": "2026-12-09T11:30:00-05:00", "url": article_url("x"), "content": "正文",
                }])

    def test_model_must_classify_every_article_candidate(self):
        browser = Mock(timeout=0)
        browser._read_page.return_value = listing(entry(1, href=article_url("x")), entry(2, href=article_url("y")))

        result = collect_archive(browser, LISTING, 1, client=model(links(1), links(1)), now=NOW)

        self.assertFalse(result["complete"])
        self.assertEqual(result["errors"][0]["reason"], "LLM 未逐一判断列表中的所有候选链接")
        browser._navigate.assert_called_once_with(LISTING)

    def test_page_number_form_uses_the_model_identified_page_limit(self):
        browser = Mock(timeout=0)
        group = {"id": 1, "text": "§ 1 of 2", "markup": "nav"}
        first = listing(entry(1, href=article_url("x")), entry(2, label="1", enabled=False),
                        entry(3, kind="input"), entry(4, label="↵"))
        last = listing(entry(1, href=article_url("y")), entry(2, label="2", enabled=False),
                       entry(3, kind="input"), entry(4, label="↵"))
        browser._read_page.side_effect = [
            {**first, "groups": [group]}, {**last, "groups": [{**group, "text": "§ 2 of 2"}]},
            detail("x", "甲", "2026-12-08"), detail("y", "乙", "2026-12-09"),
        ]
        advance = next_page(input=3, submit=4, current=2, limit={"group": 1, "text": "of 2", "total": 2})
        client = model(links(1), advance, links(1), advance,
                       article("2026-12-08"), article("2026-12-09"))

        result = collect_archive(browser, LISTING, 1, client=client, now=NOW)

        self.assertTrue(result["complete"])
        self.assertEqual(result["pages_scanned"], 2)
        self.assertEqual(browser._run.call_args_list, [
            call("scrollintoview", "#item-3"), call("fill", "#item-3", "2"),
            call("scrollintoview", "#item-4"), call("click", "#item-4"),
        ])
        last_request = json.loads(client.chat.call_args_list[3].args[0][1]["content"])
        self.assertEqual(last_request["groups"][0]["text"], "§ 2 of 2")

    def test_rejects_model_navigation_to_another_site_or_a_nonconsecutive_page(self):
        for navigation, controls, reason in (
            ({"control": 2}, [entry(2, href="https://example.net/next")], "分页指向站点之外"),
            ({"control": 2, "current": 3}, [entry(2, label="4"), entry(3, label="1")], "LLM 选择的页码并非紧接当前页"),
        ):
            with self.subTest(navigation=navigation):
                browser = Mock(timeout=0)
                browser._read_page.side_effect = [
                    listing(entry(1, href=article_url("x")), *controls), detail("x", "中文", "2026-12-08"),
                ]

                client = model(links(1), {"next": navigation}, article("2026-12-08"))
                result = collect_archive(browser, LISTING, 1, client=client, now=NOW)

                self.assertFalse(result["complete"])
                self.assertEqual(result["errors"][0]["reason"], reason)
                self.assertEqual(browser._navigate.call_args_list, [call(LISTING), call(article_url("x"))])
                browser._run.assert_not_called()

    def test_declines_to_use_a_date_absent_from_the_selected_evidence(self):
        browser = Mock(timeout=0)
        browser._read_page.side_effect = [
            listing(entry(1, href=article_url("x"))), detail("x", "原文标题", "2026-12-11"),
        ]

        result = collect_archive(browser, LISTING, 1, client=model(links(1), next_page(), article("2026-12-12")), now=NOW)

        self.assertFalse(result["complete"])
        self.assertEqual(result["articles"], [])
        self.assertEqual(result["errors"][0]["reason"], "LLM 引用的发布时间无法在原文中核对")
