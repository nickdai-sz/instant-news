import json
import signal
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from webhook_receiver.__main__ import Inbox
from webhook_receiver.manual import ManualCollection


class ManualCollectionTests(unittest.TestCase):
    def test_distinct_channels_queue_and_run_one_at_a_time(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("webhook_receiver.manual.Thread") as worker,
            patch("webhook_receiver.manual.subprocess.Popen") as popen,
        ):
            inbox_dir = Path(directory)
            collection = ManualCollection(inbox_dir / "config.yaml", inbox_dir)
            popen.return_value.poll.side_effect = [1, 0, 0]

            self.assertEqual(collection.start(8765, "website", "power", "官网")["job"]["state"], "running")
            status = collection.start(8765, "rss", "feed", "订阅")
            self.assertEqual(status["job"]["target_id"], "power")
            self.assertEqual([(job["target_id"], job["state"]) for job in status["queued"]], [("feed", "queued")])
            status = collection.start(8765, "search", "topic", "搜索")
            self.assertEqual([job["target_id"] for job in status["queued"]], ["feed", "topic"])
            self.assertIsNone(collection.start(8765, "website", "power", "官网"))
            self.assertIsNone(collection.start(8765, "rss", "feed", "订阅"))
            self.assertIsNone(collection.start(8765, "all", "", "全部任务"))
            self.assertEqual(popen.call_count, 1)

            run = worker.call_args.kwargs
            run["target"](*run["args"])

            self.assertEqual([call.args[0][-2:] for call in popen.call_args_list], [
                ["--collect-channel", "power"], ["--collect-channel", "feed"], ["--collect-topic", "topic"],
            ])
            status = collection.status()
            self.assertEqual((status["job"]["target_id"], status["job"]["state"]), ("topic", "finished"))
            self.assertEqual(status["queued"], [])
            self.assertEqual([(job["target_id"], job["state"]) for job in status["recent_jobs"]], [
                ("power", "failed"), ("feed", "finished"),
            ])
            self.assertTrue(all(job["tasks"][0]["finished_at"] for job in status["recent_jobs"]))
            self.assertEqual(list(inbox_dir.glob("manual-collection-*.jsonl")), [])

    def test_live_progress_waits_for_complete_records_and_preserves_task_order(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("webhook_receiver.manual.Thread") as worker,
            patch("webhook_receiver.manual.subprocess.Popen") as popen,
        ):
            inbox_dir = Path(directory)
            collection = ManualCollection(inbox_dir / "config.yaml", inbox_dir)
            status = collection.start(8765, "all", "", "全部任务", tasks=[
                {"kind": "rss", "id": "power", "label": "订阅"},
                {"kind": "website", "id": "power", "label": "官网"},
            ])
            initial_tasks = status["job"]["tasks"]
            self.assertEqual([task["state"] for task in initial_tasks], ["pending", "pending"])

            progress = Path(popen.call_args.kwargs["env"]["TRENDRADAR_COLLECTION_PROGRESS"])
            event = {"kind": "website", "id": "power", "label": "官网", "state": "running"}
            started_at = "2026-12-12T09:00:00+00:00"
            started = json.dumps({**event, "updated_at": started_at, "phase": "opening"})
            page_seen = json.dumps({
                **event, "updated_at": "2026-12-12T09:00:02+00:00", "phase": "listing", "pages": 2,
            })
            with progress.open("a", encoding="utf-8") as stream:
                stream.write(started + "\n{malformed}\n" + page_seen[:40])
            live_tasks = collection.status()["job"]["tasks"]
            self.assertEqual([task["kind"] for task in live_tasks], ["rss", "website"])
            self.assertEqual(live_tasks[1]["started_at"], started_at)
            self.assertEqual(live_tasks[1]["phase"], "opening")
            self.assertEqual(initial_tasks[1]["state"], "pending")

            with progress.open("a", encoding="utf-8") as stream:
                stream.write(page_seen[40:] + "\n")
            live_task = collection.status()["job"]["tasks"][1]
            self.assertEqual((live_task["phase"], live_task["pages"]), ("listing", 2))

            popen.return_value.poll.return_value = 1
            run = worker.call_args.kwargs
            run["target"](*run["args"])
            rss, website = collection.status()["job"]["tasks"]
            self.assertEqual((rss["state"], website["state"]), ("skipped", "failed"))
            self.assertIsNone(rss["started_at"])
            self.assertEqual(website["started_at"], started_at)
            self.assertIsNotNone(website["finished_at"])
            self.assertEqual(website["pages"], 2)
            self.assertFalse(progress.exists())

    def test_first_poll_after_exit_preserves_fast_task_start_and_finish(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("webhook_receiver.manual.Thread") as worker,
            patch("webhook_receiver.manual.subprocess.Popen") as popen,
        ):
            inbox_dir = Path(directory)
            collection = ManualCollection(inbox_dir / "config.yaml", inbox_dir)
            collection.start(8765, "search", "power", "搜索")
            progress = Path(popen.call_args.kwargs["env"]["TRENDRADAR_COLLECTION_PROGRESS"])
            event = {"kind": "search", "id": "power", "label": "搜索"}
            started_at = "2026-12-12T09:00:00.101+00:00"
            finished_at = "2026-12-12T09:00:00.102+00:00"

            def finish_process():
                events = [
                    {**event, "state": "running", "updated_at": started_at, "queries": 2, "total_queries": 3},
                    {**event, "state": "partial", "updated_at": finished_at, "items": 7, "error": "查询失败"},
                    {**event, "state": "running", "updated_at": started_at},
                ]
                progress.write_text("".join(json.dumps(record) + "\n" for record in events), encoding="utf-8")
                return 0

            popen.return_value.poll.side_effect = finish_process
            run = worker.call_args.kwargs
            run["target"](*run["args"])
            job = collection.status()["job"]
            self.assertEqual(job["state"], "finished")
            self.assertEqual(job["tasks"], [{
                **event, "state": "partial", "updated_at": finished_at, "started_at": started_at,
                "finished_at": finished_at, "queries": 2, "total_queries": 3, "items": 7, "error": "查询失败",
            }])
            self.assertFalse(progress.exists())

    def test_stop_preserves_finished_tasks_and_counts_in_the_current_batch(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("webhook_receiver.manual.Thread") as worker,
            patch("webhook_receiver.manual.subprocess.Popen") as popen,
        ):
            inbox_dir = Path(directory)
            collection = ManualCollection(inbox_dir / "config.yaml", inbox_dir)
            status = collection.start(8765, "all", "", "全部任务", tasks=[
                {"kind": "website", "id": "done", "label": "已执行"},
                {"kind": "website", "id": "active", "label": "执行中"},
                {"kind": "search", "id": "later", "label": "计划中"},
            ])
            job_id = status["job"]["id"]
            process = popen.return_value
            process.poll.side_effect = [None, 143]
            progress = Path(popen.call_args.kwargs["env"]["TRENDRADAR_COLLECTION_PROGRESS"])
            events = [
                {"id": "done", "kind": "website", "state": "running"},
                {"id": "done", "kind": "website", "state": "finished", "items": 3},
                {"id": "active", "kind": "website", "state": "running", "pages": 2, "items": 1},
            ]
            progress.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")

            self.assertIsNone(collection.stop("stale-job"))
            process.terminate.assert_not_called()
            self.assertEqual(collection.stop(job_id)["job"]["state"], "stopping")
            self.assertEqual(collection.stop(job_id)["job"]["state"], "stopping")
            self.assertIsNone(collection.start(8765, "website", "other", "其他官网"))
            process.terminate.assert_called_once_with()
            run = worker.call_args.kwargs
            run["target"](*run["args"])

            job = collection.stop(job_id)["job"]
            self.assertEqual(job["state"], "stopped")
            done, active, later = job["tasks"]
            self.assertEqual((done["state"], done["items"]), ("finished", 3))
            self.assertEqual((active["state"], active["pages"], active["items"]), ("stopped", 2, 1))
            self.assertTrue(active["started_at"] and active["finished_at"])
            self.assertEqual(later["state"], "skipped")
            self.assertIsNone(later["started_at"])
            self.assertFalse(progress.exists())

    def test_stopping_a_single_job_cancels_queued_jobs_and_forces_a_stuck_worker(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("webhook_receiver.manual.Thread") as worker,
            patch("webhook_receiver.manual.subprocess.Popen") as popen,
            patch("webhook_receiver.manual.STOP_GRACE_SECONDS", 0),
            patch.object(ManualCollection, "_kill_worker") as kill_worker,
        ):
            inbox_dir = Path(directory)
            collection = ManualCollection(inbox_dir / "config.yaml", inbox_dir)
            job_id = collection.start(8765, "website", "power", "官网")["job"]["id"]
            collection.start(8765, "rss", "feed", "订阅")
            collection.start(8765, "search", "topic", "搜索")
            popen.return_value.poll.side_effect = [None, None, -signal.SIGTERM]
            stopping = collection.stop(job_id)
            self.assertEqual(stopping["queued"], [])
            self.assertEqual(
                [(job["target_id"], job["state"], job["tasks"][0]["state"], job["stopped_by"])
                 for job in stopping["recent_jobs"]],
                [("feed", "stopped", "skipped", job_id), ("topic", "stopped", "skipped", job_id)],
            )
            run = worker.call_args.kwargs
            run["target"](*run["args"])
            kill_worker.assert_called_once_with(popen.return_value)
            self.assertEqual(popen.call_count, 1)
            self.assertEqual(collection.status()["job"]["state"], "stopped")

    def test_stop_declines_if_the_worker_has_already_exited(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("webhook_receiver.manual.Thread") as worker,
            patch("webhook_receiver.manual.subprocess.Popen") as popen,
        ):
            inbox_dir = Path(directory)
            collection = ManualCollection(inbox_dir / "config.yaml", inbox_dir)
            job_id = collection.start(8765, "website", "power", "官网")["job"]["id"]
            popen.return_value.poll.return_value = 0
            self.assertIsNone(collection.stop(job_id))
            run = worker.call_args.kwargs
            run["target"](*run["args"])
            self.assertEqual(collection.status()["job"]["state"], "finished")
            popen.return_value.terminate.assert_not_called()


class InboxDedupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "inbox.db"

    def test_title_or_url_dedups_across_batches_and_preserves_first_title(self):
        inbox = Inbox(self.path)
        self.assertEqual(inbox.save("储能：ＡＢＣ，投产！2026", "首次收录", "https://example.org/one"), (1, 1, 0))
        self.assertEqual(inbox.save("储能 abc 投产 2026", "转载", "https://other.org/two"), (None, 0, 1))
        self.assertEqual(inbox.save("改版标题", "跟踪链接", "https://EXAMPLE.org/one?utm_source=mailer#top"), (None, 0, 1))
        self.assertEqual(inbox.save("另外的标题", "别名的同一链接", "https://other.org/two"), (None, 0, 1))
        self.assertEqual(inbox.save("储能 ABC 投产 2027", "另一年的文章", "https://example.org/three"), (2, 1, 0))
        self.assertEqual(inbox.search("首次收录", 1)["items"][0]["title"], "储能：ＡＢＣ，投产！2026")

    def test_mixed_markdown_batch_keeps_new_articles_only(self):
        inbox = Inbox(self.path)
        inbox.save("储能，市场", "正文", "https://example.org/original")
        content = (
            "**总新闻：** 3 条\n"
            "  1. [渠道甲] 🆕 [储能市场！](https://publisher.org/news)\n"
            "     作者：无效\n"
            "     摘要：旧摘要\n\n"
            "  2. [渠道乙] 🆕 [核电项目 [二期]](https://example.org/news/(two)) **[1]**\r\n"
            "     摘要：新摘要\n"
            "  3. [其他标题](https://example.org/news/(two))\n"
        )
        self.assertEqual(inbox.save("增量分析", content), (2, 1, 2))
        self.assertEqual(inbox.save("增量分析", content), (None, 0, 3))
        visible = inbox.search("", 1)["items"][0]["content"]
        self.assertIn("本批次去重后收录 1 条", visible)
        self.assertIn("核电项目 [二期]", visible)
        self.assertIn("新摘要", visible)
        self.assertNotIn("旧摘要", visible)
        self.assertNotIn("其他标题", visible)

    def test_website_report_keeps_distinct_urls_and_marks_website_provenance(self):
        inbox = Inbox(self.path)
        content = (
            "📰 **网页采集** (共 3 条)\n"
            "📌 [1/1] **披露来源** : 3 条\n\n"
            "  1. [披露来源] 🆕 [披露文件](https://example.org/one.pdf)\n"
            "  2. [披露来源] 🆕 [披露文件](https://example.org/two.pdf)\n"
            "  3. [披露来源] [重复通知](https://example.org/one.pdf?utm_source=mailer)\n"
            "📰 **RSS 订阅统计** (共 2 条)\n"
            "  1. [披露文件](https://example.org/feed/one)\n"
            "  2. [披露文件](https://example.org/feed/two)\n"
        )

        self.assertEqual(inbox.save("增量更新", content), (1, 3, 2))
        self.assertEqual(inbox.save("增量更新", content), (None, 0, 5))
        receipt = inbox.search("", 1)["items"][0]
        lines = receipt["content"].split("\n")
        annotated = [(badge["method"], lines[badge["line"]]) for badge in receipt["article_badges"]]
        self.assertEqual([method for method, _ in annotated], ["website", "website", "rss"])
        self.assertEqual([line.split("https://example.org/")[1] for _, line in annotated], [
            "one.pdf)", "two.pdf)", "feed/one)",
        ])

    def test_history_is_indexed_and_hidden_without_deleting_original_receipts(self):
        original = "  1. [电网：升级](https://example.org/one)\n"
        duplicate = "  1. [电网升级](https://other.org/two)\n"
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE deliveries (id INTEGER PRIMARY KEY, received_at TEXT, title TEXT, content TEXT)")
            db.executemany("INSERT INTO deliveries VALUES (?, ?, ?, ?)", [
                (1, "2026-12-07T13:00:00+08:00", "第一批", original),
                (2, "2026-12-07T13:01:00+08:00", "第二批", duplicate),
            ])
        inbox = Inbox(self.path)
        self.assertEqual(inbox.search("", 1)["total"], 1)
        self.assertEqual(inbox.search("第二批", 1)["total"], 0)
        self.assertEqual(inbox.save("新标题", "正文", "https://other.org/two"), (None, 0, 1))
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT content FROM deliveries WHERE id = 2").fetchone()[0], duplicate)
        self.assertEqual(Inbox(self.path).search("", 1)["items"][0]["content"], original)

    def test_concurrent_retries_insert_once(self):
        inbox = Inbox(self.path)
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: inbox.save("储能投产", "内容", "https://example.org/new"), range(12)))
        self.assertEqual(sum(accepted for _, accepted, _ in results), 1)
        self.assertEqual(inbox.search("", 1)["total"], 1)

    def test_distinct_reports_without_article_rows_remain_available(self):
        inbox = Inbox(self.path)
        self.assertEqual(inbox.save("增量分析", "**总新闻：** 0 条\n业务提示一"), (1, 1, 0))
        self.assertEqual(inbox.save("增量分析", "**总新闻：** 0 条\n业务提示二"), (2, 1, 0))

    def test_article_badges_follow_visible_lines_and_keep_the_original_method(self):
        channels = self.path.with_name("channels.json")
        site = {
            "id": "power", "name": "能源站", "kind": "website", "category": "能源",
            "homepage": "https://power.example/",
            "url": "https://power.example/news", "article_path": "/news/.+",
        }
        channels.write_text(json.dumps({"version": 1, "channels": [site]}))
        historical = (
            "📊 **热点新闻统计** (共 1 条)\n"
            "  1. [早报](https://example.org/before)\n"
        )
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE deliveries (id INTEGER PRIMARY KEY, received_at TEXT, title TEXT, content TEXT)")
            db.execute("INSERT INTO deliveries VALUES (1, '2026-12-07', '历史记录', ?)", (historical,))
        inbox = Inbox(self.path, channels)
        batch = (
            "📰 **RSS 本次新增** (共 3 条)\n"
            "**能源站** (1 条):\n"
            "  1. [电价公告](https://power.example/news/one)\n"
            "**电力通讯** (2 条):\n"
            "  1. [早报](https://example.org/before)\n"
            "  2. [电网投资](https://example.org/feed)\n"
            "🔍 **联网搜索结果** (共 1 条)\n"
            "  1. [能源站] [全球电价](https://power.example/news/two)\n"
        )
        self.assertEqual(inbox.save("增量分析", batch), (2, 3, 1))
        sites_as_rss = {"version": 1, "channels": [{**site, "kind": "rss"}]}
        channels.write_text(json.dumps(sites_as_rss))
        latest, old = Inbox(self.path, channels).search("", 1)["items"]
        self.assertEqual([entry["method"] for entry in old["article_badges"]], ["hotlist"])
        self.assertEqual([entry["method"] for entry in latest["article_badges"]], ["website", "rss", "search"])
        lines = latest["content"].split("\n")
        annotated = [lines[entry["line"]] for entry in latest["article_badges"]]
        self.assertEqual([item.split("](")[0].split("[")[-1] for item in annotated], ["电价公告", "电网投资", "全球电价"])

    def test_standalone_payload_can_specify_a_method(self):
        inbox = Inbox(self.path)
        inbox.save("市场观察", "上月电力交易", "https://example.org/search", "search")
        self.assertEqual(inbox.search("", 1)["items"][0]["article_badges"], [{"line": None, "method": "search"}])


if __name__ == "__main__":
    unittest.main()
