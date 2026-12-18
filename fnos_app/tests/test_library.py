import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch
import ssl
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "huangguo" / "app"))
try:
    import hg_core as core
    import hg_library
    import hg_site
finally:
    sys.path.pop(0)


class Client:
    def __init__(self, **modules):
        self.modules = modules
        self.calls = []
        self.details = []

    def module_page(self, module_key, page, sort):
        self.calls.append((module_key, page, sort))
        pages = self.modules.get(module_key, [])
        ids = pages[page - 1] if page <= len(pages) else []
        if isinstance(ids, Exception):
            raise ids
        return [{"id": sid, "ep_count": 2} for sid in ids], {"pages": len(pages)}

    def topics(self):
        return [{"slug": "test"}]

    def topic_page(self, slug, page):
        return [], 1

    def series(self, sid):
        self.details.append(sid)
        return {"title": "detail-%d" % sid, "total": 10, "module": "manju"}


class LibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = tmp.name
        self.lib = core.Library(self.path)

    def reload(self):
        self.lib = core.Library(self.path)
        return self.lib

    def test_legacy_and_cross_module_ids_are_not_boundaries(self):
        self.lib._upsert_series({"id": 8}, "duanju")
        self.lib._upsert_archive({"id": 8})
        self.lib.data["meta"] = {"last_sync_mode": "full", "per_module": {"duanju": {}}}
        self.lib.save()
        client = Client(duanju=[[8], [7]], manju=[[7], [6]], original=[[7], [5]],
                        chigua=[[8], [4]])
        result = self.reload().sync(client, incremental=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["new_series"], result["new_archives"]), (3, 1))
        self.assertEqual(set(self.reload().data["series"]["7"]["modules"]),
                         {"duanju", "manju", "original"})
        self.assertEqual({key: stats["pages_fetched"] for key, stats in result["per_module"].items()},
                         dict.fromkeys(client.modules, 2))
        client.calls.clear()
        self.lib.sync(client, incremental=True)
        self.assertEqual(client.calls, [("duanju", 1, "new"), ("manju", 1, "new"),
                                        ("original", 1, None), ("original", 2, None),
                                        ("chigua", 1, "new")])

    def test_mixed_page_and_detail_membership_do_not_stop_scan(self):
        old = list(range(20, 0, -1))
        client = Client(duanju=[old, [99]], manju=[[12], [11]])
        self.lib.sync(client, incremental=True, with_detail=True)
        client.modules.update(duanju=[[21] + old[:-1], [1], [99]], manju=[[21], [22], [12], [11]])
        result = self.reload().sync(client, incremental=True)
        self.assertTrue(result["ok"], result)
        self.assertIn("22", self.lib.data["series"])
        self.assertEqual(result["per_module"]["duanju"]["pages_fetched"], 2)
        self.assertEqual(result["per_module"]["manju"]["pages_fetched"], 3)

    def test_failure_invalidates_only_affected_boundaries_across_restart(self):
        client = Client(duanju=[[3], [2]], manju=[[6], [5]], chigua=[[4], [3]])
        self.lib.sync(client, incremental=True)
        client.modules.update(duanju=[[7], IOError("page lost")], chigua=[[8], IOError("post lost")])
        result = self.lib.sync(client, incremental=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["failed"], 2)
        self.assertIn("page lost", result["error"])
        self.assertIn("第2页", result["error"])
        self.assertIn("7", self.reload().data["series"])
        client.modules.update(duanju=[[7], [3], [1]], chigua=[[8], [4], [1]])
        result = self.lib.sync(client, incremental=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["per_module"]["manju"]["pages_fetched"], 1)
        self.assertIn("1", self.lib.data["series"])
        self.assertIn("1", self.lib.data["archives"])

    def test_incomplete_pagination_never_establishes_boundary(self):
        for pages in ([[5], [], [1]], [[5], [5], [1]], [[5], [4], [1]]):
            with self.subTest(pages=pages), patch.object(hg_library, "MAX_PAGES_PER_MODULE", 2):
                client = Client(duanju=pages)
                result = self.lib.sync(client, incremental=False)
                self.assertFalse(result["ok"])
                self.assertEqual(result["failed"], 1)
                self.assertTrue(result["error"])
                client.modules["duanju"] = [[5], [1]]
                retry = self.reload().sync(client, incremental=True)
                self.assertEqual(retry["per_module"]["duanju"]["pages_fetched"], 2)
                self.assertTrue(retry["ok"], retry)

    def test_cancelled_module_is_rescanned(self):
        client = Client(duanju=[[2], [1]])
        self.lib.sync(client, incremental=True)
        cancel = threading.Event()
        client.modules["duanju"] = [[3], [2], [1]]

        def progress(done, total, text):
            if done:
                cancel.set()

        with self.assertRaises(core.Cancelled):
            self.lib.sync(client, incremental=True, cancel=cancel, progress=progress)
        client.modules["duanju"] = [[3], [2], [9]]
        self.reload().sync(client, incremental=True)
        self.assertIn("9", self.lib.data["series"])

    def test_topic_failures_do_not_remove_memberships(self):
        self.lib._upsert_series({"id": 55}, "topics")
        client = Client()
        for method, failure in (("topics", IOError("list lost")),
                                ("topic_page", IOError("topic lost"))):
            with self.subTest(method=method), patch.object(client, method, side_effect=failure):
                result = self.lib.sync(client)
                self.assertFalse(result["ok"])
                self.assertEqual(result["failed"], 1)
                self.assertIn(str(failure), result["error"])
                self.assertIn("topics", self.reload().data["series"]["55"]["modules"])
        self.assertTrue(self.lib.sync(client)["ok"])
        self.assertNotIn("topics", self.lib.data["series"]["55"]["modules"])

    def test_topic_stops_on_declared_last_page(self):
        client = hg_site.SiteClient.__new__(hg_site.SiteClient)
        client.topics = lambda: [{"slug": "one"}, {"slug": "two"}]
        client._http = Mock()
        client._http.request.side_effect = [
            b'<span class="hg-topic-lead__total">1</span>',
            b'<span data-hg-pager-jump data-pages="2">',
            b'<span data-hg-pager-jump data-pages="2">']
        with patch.object(hg_site, "parse_video_list_html", side_effect=[[{"id": n}] for n in range(3)]):
            result = self.lib._sync_topics(client, self.fail, None, lambda *args: None)
        self.assertEqual(result["pages_fetched"], 3)
        self.assertEqual([c.args[1] for c in client._http.request.call_args_list],
                         ["/topics/one/", "/topics/two/", "/topics/two/2/"])

    def test_certificate_error_shows_both_routes(self):
        client = core.HttpClient("https://test.invalid", retries=0)
        client._direct = Mock()
        client._direct.open.side_effect = urllib.error.URLError(ssl.SSLCertVerificationError("self-signed"))
        proxy = Mock()
        proxy.open.side_effect = TimeoutError()
        client._proxy_openers = [proxy]
        with self.assertRaisesRegex(core.HGCoreError, "代理1: TimeoutError.*直连: 证书校验失败"):
            client.request("GET", "/")

    def test_short_topic_page_does_not_hide_later_failure(self):
        self.lib._upsert_series({"id": 55}, "topics")
        client = Client()
        with patch.object(client, "topic_page", side_effect=[([{"id": 1}], None), IOError("page two")]):
            result = self.lib.sync(client)
        self.assertFalse(result["ok"])
        self.assertIn("page two", result["error"])
        self.assertIn("topics", self.reload().data["series"]["55"]["modules"])
        self.assertIn("1", self.lib.data["series"])

    def test_client_cancellation_is_not_a_failure(self):
        for method in ("module_page", "topics", "topic_page", "series"):
            client = Client(duanju=[[1]])
            with self.subTest(method=method), patch.object(client, method, side_effect=core.Cancelled()):
                with self.assertRaises(core.Cancelled):
                    self.lib.sync(client, with_detail=True)

    def test_detail_failure_and_limit_leave_records_retryable(self):
        client = Client(duanju=[[4, 3, 2, 1]])
        original = client.series

        def read(sid):
            if sid == 3:
                raise IOError("detail lost")
            return original(sid)

        with patch.object(client, "series", side_effect=read):
            result = self.lib.sync(client, incremental=True, with_detail=True, detail_limit=2, workers=1)
        self.assertFalse(result["ok"])
        self.assertEqual(result["failed"], 1)
        self.assertIn("ID=3", result["error"])
        self.assertIn("detail lost", result["error"])
        self.assertEqual(client.details, [4])
        for rec in self.reload().data["series"].values():
            rec["first_seen"] = "older"
        client.details.clear()
        result = self.lib.sync(client, incremental=True, with_detail=True)
        self.assertTrue(result["ok"], result)
        self.assertCountEqual(client.details, [3, 2, 1])
        for rec in self.reload().data["series"].values():
            self.assertTrue(rec["detail_done"])
            self.assertEqual(rec["ep_count"], 10)
            self.assertIn("manju", rec["modules"])

    def test_detail_parallel_reads_serial_writes_and_progress(self):
        owner = threading.get_ident()
        barrier = threading.Barrier(2, timeout=5)
        client = Client(duanju=[[1, 2, 3, 4]])
        events = []
        writes = []
        original = client.series

        class Record(dict):
            def __setitem__(self, key, value):
                writes.append(threading.get_ident())
                super().__setitem__(key, value)

        for sid in range(1, 5):
            self.lib._upsert_series({"id": sid}, "duanju")
            records = self.lib.data["series"]
            records[str(sid)] = Record(records[str(sid)])

        def read(sid):
            barrier.wait()
            return original(sid)

        def progress(done, total, text):
            self.assertEqual(threading.get_ident(), owner)
            self.assertIsInstance(done, int)
            self.assertIsInstance(total, int)
            self.assertIsInstance(text, str)
            events.append((done, total, text))

        client.series = read
        result = self.lib.sync(client, incremental=True, with_detail=True, workers=2, progress=progress)
        self.assertTrue(result["ok"], result)
        self.assertEqual(set(writes), {owner})
        self.assertTrue(any("第1页" in text for _, _, text in events))
        self.assertTrue(any(done == total == 4 and "详情" in text for done, total, text in events))

    def test_cancel_does_not_wait_for_blocked_detail_or_write_late_result(self):
        cancel = threading.Event()
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        client = Client(duanju=[[1]])

        def read(sid):
            started.set()
            release.wait(5)
            finished.set()
            return {"title": "late"}

        client.series = read
        with ThreadPoolExecutor(max_workers=1) as runner:
            task = runner.submit(self.lib.sync, client, incremental=True, with_detail=True, cancel=cancel)
            try:
                self.assertTrue(started.wait(3))
                cancel.set()
                with self.assertRaises(core.Cancelled):
                    task.result(timeout=2)
            finally:
                release.set()
        self.assertTrue(finished.wait(3))
        self.assertFalse(self.lib.data["series"]["1"]["detail_done"])
        self.assertFalse(self.reload().data["series"]["1"]["detail_done"])

    def test_detail_cancellation_bounds_submissions(self):
        cancel = threading.Event()
        client = Client(duanju=[range(1, 61)])
        submitted = []
        barrier = threading.Barrier(2, timeout=5)

        class Pool(ThreadPoolExecutor):
            def submit(self, fn, *args, **kwargs):
                submitted.append(args)
                return super().submit(fn, *args, **kwargs)

        def read(sid):
            barrier.wait()
            cancel.set()
            return {"title": "late"}

        client.series = read
        with patch.object(hg_library, "ThreadPoolExecutor", Pool), self.assertRaises(core.Cancelled):
            self.lib.sync(client, incremental=True, with_detail=True, workers=2, cancel=cancel)
        self.assertEqual(len(submitted), 2)
        self.assertFalse(any(rec["detail_done"] for rec in self.lib.data["series"].values()))


    def test_stats_reuse_and_invalidation(self):
        with patch.object(self.lib, "_compute_stats", wraps=self.lib._compute_stats) as compute:
            self.lib.stats()["per_module"]["other"] = 1
            self.assertEqual(self.lib.stats()["per_module"], {})
            self.assertEqual(compute.call_count, 1)
            self.lib._upsert_series({"id": 7}, "duanju")
            self.assertEqual(self.lib.stats()["max_series_id"], 7)
            self.lib._apply_detail("7", {"module": "manju"})
            self.assertEqual(self.lib.stats()["module_members"]["manju"], 1)
            self.lib._upsert_archive({"id": 12})
            self.assertEqual(self.lib.stats()["max_archive_id"], 12)
            self.assertEqual(compute.call_count, 4)

    def test_unreadable_library_is_preserved(self):
        for raw in (b"{", b"[]", b'{"series": []}', b'{"series":{"1":{"modules":42}}}'):
            self.lib.path.write_bytes(raw)
            lib = core.Library(self.path)
            client = Client()
            for action in (lib.search, lib.save, lambda: lib.sync(client)):
                with self.assertRaisesRegex(core.HGCoreError, "library.json"):
                    action()
            self.assertFalse(client.calls)
            self.assertEqual(lib.path.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
