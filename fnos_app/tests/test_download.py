import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / 'huangguo' / 'app'
sys.path.insert(0, str(APP))
import hg_core as core
import aes_pure
from jobs import JobManager


class OfflineTest(unittest.TestCase):
    def test_install_does_not_override_download_directory(self):
        # An obsolete wizard handoff must not change fresh or upgraded settings.
        (self.state / "install-dir").write_text("obsolete", encoding="utf8")
        cfg = core.Settings(self.state, self.root)
        self.assertEqual(cfg.output_root(), self.root)
        cfg.save({"output_dir": "series 2026"})
        self.assertEqual(core.Settings(self.state, self.root).output_root(), self.root / "series 2026")

    def test_external_directory_still_requires_a_grant(self):
        external = self.state / "external"
        self.settings.save({"output_dir": str(external)})
        with patch.dict(os.environ, TRIM_DATA_ACCESSIBLE_PATHS=""):
            cfg = core.Settings(self.state, self.root)
            with self.assertRaises(core.HGCoreError):
                cfg.output_root()
            self.assertFalse(external.exists())
        with patch.dict(os.environ, TRIM_DATA_ACCESSIBLE_PATHS=str(external)):
            self.assertEqual(core.Settings(self.state, self.root).output_root(), external)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name).resolve()
        self.root = self.state / 'downloads'
        self.settings = core.Settings(self.state, self.root)
        self.client = Mock(base='https://example.invalid')
        self.client.http.proxies = []
        self.client.series.return_value = {'title': 'Show', 'total': 2}
        self.client.post.return_value = {'title': 'Show', 'video_url': '/video'}
        self.downloader = core.Downloader(self.client, self.settings, self.state)
        self.downloader.ffmpeg = 'mock-ffmpeg'

    def test_folder_boundaries(self):
        for name in ('.', '..', '...', 'Example'):
            folder = core.resolve_output_folder(self.root, name, 1)
            self.assertEqual(folder.resolve().parent, self.root)
        with self.assertRaises(core.HGCoreError):
            core._checked_folder(self.root, self.root / '..')
        with patch.object(Path, 'is_symlink', return_value=True):
            with self.assertRaises(core.HGCoreError):
                core.resolve_output_folder(self.root, 'Show', 1)

    def test_typed_merge_and_resume(self):
        primary, backup, duplicate, post = [self.root / name for name in ('Show', 'Show_backup', 'Show_2', 'News')]
        for folder in (primary, backup, duplicate, post):
            folder.mkdir()
        for folder in (primary, duplicate):
            core.write_folder_marker(folder, 1)
        core.write_folder_marker(post, 1, 'post')
        for folder in (backup, duplicate, post):
            (folder / 'Show_EP01_EP02.mp4').write_bytes(b'ftyp' + bytes(core.MIN_VIDEO_SIZE))
        self.assertEqual(core.resolve_output_folder(self.root, 'Changed', 1, kind='post'), post)
        moved = core.merge_duplicate_folders(primary, 1)
        self.assertEqual(moved, [('Show_2', 'Show_EP01_EP02.mp4')])
        self.assertEqual(set(core.scan_downloaded_eps(primary, [1, 2])), {2})
        for folder in (backup, post):
            self.assertTrue((folder / 'Show_EP01_EP02.mp4').exists())

    def test_preview_has_no_side_effects(self):
        self.settings.data['output_dir'] = 'new'
        self.assertEqual(self.downloader.download_series(4, do_download=False)['pending'], [1, 2])
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertFalse(self.downloader.records_path.exists())

    def test_setting_write_failure_preserves_disk_and_memory(self):
        self.settings.save({"workers": 5})
        original = self.settings.path.read_bytes()
        with patch("os.replace", side_effect=OSError("no space")):
            with self.assertRaises(OSError):
                self.settings.save({"workers": 7})
        self.assertEqual(self.settings.data["workers"], 5)
        self.assertEqual(self.settings.path.read_bytes(), original)
        self.assertEqual(len(list(self.state.iterdir())), 2)

    def test_nonconsecutive_episodes_and_mobile_input(self):
        self.client.series.return_value = {"title": "测试", "total": 7, "episodes": [7, 3, 1, 1]}
        all_eps = self.downloader.download_series(42, do_download=False)
        self.assertEqual(all_eps["pending"], [1, 3, 7])
        picked = self.downloader.download_series(42, "1－2，5、7", do_download=False)
        self.assertEqual(picked["pending"], [1, 2, 5, 7])

    def test_ffmpeg_failure_masks_address_and_honors_timeout(self):
        proc = Mock(stdout=io.StringIO("HTTP failed https://example.invalid/file?token=secret\n"),
                    returncode=1)
        proc.poll.return_value = 1
        self.settings.data["timeout"] = 13
        with patch.object(subprocess, "Popen", return_value=proc) as popen:
            with self.assertRaises(core.HGCoreError) as result:
                self.downloader.download_m3u8("https://example.invalid/video.m3u8", self.root / "demo.mp4")
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[cmd.index("-rw_timeout") + 1], "13000000")
        self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "https,http,tcp,tls,crypto")
        self.assertNotIn("secret", str(result.exception))

    def test_ffmpeg_rejects_non_http_url(self):
        with self.assertRaisesRegex(core.HGCoreError, "HTTP"):
            self.downloader.download_m3u8("file:///etc/passwd", self.root / "demo.mp4")
        with self.assertRaisesRegex(core.HGCoreError, "无效"):
            self.downloader.download_m3u8("https://example.invalid/a.m3u8\r\nX-Test: 1", self.root / "demo.mp4")

    def test_legacy_marker(self):
        old = self.root / 'Old'
        old.mkdir()
        (old / '.folder_id.txt').write_text('1')
        (old / 'Old_EP01.mp4').touch()
        self.assertEqual(core.resolve_output_folder(self.root, 'New', 1), old)
        self.assertNotEqual(core.resolve_output_folder(self.root, 'Other', 1, kind='post'), old)

    def test_system_api_credential_not_passed_to_ffmpeg_or_openssl(self):
        proc = Mock(stdout=io.StringIO(''), returncode=1)
        proc.poll.return_value = 1
        self.client.http.proxies = ['http://proxy.invalid']
        with patch.dict(os.environ, TRIM_API_TOKEN='test-placeholder'):
            with patch.object(subprocess, 'Popen', return_value=proc) as launch:
                with self.assertRaises(core.HGCoreError):
                    self.downloader.download_m3u8('https://example.invalid/video.m3u8', self.root / 'video.mp4')
            self.assertEqual(launch.call_count, 2)
            self.assertIn('http_proxy', launch.call_args_list[0].kwargs['env'])
            self.assertNotIn('http_proxy', launch.call_args_list[1].kwargs['env'])
            for call in launch.call_args_list:
                self.assertNotIn('TRIM_API_TOKEN', call.kwargs['env'])
            with patch.multiple(aes_pure, _HAS_CRYPTO=False, _OPENSSL='mock-openssl'), \
                    patch.object(subprocess, 'run', return_value=Mock(returncode=0, stdout=bytes(16))) as run:
                aes_pure.aes_cbc_decrypt(bytes(16), bytes(16), bytes(16))
                self.assertNotIn('TRIM_API_TOKEN', run.call_args.kwargs['env'])
            self.assertEqual(os.environ['TRIM_API_TOKEN'], 'test-placeholder')

    def test_switch_output_stops_before_next_episode(self):
        self.client.playback.return_value = {'url': 'mock'}
        def switch(*args, **kwargs):
            self.settings.save({'output_dir': 'new'})
            return True
        self.downloader.download_m3u8 = Mock(side_effect=switch)
        with self.assertRaisesRegex(core.HGCoreError, '目录已变更'):
            self.downloader.download_series(42)
        self.assertEqual(self.downloader.download_m3u8.call_count, 1)
        self.client.playback.assert_called_once_with(42, 1)
        self.assertFalse((self.root / 'new').exists())

    def test_shared_access_revoked_between_article_videos(self):
        self.client.post.return_value = {'title': 'Article', 'video_indexes': [0, 3]}
        self.client.post_playback.return_value = {'url': 'mock'}
        extra = self.state / 'Shared'
        self.settings.save({'output_dir': str(extra)})
        with patch.dict(os.environ, TRIM_API_TOKEN='test-placeholder'), \
                patch('fn_access.shared_folders', return_value=[extra]) as query:
            def revoke(*args, **kwargs):
                query.return_value = []
                self.settings.refresh_access()
                return True
            self.downloader.download_m3u8 = Mock(side_effect=revoke)
            with self.assertRaisesRegex(core.HGCoreError, '任务已停止'):
                self.downloader.download_post(1)
            self.assertEqual(query.call_count, 2)
            self.client.post_playback.assert_called_once_with(1, 0)
            self.assertEqual(self.downloader.download_m3u8.call_count, 1)

    def test_directory_changed_while_fetching_image_prevents_write(self):
        self.client.post.return_value = {'title': 'Article', 'images': ['first', 'second']}
        def switch(url):
            self.settings.save({'output_dir': 'new'})
            return b'img', 'jpg'
        self.client.image_bytes.side_effect = switch
        with self.assertRaisesRegex(core.HGCoreError, '任务已停止'):
            self.downloader.download_post(1)
        self.client.image_bytes.assert_called_once_with('first')
        self.assertFalse(list(self.root.rglob('*.jpg')))

    def test_legacy_same_id_distinct_types(self):
        folder = self.root / 'Same'
        folder.mkdir()
        (folder / '.folder_id.txt').write_text('8')
        (folder / '01.jpg').touch()
        self.assertEqual(core.resolve_output_folder(self.root, 'Same', 8), self.root / 'Same_2')
        self.assertEqual(core.resolve_output_folder(self.root, 'Changed', 8, kind='post'), folder)
        self.assertEqual((folder / '.folder_id.txt').read_text(), '8')

    def test_article_downloads_multiple_indexed_videos(self):
        self.client.post.return_value = {"title":"Demo", "video_indexes":[0,3]}
        self.client.post_playback.return_value = {"url":"https://example.org/post.m3u8", "headers":{}}
        self.downloader.download_m3u8 = Mock(return_value=True)
        result = self.downloader.download_post(1)
        self.assertEqual(result["downloaded"], 2)
        self.assertEqual([c.args[1].name for c in self.downloader.download_m3u8.call_args_list],
                         ["Demo_01.mp4","Demo_04.mp4"])

    def test_video_result_and_cancellation(self):
        self.downloader.download_m3u8 = Mock(side_effect=[core.Cancelled(), core.HGCoreError('failed'), True])
        with self.assertRaises(core.Cancelled):
            self.downloader.download_post(1)
        result = self.downloader.download_post(1)
        self.assertFalse(result['ok'])
        self.assertEqual(result['failed'], 1)
        self.assertEqual(self.downloader.download_post(1)['downloaded'], 1)

    def test_ffmpeg_cancel_reaps_process(self):
        proc = Mock(stdout=io.StringIO(''))
        self.downloader.cancel = threading.Event()
        def poll():
            self.downloader.cancel.set()
            return None
        proc.poll.side_effect = poll
        with patch.object(subprocess, 'Popen', return_value=proc):
            with self.assertRaises(core.Cancelled):
                self.downloader.download_m3u8('https://example.invalid/video.m3u8', self.root / 'video.mp4')
        proc.kill.assert_called_once()
        proc.wait.assert_called_once()
        self.assertTrue(proc.stdout.closed)

    def test_queue_cancel_and_restart(self):
        gate, started = threading.Event(), threading.Event()
        ran = []
        def run(job):
            ran.append(job.title)
            started.set()
            gate.wait(3)
            return {'ok': False, 'downloaded': 1, 'failed': 1}
        jobs = JobManager(self.state, run)
        self.addCleanup(jobs.shutdown)
        self.addCleanup(gate.set)
        first = jobs.submit('download', 'first', {'series_id': 1})
        self.assertTrue(started.wait(2))
        with self.assertRaises(core.HGCoreError):
            jobs.submit('download', 'duplicate', {'series_id': 1})
        second = jobs.submit('post', 'queued', {'post_id': 2})
        jobs.cancel(second)
        self.assertEqual(second.status, 'cancelled')
        restored = JobManager(self.state, run)
        self.assertEqual(restored.get(first.id).status, 'interrupted')
        self.assertTrue(restored.get(first.id).snapshot()['can_retry'])
        restored.shutdown()
        gate.set()
        jobs.executor.shutdown(wait=True)
        self.assertEqual(ran, ['first'])
        self.assertEqual(first.status, 'partial')
        restored = JobManager(self.state, run)
        self.assertEqual(restored.get(first.id).status, 'partial')
        self.assertEqual(restored.get(second.id).status, 'cancelled')
        self.assertIn('部分完成', restored.get(first.id).logs[-1])
        restored.shutdown()

    def test_remove_history_persists_and_preserves_downloads(self):
        jobs = JobManager(self.state, lambda job: {"ok": True})
        self.addCleanup(jobs.shutdown)
        first, second, third = [jobs.submit("download", str(i), {"series_id": i}) for i in range(3)]
        jobs.executor.submit(lambda: None).result(3)
        video = self.root / "video.mp4"
        video.write_bytes(b"keep")
        rotated = first.log_path.with_suffix(".log.1")
        rotated.write_text("old")
        with patch.object(core, "_atomic_write", side_effect=OSError("full")):
            with self.assertRaises(core.HGCoreError):
                jobs.remove_history([first.id])
        self.assertIs(jobs.get(first.id), first)
        self.assertTrue(first.log_path.exists())
        self.assertEqual(jobs.remove_history([first.id])["removed"], [first.id])
        self.assertFalse(first.log_path.exists())
        self.assertFalse(rotated.exists())
        self.assertTrue(second.log_path.exists())
        self.assertEqual(len(jobs.remove_history([second.id, third.id])["removed"]), 2)
        restored = JobManager(self.state, jobs.run_job)
        self.addCleanup(restored.shutdown)
        self.assertEqual(restored.list(), [])
        self.assertEqual(video.read_bytes(), b"keep")

    def test_remove_history_protects_active_tasks(self):
        gate, started = threading.Event(), threading.Event()
        def run(job):
            started.set()
            gate.wait(3)
            return {"ok": True}
        jobs = JobManager(self.state, run)
        self.addCleanup(jobs.shutdown)
        self.addCleanup(gate.set)
        first = jobs.submit("download", "first", {})
        self.assertTrue(started.wait(2))
        queued = jobs.submit("post", "second", {})
        for ids in ([first.id], [queued.id], [], None, "all"):
            with self.assertRaises(core.HGCoreError):
                jobs.remove_history(ids)
        jobs.cancel(first)
        jobs.cancel(queued)
        with self.assertRaises(core.HGCoreError):
            jobs.remove_history([first.id, queued.id])
        self.assertEqual(len(jobs.list()), 2)
        jobs.remove_history([queued.id])
        self.assertEqual(jobs.list(), [first])

    def test_api_retry_and_settings(self):
        with patch.dict(os.environ, {'STATE_DIR': str(self.state), 'DOWNLOAD_DIR': str(self.root)}):
            import server
        state = server.AppState.__new__(server.AppState)
        state.settings = self.settings
        state.get_client = Mock(return_value=self.client)
        state.jobs = JobManager(self.state, state.run_job)
        self.addCleanup(state.jobs.shutdown)
        handler = server.AppHandler.__new__(server.AppHandler)
        handler.state = state
        handler.send_json = Mock(side_effect=lambda obj, status=200: (status, obj))
        handler.api_post('/api/settings', {'workers': 17})
        self.assertEqual(handler.send_json.call_args.args[1], 400)
        with patch.object(core.Downloader, 'download_m3u8', side_effect=[False, True]):
            status, data = handler.api_post('/api/download_post', {'id': 42})
            self.assertEqual(status, 200)
            state.jobs.executor.submit(lambda: None).result(3)
            jid = data['data']['id']
            self.assertEqual(state.jobs.get(jid).status, 'error')
            status, data = handler.api_post('/api/jobs/' + jid + '/retry', {})
            self.assertEqual(status, 200)
            state.jobs.executor.submit(lambda: None).result(3)
            retried = state.jobs.get(data['data']['id'])
            self.assertEqual(retried.status, 'done')
            self.assertEqual(retried.params['post_id'], 42)


if __name__ == '__main__':
    unittest.main()
