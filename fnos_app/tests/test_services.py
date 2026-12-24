import gzip
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "huangguo/app"))
import hg_site
import personal
import routes
import media
import maintenance
from jobs import Job
with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, STATE_DIR=tmp, DOWNLOAD_DIR=tmp):
    import server
sys.path.pop(0)


class BrowseTests(unittest.TestCase):
    def test_public_pages_reuse_direct_tls_and_retry_closed_socket(self):
        client = hg_site.HttpClient('https://example.com', retries=0)
        conn, resp = MagicMock(), MagicMock(status=200, will_close=False, length=0)
        resp.headers = {'Content-Encoding':'gzip'}
        resp.read.return_value = gzip.compress(b'page')
        conn.getresponse.return_value.__enter__.return_value = resp
        with patch.object(hg_site.http.client, 'HTTPSConnection', return_value=conn) as connect:
            for path in ['/', '/original/']:
                self.assertEqual(client.request('GET', path, page_timings=[], max_bytes=500), b'page')
            connect.assert_called_once()
            conn.getresponse.side_effect = ConnectionResetError()
            with patch.object(client._direct, 'open') as retry:
                retry.return_value.__enter__.return_value = resp
                self.assertEqual(client.request('GET', '/', page_timings=[], max_bytes=500), b'page')
                retry.assert_called_once()
            conn.close.assert_called_once()

    def test_page_proxy_order_safe_timings_and_gzip_limit(self):
        client = hg_site.HttpClient('https://example.com', retries=0,
                                    proxies=['http://p1.invalid', 'http://p2.invalid'])
        timings = []
        with patch.object(client._proxy_openers[0], 'open', side_effect=TimeoutError()), \
                patch.object(client._proxy_openers[1], 'open') as opened, \
                patch.object(client, '_direct_page') as direct:
            resp = opened.return_value.__enter__.return_value
            resp.headers = {'Content-Encoding':'gzip'}
            resp.read.return_value = gzip.compress(b'page')
            self.assertEqual(client.request('GET', '/search/video/abc/', page_timings=timings, max_bytes=128), b'page')
            direct.assert_not_called()
            self.assertRegex(' '.join(timings), r'^代理1 \d+ ms（失败） 代理2 \d+ ms$')
            resp.read.return_value = gzip.compress(b'x' * 1024)
            with self.assertRaises(hg_site.HGCoreError):
                client._read_body(resp, 128, True)


class ImageTests(unittest.TestCase):
    url = "https://pic.hfdqcn.cn/upload_01/upload/a.jpeg?auth_key=1800000000-0-0-" + "a" * 32
    data = b"\xff\xd8" + bytes(120) + b"\xff\xd9"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cache = patch.object(server, "CACHE_DIR", Path(tmp.name))
        cache.start()
        self.addCleanup(cache.stop)
        self.handler = server.AppHandler.__new__(server.AppHandler)
        self.handler.send_bytes = Mock()
        self.handler.state = Mock()
        self.fetch = self.handler.state.get_client.return_value.image_bytes
        self.fetch.return_value = self.data, "jpg"

    def test_reuse_cached_picture_after_signature_rotation_only(self):
        h = self.handler
        h.handle_image(self.url)
        h.handle_image(self.url.replace("1800000000", "1800000300"))
        self.fetch.assert_called_once_with(self.url, preview=True)
        h.send_bytes.assert_called_with(self.data, "image/jpeg")
        h.handle_image(self.url + "&width=300")
        h.handle_image(self.url.replace("a.jpeg", "b.jpeg"))
        self.assertEqual(self.fetch.call_count, 3)
        with self.assertRaises(hg_site.HGCoreError):
            h.handle_image(self.url.replace("pic.hfdqcn.cn", "pic.hfdqcn.cn.invalid"))

    def test_new_cover_cdn_uses_its_own_connection_and_signed_cache(self):
        new = self.url.replace("pic.hfdqcn.cn", "pic.xafakw.cn")
        self.handler.handle_image(new)
        self.handler.handle_image(new.replace("1800000000", "1800000300"))
        self.fetch.assert_called_once_with(new, preview=True)
        client = hg_site.HttpClient("https://example.com")
        old, current = Mock(host="pic.hfdqcn.cn"), Mock(host="pic.xafakw.cn")
        for connection in (old, current):
            response = connection.getresponse.return_value
            response.status = 200
            response.will_close = False
            response.read.return_value = self.data
        with patch.object(hg_site.http.client, "HTTPSConnection", side_effect=[old, current]) as connect:
            client.get_image(self.url)
            client.get_image(new)
            client.get_image(new)
        self.assertEqual([c.args[0] for c in connect.call_args_list], ["pic.hfdqcn.cn", "pic.xafakw.cn"])
        self.assertEqual(current.request.call_count, 2)

    def test_only_catalogue_cover_urls_can_use_a_rotated_cdn(self):
        h = self.handler
        h.send_json = Mock()
        url = self.url.replace("pic.hfdqcn.cn", "fresh.example.org")
        with patch.object(h, "_catalog_images", server.OrderedDict()):
            with self.assertRaises(hg_site.HGCoreError):
                h.handle_image(url)
            h.send_catalog({"ok":True, "data":{"sections":[{"items":[{"cover":url}]}]}})
            h.handle_image(url)
            self.fetch.assert_called_once_with(url, preview=True)
            with self.assertRaises(hg_site.HGCoreError):
                h.handle_image(url.replace("a.jpeg", "other.jpeg"))
            private = url.replace("fresh.example.org", "private.example.org")
            h.send_catalog({"ok":True, "data":{"featured":[{"mobile_banner":private}]}})
            h.state.get_client.return_value = hg_site.SiteClient(Mock(data={"base":"https://example.org"}))
            with patch.object(hg_site.socket, "getaddrinfo", return_value=[(2,1,6,"",("10.0.0.2",443))]), \
                    self.assertRaisesRegex(hg_site.HGCoreError, "公网"):
                h.handle_image(private)

    def test_migrate_old_cache_and_recover_from_bad_data(self):
        h = self.handler
        legacy = h.image_cache_path(self.url).with_suffix(".jpg")
        legacy.write_bytes(self.data)
        h.handle_image(self.url)
        legacy.unlink()
        h.handle_image(self.url[:-1] + "b")
        self.fetch.assert_not_called()
        next(server.CACHE_DIR.glob("*.jpg")).write_bytes(self.data[:-2])
        self.fetch.side_effect = [hg_site.HGCoreError("offline"), (self.data, "jpg")]
        with self.assertRaises(hg_site.HGCoreError):
            h.handle_image(self.url)
        h.handle_image(self.url)
        self.assertEqual(self.fetch.call_count, 2)

    def test_concurrent_requests_share_one_fetch(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor, Future
        started, waiting = threading.Event(), threading.Event()

        class SignalFuture(Future):
            def result(self):
                waiting.set()
                return super().result()

        def fetch(url, preview):
            started.set()
            self.assertTrue(waiting.wait(3))
            return self.data, "jpg"

        self.fetch.side_effect = fetch
        with patch.object(server, "Future", SignalFuture), ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.handler.handle_image, self.url)
            self.assertTrue(started.wait(3))
            self.handler.handle_image(self.url)
            first.result(timeout=3)
        self.fetch.assert_called_once()
        self.assertEqual(self.handler.send_bytes.call_count, 2)

    def test_reset_then_reuse_healthy_connection_with_signed_path(self):
        client = hg_site.HttpClient("https://example.com")
        broken, healthy = Mock(), Mock()
        healthy.host = "pic.hfdqcn.cn"
        broken.getresponse.side_effect = ConnectionResetError()
        healthy.getresponse.return_value = Mock(status=200, will_close=False)
        healthy.getresponse.return_value.read.return_value = self.data
        with patch.object(hg_site.http.client, "HTTPSConnection", side_effect=[broken, healthy]) as connect, \
                patch.object(hg_site.time, "sleep"):
            self.assertEqual(client.get_image(self.url), self.data)
            other = self.url.replace("a.jpeg", "b.jpeg")
            self.assertEqual(client.get_image(other), self.data)
        broken.close.assert_called_once()
        self.assertEqual(connect.call_count, 2)
        self.assertEqual(healthy.request.call_args.args, ("GET", other.split(".cn")[1]))

    def test_failed_direct_connection_uses_configured_proxy(self):
        client = hg_site.HttpClient("https://example.com", proxy="http://proxy.invalid")
        with patch.object(client._images, "fetch", side_effect=TimeoutError()), \
                patch.object(client, "request", return_value=self.data) as request:
            self.assertEqual(client.get_image(self.url), self.data)
        self.assertFalse(request.call_args.kwargs["prefer_direct"])
        self.assertEqual(request.call_args.kwargs["retries"], 0)


class DesktopAccessTests(unittest.TestCase):
    def setUp(self):
        from email.message import Message
        gateway = patch.object(server, 'SOCKET_PATH', '/app.sock')
        gateway.start()
        self.addCleanup(gateway.stop)
        self.handler = h = server.AppHandler.__new__(server.AppHandler)
        h.headers = Message()
        h.headers['Content-Type'] = 'application/json'
        h.headers['X-Trim-Userid'] = '204'
        h.state = Mock(browser_scope='legacy')
        h.send_json = Mock()
        h.send_bytes = Mock()

    def test_desktop_entry_uses_gateway_role(self):
        h = self.handler
        for role, expected in [(None, 'viewer'), ('false', 'viewer'), ('true', 'admin')]:
            if role is not None:
                del h.headers['X-Trim-Isadmin']
                h.headers['X-Trim-Isadmin'] = role
            h.serve_static('index.html')
            html = h.send_bytes.call_args.args[0].decode()
            self.assertIn(f'data-role="{expected}"', html)
            self.assertNotIn('__HG_ROLE__', html)
        del h.headers['X-Trim-Userid']
        self.assertFalse(h.is_admin())

    def test_desktop_and_index_paths_open_directly_without_redirects(self):
        h = self.handler
        with patch.object(server, 'GATEWAY_PREFIX', '/app/huangguo'):
            for path in ('/app/huangguo', '/app/huangguo/', '/app/huangguo/index.html', '/', '/index.html'):
                with self.subTest(entry=path):
                    h.send_bytes.reset_mock()
                    h.path = path + '?from=desktop'
                    h.do_GET()
                    h.send_json.assert_not_called()
                    h.send_bytes.assert_called_once()
                    page, mime = h.send_bytes.call_args.args
                    self.assertTrue(mime.startswith('text/html'))
                    self.assertIn(b'<base href="/app/huangguo/">', page)
                    self.assertIn(b'id="startup"', page)
                    self.assertIn(b'data-role="viewer"', page)

    def test_viewer_has_online_playback_and_private_records(self):
        h = self.handler
        h.headers['X-Trim-Isadmin'] = 'false'
        h.api_get('/api/status', {})
        self.assertEqual(h.send_json.call_args.args[0]['data'],
                         dict(version=server.VERSION, version_label=server.VERSION_LABEL, is_admin=False))
        h.state.status.assert_not_called()
        h.state.get_client.return_value.series.return_value = {'title': '测试剧', 'id': 7}
        h.api_get('/api/detail', {'id':['7']})
        self.assertEqual(h.send_json.call_args.args[0]['data']['local'], [])
        h.state.settings.output_root.assert_not_called()
        h.api_post('/api/play', dict(id=7, ep=2))
        h.state.playback.start.assert_called_once_with('204', 7, 2, True, 'auto')
        h.api_get('/api/personal/history', {})
        h.state.personal.listing.assert_called_once_with('204','history',1,'')

    def test_open_only_requests_the_fixed_check_for_logged_in_users(self):
        h = self.handler
        h.api_post("/api/open", {"action": "reconnect"})
        h.state.routes.on_open.assert_called_once_with()
        h.state.routes.launch.assert_not_called()
        h.send_json.assert_called_once_with({"ok": True, "data": True})
        del h.headers["X-Trim-Userid"]
        h.api_post("/api/open", {})
        self.assertEqual(h.send_json.call_args.args[1], 403)
        h.state.routes.on_open.assert_called_once()

    def test_viewer_cannot_manage_nas(self):
        h = self.handler
        for endpoint in ('storage','settings','jobs','jobs/a','downloaded','local-cover','records','media/a','library'):
            h.api_get('/api/' + endpoint, {})
            self.assertEqual(h.send_json.call_args.args[1], 403, endpoint)
        for endpoint in ('storage/dismiss','settings','sync','jobs/remove','jobs/a/cancel','routes','download','download_post','play'):
            h.api_post('/api/' + endpoint, dict(id=7, ep=1, line='local'))
            self.assertEqual(h.send_json.call_args.args[1], 403, endpoint)
        h.state.settings.save.assert_not_called()
        h.state.playback.start.assert_not_called()
        h.state.jobs.submit.assert_not_called()

    def test_storage_grants_and_first_run_are_admin_only(self):
        h = self.handler
        h.headers['X-Trim-Isadmin'] = 'true'
        with tempfile.TemporaryDirectory() as tmp, patch.object(server, 'STATE_DIR', Path(tmp)), patch.dict(os.environ, TRIM_API_TOKEN='', TRIM_SYS_VERSION='1.2.1202', TRIM_DATA_ACCESSIBLE_PATHS=''):
            root = Path(tmp)
            marker = root / '.choose-download-dir'
            marker.mkdir()
            h.state.settings = server.core.Settings(root, root / 'downloads')
            h.state.status.side_effect = lambda: {}
            h.api_get('/api/status', {})
            self.assertTrue(h.send_json.call_args.args[0]['data']['setup_storage'])
            for endpoint in ('/api/settings', '/api/storage'):
                h.api_get(endpoint, {})
                response = h.send_json.call_args.args[0]['data']
                self.assertEqual(response['access_mode'], 'startup')
                self.assertEqual(response['system_version'], '1.2.1202')
                self.assertTrue(response['picker_supported'])
            with patch.object(server.core, 'find_ffmpeg', return_value=''):
                h.api_post('/api/settings', {'output_dir':str(root / 'other')})
                self.assertTrue(h.send_json.call_args.args[0]['data']['warnings'])
                self.assertTrue(marker.exists())
                self.assertFalse((root / 'other').exists())
                h.api_post('/api/settings', {'output_dir':'folder'})
                self.assertEqual(h.send_json.call_args.args[0]['data']['warnings'], [])
                self.assertFalse(marker.exists())
                self.assertTrue((root / 'downloads' / 'folder').is_dir())
            marker.mkdir()
            h.api_post('/api/storage/dismiss', {})
            self.assertFalse(marker.exists())
            self.assertEqual(h.state.settings.data['output_dir'], 'folder')


class PersonalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = personal.Personal(self.root)
        self.video = dict(id=42, type='video', title='示例', disk=True)

    def test_users_and_episodes(self):
        for ep in (1, 2, 2):
            for action in ('like', 'collect'):
                self.store.change('1', action, dict(self.video, ep=ep, enabled=True))
        self.store.change('1', 'like', dict(self.video, type='post', enabled=True))
        self.assertEqual(self.store.listing('1', 'likes', 1)['total'], 3)
        self.assertEqual(self.store.listing('1', 'collects', 1)['total'], 1)
        self.assertEqual(self.store.listing('2', 'likes', 1)['total'], 0)
        self.store.change('1', 'like', dict(self.video, ep=1, enabled=False))
        self.assertEqual(self.store.state('1', 'video', 42)['episodes'], [2])
        self.assertTrue(self.store.state('1', 'video', 42)['collect'])
        self.assertFalse(self.store.state('2', 'video', 42)['collect'])

    def test_resume_restart_and_late_writes(self):
        visit = self.store.change('1', 'view', self.video)
        payload = dict(self.video, visit=visit, ep=2, time=16, duration=90)
        self.assertTrue(self.store.change('1', 'progress', payload))
        self.store = personal.Personal(self.root)
        second = self.store.change('1', 'view', self.video)
        self.assertFalse(self.store.change('1', 'progress', dict(payload,time=30)))
        self.assertEqual(self.store.resumes('1'), [dict(id=42,ep=2,time=16)])
        self.assertEqual(self.store.resumes('2'), [])
        self.store.change('1', 'remove', self.video)
        self.assertFalse(self.store.change('1', 'progress', dict(payload,visit=second)))
        self.assertEqual(self.store.listing('1', 'history', 1)['total'], 0)

    def test_paging_and_clear(self):
        for i in range(1, 24):
            self.store.change('1', 'view', dict(self.video, id=i))
        self.store.change('2', 'view', self.video)
        self.store.change('1', 'collect', dict(self.video, enabled=True))
        self.assertEqual(len(self.store.listing('1','history',2)['items']), 3)
        self.store.change('1','clear',dict(confirm=True))
        self.assertEqual(self.store.listing('1','history',1)['total'], 0)
        self.assertEqual(self.store.listing('2','history',1)['total'], 1)
        self.assertTrue(self.store.state('1','video',42)['collect'])

    def test_legacy_import_does_not_replace_new_progress(self):
        self.store.change('1','view',self.video)
        items = [dict(self.video,id=n,time=25,ep=3) for n in (42,43,44)]
        self.assertEqual(self.store.change('1','import',dict(items=items)),2)
        self.assertEqual(self.store.change('1','import',dict(items=items)),0)
        self.assertEqual(self.store.state('1','video',42)['resume'],{})
        self.assertEqual(self.store.state('1','video',43)['resume']['time'],25)

    def test_title_search_paginates_filtered_results(self):
        for i in range(1, 45):
            title = '长夜 EP' + str(i) if i % 2 else '其他'
            self.store.change('1', 'view', dict(self.video, id=i, title=title, cover='长夜 EP'))
        self.store.change('2', 'view', dict(self.video, title='长夜 EP'))
        self.store.change('1', 'collect', dict(self.video, title='长夜 EP', enabled=True))
        results = self.store.listing('1', 'history', 99, '  夜 ep  ')
        self.assertEqual((results['total'], results['page'], results['pages']), (22, 2, 2))
        self.assertEqual([row['id'] for row in results['items']], [3, 1])
        self.assertEqual(self.store.listing('1', 'history', 1, '  '), self.store.listing('1', 'history', 1))
        self.assertEqual(self.store.listing('1', 'history', 9, '不存在'),
                         dict(items=[], page=1, pages=1, total=0))

    def test_personal_search_and_batch_routes(self):
        from urllib.parse import urlencode
        handler = server.AppHandler.__new__(server.AppHandler)
        handler.state = Mock(personal=self.store)
        handler.headers = {'X-Trim-Userid': '101'}
        handler.send_json = Mock()
        item = dict(self.video, title='100%_精彩', ep=3, enabled=True)
        with patch.object(server, 'SOCKET_PATH', '/app.sock'):
            for section, action in [('likes', 'like'), ('collects', 'collect'), ('history', 'view')]:
                self.store.change('101', action, item)
                self.store.change('101', action, dict(item, id=43, title='100分精彩'))
                handler.path = '/api/personal/' + section + '?' + urlencode(dict(q='%_精彩', page=2))
                handler.do_GET()
                data = handler.send_json.call_args.args[0]['data']
                self.assertEqual(data['total'], 1)
                self.assertEqual(data['items'][0]['id'], 42)
                handler.api_post('/api/personal/batch-remove', dict(section=section, items=[item]))
                self.assertEqual(handler.send_json.call_args.args[0], dict(ok=True, data=1))

    def test_batch_remove_user_section_and_episode_isolation(self):
        first = dict(self.video, ep=1, enabled=True)
        post = dict(first, type='post')
        for owner in ('1', '2'):
            for item in (first, dict(first, ep=2), post):
                for action in ('like', 'view', 'collect'):
                    self.store.change(owner, action, item)
        batch = dict(section='likes', items=[first, first, post, dict(first, id=99)])
        self.assertEqual(self.store.change('1', 'batch-remove', batch), 2)
        self.assertEqual(self.store.change('1', 'batch-remove', batch), 0)
        self.assertEqual(self.store.state('1', 'video', 42)['episodes'], [2])
        self.assertEqual(self.store.listing('1', 'history', 1)['total'], 2)
        self.assertEqual(self.store.listing('1', 'collects', 1)['total'], 2)
        self.assertEqual(self.store.listing('2', 'likes', 1)['total'], 3)

    def test_batch_remove_validates_and_rolls_back(self):
        first = dict(self.video, ep=1, enabled=True)
        self.store.change('1', 'like', first)
        for selected in ([], [first] * 21, [first, self.video], [first, dict(first, id=-1)], [first, None]):
            with self.assertRaises(personal.HGCoreError):
                self.store.change('1', 'batch-remove', dict(section='likes', items=selected))
            self.assertEqual(self.store.state('1', 'video', 42)['episodes'], [1])
        with self.assertRaises(personal.HGCoreError):
            self.store.change('1', 'batch-remove', dict(section='other', items=[first]))


class ServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "sample.mp4"
        self.file.write_bytes(b"0123456789")
        self.service = media.MediaService(lambda: self.root, slots=1)
        self.token = self.service.grant("alice", self.file)

    def test_invalid_proxy_log_hides_credentials(self):
        messages = []
        hg_site.HttpClient("", proxies=["bad://user:secret@localhost"], log=messages.append)
        self.assertTrue(messages)
        self.assertNotIn("secret", str(messages))

    def request(self, header=None, owner="alice", method="GET"):
        h = Mock(headers={"Range": header}, command=method, wfile=io.BytesIO())
        self.service.serve(h, owner, self.token)
        return h

    def test_range(self):
        for header, expected in [(None, b"0123456789"), ("bytes=2-4", b"234"),
                                 ("bytes=8-", b"89"), ("bytes=-3", b"789")]:
            h = self.request(header)
            h.send_response.assert_called_once_with(206 if header else 200)
            self.assertEqual(h.wfile.getvalue(), expected)
        self.assertEqual(self.request(method="HEAD").wfile.getvalue(), b"")
        for bad in ("bytes=99-", "bytes=-0", "bytes=4-1", "bytes=1-2,4-5"):
            self.request(bad).send_response.assert_called_once_with(416)

    def test_access(self):
        self.request(owner="bob").send_error.assert_called_once_with(403)
        self.file.write_bytes(b"changed")
        self.request().send_error.assert_called_once_with(403)
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other) / "other.mp4"
            outside.touch()
            with self.assertRaises(PermissionError):
                self.service.grant("alice", outside)

    def test_local_grant_renews_only_for_valid_reads(self):
        expires = self.service.grants[self.token][0]
        with patch.object(media.time, "monotonic", return_value=expires-10):
            self.request(owner="bob")
            self.request("bytes=100-")
            self.assertEqual(self.service.grants[self.token][0], expires)
            self.request("bytes=2-3")
            self.assertGreater(self.service.grants[self.token][0], expires)
        with patch.object(media.time, "monotonic", return_value=expires+1):
            self.request("bytes=4-").send_response.assert_called_once_with(206)

    def test_invalid_request_lengths_and_json(self):
        from email.message import Message
        for lengths, body in [(["-1"],b""), (["2","2"],b"{}"), (["1048577"],b""),
                              (["2"],b"[]"), (["2"],b"{{")]:
            handler = Mock(headers=Message(),rfile=io.BytesIO(body))
            for length in lengths:
                handler.headers["Content-Length"] = length
            with self.assertRaises(server.core.HGCoreError):
                server.AppHandler.read_json(handler)

    def test_missing_gateway_identity_cannot_read_configuration_or_write(self):
        handler = server.AppHandler.__new__(server.AppHandler)
        handler.headers = {}
        handler.path = "/app/huangguo/api/settings"
        handler.send_json = Mock()
        handler.state = Mock()
        with patch.object(server,"SOCKET_PATH","/app.sock"):
            handler.do_GET()
            self.assertEqual(handler.send_json.call_args.args[1], 403)
            handler.do_POST()
            self.assertEqual(handler.send_json.call_args.args[1], 403)
        handler.state.settings.public.assert_not_called()
        handler.state.settings.save.assert_not_called()

    def test_expiry(self):
        with patch.object(media.time, "monotonic", return_value=10**12):
            self.request().send_error.assert_called_once_with(403)
            self.service.cleanup()
            self.assertFalse(self.service.grants)

    def test_disconnect(self):
        with self.service.slots:
            self.request().send_error.assert_called_once_with(503)
        h = Mock(headers={}, command="GET")
        h.wfile.write.side_effect = BrokenPipeError()
        self.service.serve(h, "alice", self.token)
        h.connection.settimeout.assert_called_once_with(15)
        self.request().send_response.assert_called_once_with(200)

    def test_prune(self):
        files = [self.root / (c * 64 + ".jpg") for c in "abc"]
        for i, p in enumerate(files):
            p.write_bytes(b"abc")
            stamp = 1 if not i else 2000000000 + i
            os.utime(p, (stamp, stamp))
        maintenance.prune(self.root, r"[a-f0-9]{64}\.jpg", 30, 3)
        self.assertEqual(set(self.root.iterdir()), {self.file, files[2]})

    def test_log_rotation(self):
        job = Job("a"*12, "sync", "", {}, self.root)
        job.log_path.write_bytes(b"x" * 1048576)
        job.log("done")
        self.assertTrue(job.log_path.with_suffix(".log.1").exists())
        self.assertIn("done", job.log_path.read_text())

    def test_gateway(self):
        sock = self.root / "app.sock"
        with patch.dict(os.environ, HUANGGUO_GATEWAY_GID=""), patch.object(os, "chmod") as mode:
            server.bind_gateway(sock, Mock())
            mode.assert_called_with(sock, 0o600)
            os.environ["HUANGGUO_GATEWAY_GID"] = "123"
            with patch.object(os, "chown", create=True) as group:
                server.bind_gateway(sock, Mock())
                group.assert_called_once_with(sock, -1, 123)
                mode.assert_called_with(sock, 0o660)
                mode.side_effect = PermissionError
                factory = Mock()
                with self.assertRaises(PermissionError):
                    server.bind_gateway(sock, factory)
                factory.return_value.server_close.assert_called_once()

class PlaybackTests(unittest.TestCase):
    def setUp(self):
        import playback
        self.pb = playback
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = Mock()
        self.state.settings.output_root.return_value = self.root
        self.state.settings.proxy_urls.return_value = []
        self.state.media = media.MediaService(lambda: self.root)
        self.service = playback.Playback(self.state)

    def test_article_markup_is_ordered_and_preserves_full_text(self):
        page = """<header>菜单</header><div class="hg-post-detail__body article-body">
        <p>开头 &amp; 说明<br>下一段</p><img data-src="//pic.hfdqcn.cn/a.jpg" src="blank">
        <script>ignored()</script><div class="post-video-player" data-video-index="2"></div>
        <p>""" + "正文"*500 + """</p></div><footer>隐藏</footer>"""
        result = hg_site.post_content(page, "https://example.org", page=True)
        self.assertEqual([b["type"] for b in result["blocks"]], ["text","text","image","video","text"])
        self.assertEqual(result["blocks"][0]["text"], "开头 & 说明")
        self.assertEqual(result["blocks"][-1]["text"], "正文"*500)
        self.assertEqual(result["images"], ["https://pic.hfdqcn.cn/a.jpg"])
        self.assertEqual(result["video_indexes"], [2])

    def test_article_stream_separate_from_series_and_bound_to_user(self):
        client = self.state.get_client.return_value
        client.base = "https://example.org"
        client._api_post.return_value = {"videos":[{"index":3,"url":"https://example.org/demo.m3u8"}]}
        source = hg_site.SiteClient.post_playback(client,42,3)
        client._api_post.assert_called_once_with("/api/posts/42/playback", {})
        client.post_playback.return_value = source
        with patch.object(self.service, "prepare") as prepare:
            result = self.service.start("alice",42,1,True,post_index=3)
            self.assertEqual(result["kind"],"hls")
            client.post_playback.assert_called_once_with(42,3)
            client.playback.assert_not_called()
            prepare.assert_called_once_with(client, source, source["url"], 42, 1, 3)
            self.service.release("bob",result["path"])
            self.assertTrue(self.service.sessions)
            self.service.release("alice",result["path"])
            self.assertFalse(self.service.sessions)

    def test_browser_scope_survives_restart_but_not_data_removal(self):
        first = server.browser_scope(self.root)
        self.assertEqual(first, server.browser_scope(self.root))
        (self.root / "browser.id").unlink()
        self.assertNotEqual(first, server.browser_scope(self.root))
        (self.root / "browser.id").unlink()
        (self.root / "config.json").write_text("{}")
        self.assertEqual(server.browser_scope(self.root), "legacy")

    def test_local_cover_matches_the_series_and_image_content(self):
        folder = self.root / "Demo & 01"
        folder.mkdir()
        (folder / ".folder_id.txt").write_text("series:42")
        (folder / "title_EP01.mp4").write_bytes(b"ftyp" + bytes(12000))
        cover = folder / "Cover.JPG"
        cover.write_bytes(b"not an image")
        read = self.pb.local_cover
        self.assertIsNone(read(self.root, "42", folder.name))
        image = b"GIF89a" + bytes(80)
        cover.write_bytes(image)
        self.assertEqual(self.pb.local_series(self.root)[0]["cover_folder"], folder.name)
        self.assertEqual(read(self.root, "42", folder.name), (image, "image/gif"))
        self.assertIsNone(read(self.root, "42", "../" + folder.name))
        self.assertIsNone(read(self.root, "43", folder.name))
        (folder / ".folder_id.txt").write_text("post:42")
        self.assertIsNone(read(self.root, "42", folder.name))

    def test_downloads_are_bound_to_series_and_viewer(self):
        for name, marker in (("demo", "series:42"), ("post", "post:42")):
            folder = self.root / name
            folder.mkdir()
            (folder / ".folder_id.txt").write_text(marker)
            (folder / "title_EP01.mp4").write_bytes(b"ftyp" + bytes(12000))
            (folder / "title.part_EP02.mp4").write_bytes(b"ftyp" + bytes(12000))
        self.assertEqual(len(self.pb.local_series(self.root)), 1)
        self.assertEqual(list(self.pb.downloaded(self.root, 42)), [1])
        result = self.service.start("alice", 42, 1, False)
        self.assertEqual(result["kind"], "local")
        self.state.get_client.assert_not_called()
        self.service.release("bob", result["path"])
        self.assertEqual(len(self.state.media.grants), 1)
        self.service.release("alice", result["path"])
        self.assertFalse(self.state.media.grants)

    def test_nested_playlist_and_host_boundary(self):
        url = "https://test.tjyyjk.cn/main.m3u8"
        pl = self.pb.Playlist({"url": url}, "https://huangguoai.com")
        data = pl.rewrite(url, b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key"\na.ts\na.ts')
        self.assertEqual(data, b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="1"\n2\n2\n')
        for bad in ("http://test.tjyyjk.cn/a", "https://localhost/a", "https://test.tjyyjk.cn:4430/a"):
            with self.assertRaises(self.pb.HGCoreError):
                pl.add(bad)

    def test_cross_cdn_segments_keep_origin_but_not_credentials(self):
        url = "https://yd-lphu-hls.bustvg.cn/main.m3u8"
        source = {"url": url, "headers": {"x-cdn-auth": "test", "x-cdn-app": "app"}}
        pl = self.pb.Playlist(source, "https://pku.kovhqpvfbfi.cc/path?query")
        playlist = (b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="https://tp2.hfdqcn.cn/file.key"\n'
                    b'https://tp2.hfdqcn.cn/seg.ts\n')
        with patch.object(pl, "open") as opened:
            response = opened.return_value.__enter__.return_value
            response.headers = {}
            response.read.side_effect = [playlist, b"test", b"segment"]
            pl.fetch("0", None)
            pl.fetch("1", None)
            pl.fetch("2", "bytes=0-1023")
        requests = [call.args[0] for call in opened.call_args_list]
        for req in requests:
            self.assertEqual(req.get_header("Referer"), "https://pku.kovhqpvfbfi.cc/")
            self.assertEqual(req.get_header("User-agent"), self.pb.HEADERS["User-Agent"])
        self.assertEqual(requests[0].get_header("X-cdn-auth"), "test")
        for req in requests[1:]:
            self.assertIsNone(req.get_header("X-cdn-auth"))
            self.assertIsNone(req.get_header("X-cdn-app"))
        self.assertEqual(requests[2].get_header("Range"), "bytes=0-1023")

    def test_playlist_accepts_verified_xafakw_hosts_only(self):
        url = "https://yd-lphu-hls.bustvg.cn/main.m3u8"
        pl = self.pb.Playlist({"url": url}, "https://huangguoai.com")
        data = pl.rewrite(url, b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="https://tp1.xafakw.cn/file.key"\n'
                               b'https://tp2.xafakw.cn/seg.ts\n')
        self.assertEqual(data, b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="1"\n2\n')
        for host in ("other.xafakw.cn", "tp1.xafakw.cn.invalid", "tp2.xafakw.cn:8080"):
            with self.assertRaises(self.pb.HGCoreError):
                pl.add("https://" + host + "/seg.ts")

    def test_rotating_cdn_is_pinned_and_scoped_to_the_current_playlist(self):
        url = "https://yd-lphu-hls.bustvg.cn/main.m3u8"
        pl = self.pb.Playlist({"url":url}, "https://huangguoai.com")
        remote = "https://new.example.org/segment.ts"
        body = (b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="https://new.example.org/key"\n'
                b'#EXTINF:4,\nhttps://new.example.org/segment.ts')
        with patch.object(hg_site.socket, "getaddrinfo", return_value=[(2,1,6,"",("8.8.8.8",443))]) as dns:
            self.assertEqual(pl.rewrite(url, body),
                             b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="1"\n#EXTINF:4,\n2\n')
            dns.assert_called_once()
        with patch.object(hg_site.socket, "create_connection") as connect, \
                patch.object(hg_site._SSL_CONTEXT, "wrap_socket") as tls:
            tls.side_effect = TimeoutError()
            with self.assertRaises(OSError):
                pl.fetch("2", None)
            connect.assert_called_once_with(("8.8.8.8", 443), 12)
            tls.assert_called_once_with(connect.return_value, server_hostname="new.example.org")
        with self.assertRaises(self.pb.HGCoreError):
            pl.rewrite(remote, b'#EXTM3U\n#EXTINF:4,\nhttps://other.example.org/seg.ts')
        with self.assertRaises(self.pb.HGCoreError):
            self.pb.Playlist({"url":remote}, "https://huangguoai.com")

    def test_auto_cdn_rejects_private_dns_and_unrelated_urls(self):
        url = "https://yd-lphu-hls.bustvg.cn/main.m3u8"
        pl = self.pb.Playlist({"url":url}, "https://huangguoai.com")
        for address in ("127.0.0.1", "10.2.3.4", "169.254.169.254", "::1", "fc00::1", "::ffff:127.0.0.1"):
            answers = [(2,1,6,"",("8.8.8.8",443)), (2,1,6,"",(address,443))]
            with patch.object(hg_site.socket, "getaddrinfo", return_value=answers), self.assertRaises(self.pb.HGCoreError):
                pl.rewrite(url, b'#EXTM3U\n#EXTINF:4,\nhttps://new.example.org/a.ts')
        with patch.object(hg_site.socket, "getaddrinfo") as dns:
            for link in (b'https://new.example.org/file', b'#EXTINF:4,\nhttp://new.example.org/a',
                         b'#EXTINF:4,\nhttps://new.example.org:8080/a', b'#EXTINF:4,\nhttps://user@new.example.org/a',
                         b'#COMMENT:URI="https://new.example.org/file"'):
                with self.assertRaises(self.pb.HGCoreError):
                    pl.rewrite(url, b'#EXTM3U\n' + link)
            dns.assert_not_called()
        self.assertFalse(pl.addresses)

    def test_truncated_segments_are_not_served_as_success(self):
        from http.client import IncompleteRead
        pl = self.pb.Playlist({"url": "https://test.tjyyjk.cn/index.m3u8"}, "https://huangguoai.com")
        key = pl.add("https://test.tjyyjk.cn/chunk.ts")
        with patch.object(pl, "open") as opened:
            response = opened.return_value.__enter__.return_value
            response.headers = {"Content-Length": "8"}
            response.read.side_effect = [b"", b"partial", IncompleteRead(b"partial")]
            for _ in range(3):
                with self.assertRaisesRegex(self.pb.HGCoreError, "不完整"):
                    pl.fetch(key, None)

    def test_gateway_identity_required(self):
        handler = Mock(headers={})
        with patch.object(server, "SOCKET_PATH", "/app.sock"):
            self.assertFalse(server.AppHandler.viewer(handler))
            handler.headers["X-Trim-Userid"] = "101"
            self.assertEqual(server.AppHandler.viewer(handler), "101")

    def test_online_authorization_and_cleanup(self):
        client = self.state.get_client.return_value
        client.base = "https://huangguoai.com"
        client.playback.return_value = {"url": "https://test.tjyyjk.cn/main.m3u8"}
        with patch.object(self.pb.Playlist, "fetch", return_value=(b"#EXTM3U", "test", None)):
            result = self.service.start("alice", 42, 1, True)
        token = result["path"].split("/")[2]
        self.assertTrue(result["path"].endswith("/0.m3u8"))
        h = Mock(headers={}, command="GET")
        with patch.object(self.service.sessions[token][2], "fetch", return_value=(b"#EXTM3U", "application/vnd.apple.mpegurl", None)) as fetch:
            self.service.serve(h, "alice", token, "0.m3u8")
            fetch.assert_called_once_with("0", None)
            h.wfile.write.assert_called_once_with(b"#EXTM3U")
        self.service.serve(h, "bob", token, "0.m3u8")
        h.send_error.assert_called_once_with(403)
        self.service.release("alice", result["path"])
        self.assertFalse(self.service.sessions)

    def test_expired_certificate_survives_proxy_timeout(self):
        import ssl
        import urllib.error
        pl = self.pb.Playlist({"url": "https://test.tjyyjk.cn/main.m3u8"}, "https://huangguoai.com", ["proxy"])
        expired = ssl.SSLCertVerificationError("expired")
        expired.verify_code = 10
        with patch.object(self.pb.HttpClient, "_make_opener") as factory:
            factory.return_value.open.side_effect = [urllib.error.URLError(expired), TimeoutError()]
            with self.assertRaisesRegex(self.pb.HGCoreError, "test.tjyyjk.cn 证书已过期"):
                pl.fetch("0", None)

    def test_alternate_stream(self):
        client = self.state.get_client.return_value
        client.base = "https://huangguoai.com"
        client.playback.return_value = {"url": "https://test.tjyyjk.cn/main.m3u8",
                                        "alternatives": ["https://second.tjyyjk.cn/video.m3u8"]}
        with patch.object(self.pb.Playlist, "fetch", side_effect=[
                self.pb.HGCoreError("expired"), (b"#EXTM3U", "test", None)]):
            result = self.service.start("alice", 42, 1, True)
        token = result["path"].split("/")[2]
        self.assertEqual(self.service.sessions[token][2].host, "second.tjyyjk.cn")

    def test_cdn_exact_name_and_admin_configuration(self):
        cdn = "yd-lphu-hls.bustvg.cn"
        config = self.root / "media_hosts.txt"
        config.write_text("extra.example.org\n*.example.com\n", encoding="utf-8")
        pl = self.pb.Playlist({"url": "https://" + cdn + "/main.m3u8"},
                              "https://huangguoai.com", hosts=self.pb.trusted_hosts(config))
        self.assertEqual(pl.add("https://extra.example.org/key"), "1")
        for host in ["other.bustvg.cn", cdn + ".invalid", "unknown.example.com", "localhost"]:
            with self.assertRaises(self.pb.HGCoreError):
                pl.add("https://" + host + "/video.ts")

    def test_manual_codec_selection(self):
        client = self.state.get_client.return_value
        client.base = "https://huangguoai.com"
        base = "https://yd-lphu-hls.bustvg.cn/"
        lines = {"main": base + "avc.m3u8", "hevc": base + "hevc.m3u8"}
        client.playback.return_value = {"url": lines["main"], "lines": lines}
        with patch.object(self.pb.Playlist, "fetch", return_value=(b"#EXTM3U", "test", None)):
            result = self.service.start("viewer", 42, 1, True, "hevc")
            self.assertEqual(result["line"], "hevc")
            self.assertEqual(result["available"], ["main", "hevc"])
            token = result["path"].split("/")[2]
            stream = self.service.sessions[token][2]
            self.assertIn(lines["hevc"], stream.playlist.urls)
            del lines["hevc"]
            with self.assertRaises(self.pb.HGCoreError):
                self.service.start("viewer", 42, 1, True, "hevc")

    def test_refresh_keeps_segment_numbers(self):
        first, second, changed = Mock(), Mock(), Mock()
        first.initial = second.initial = (b"#EXTM3U\n#EXTINF:3,\n1", "test", None)
        changed.initial = (b"#EXTM3U\n#EXTINF:8,\n1", "test", None)
        renew = Mock(side_effect=[second, changed])
        with patch.object(self.pb.time, "monotonic", return_value=0) as clock:
            stream = self.pb.StreamSession(first, renew)
            self.assertIs(stream.current(), first)
            clock.return_value = 451
            stream.fetch("1", None)
            second.fetch.assert_called_once_with("1", None)
            clock.return_value = 902
            self.assertIs(stream.current(), second)
            self.assertEqual(renew.call_count, 2)

    def test_expired_segment_retries_once(self):
        import urllib.error
        old, fresh = Mock(), Mock()
        old.initial = fresh.initial = (b"#EXTM3U\n#EXTINF:3,\n1", "test", None)
        old.fetch.side_effect = urllib.error.HTTPError("https://test.invalid", 403, "", {}, None)
        self.addCleanup(old.fetch.side_effect.close)
        fresh.fetch.return_value = b"segment"
        renew = Mock(return_value=fresh)
        stream = self.pb.StreamSession(old, renew)
        self.assertEqual(stream.fetch("1", None), b"segment")
        self.assertTrue(old.fetch.side_effect.closed)
        renew.assert_called_once()
        fresh.fetch.side_effect = urllib.error.HTTPError("https://test.invalid", 403, "", {}, None)
        self.addCleanup(fresh.fetch.side_effect.close)
        with self.assertRaises(urllib.error.HTTPError):
            stream.fetch("1", None)
        renew.assert_called_once()

    def test_connection_failure_renews_matching_segments_only_once(self):
        old, fresh = Mock(), Mock()
        old.initial = fresh.initial = (b"#EXTM3U\n#EXTINF:3,\n1", "test", None)
        old.fetch.side_effect = ConnectionResetError()
        fresh.fetch.return_value = b"segment"
        renew = Mock(return_value=fresh)
        stream = self.pb.StreamSession(old, renew)
        self.assertEqual(stream.fetch("1", "bytes=0-1023"), b"segment")
        fresh.fetch.assert_called_once_with("1", "bytes=0-1023")
        fresh.fetch.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            stream.fetch("1", None)
        renew.assert_called_once()

    def test_missing_local_does_not_contact_site(self):
        with self.assertRaisesRegex(self.pb.HGCoreError, "本地 MP4"):
            self.service.start("alice", 42, 2, False, "local")
        self.state.get_client.assert_not_called()


class RouteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Mock()
        self.state.settings.data = {"base": ""}
        self.routes = routes.Routes(self.state, Path(temp.name) / "routes.json")

    def test_discovery_and_cache(self):
        script = "var subdomains=['thu','bad.site'];var urls=['gcnvuvpqf.cc/','invalid.cc/']"
        site = "https://thu.gcnvuvpqf.cc"
        self.assertEqual(routes.verified_sites({routes.BACKUP: routes.published_urls(script, routes.BACKUP)}),
                         routes.SEEDS + [site])
        self.routes.sites.extend([site, "https://other.invalid"])
        self.routes.remember(site)
        loaded = routes.Routes(self.state, self.routes.path)
        self.assertEqual(loaded.candidates()[0], site)
        self.assertNotIn("https://other.invalid", loaded.sites)

    def test_refresh_uses_verified_mirrors_and_replaces_retired_cache(self):
        old = "https://thu.gcnvuvpqf.cc"
        self.routes.sites.append(old)
        self.routes.remember(old)
        new = ["https://thu.qgfhbtzekrm.cc", "https://pku.kovhqpvfbfi.cc"]
        http = Mock()
        http.request.side_effect = [b'<script src="publish.js?20261218-2">',
            b"var subdomains=['thu','pku'];var urls=['qgfhbtzekrm.cc/','kovhqpvfbfi.cc/']"]
        offline = Mock()
        offline.request.side_effect = TimeoutError()
        self.routes.http = lambda url: http if url == routes.PUBLISHERS[2] else offline
        self.routes.measure = {new[0]: 100, new[1]: 70}.get
        self.routes.run("refresh")
        self.assertEqual(self.routes.sites, routes.SEEDS + new)
        self.assertNotIn(old, self.routes.candidates())
        self.assertEqual(routes.Routes(self.state, self.routes.path).sites, routes.SEEDS + new)
        self.assertEqual(http.request.call_args.args, ("GET", "/publish.js?20261218-2"))
        self.state.use_site.assert_called_once_with(new[1], "")

    def test_backup_publisher_on_timeout_or_unrecognized_content(self):
        for failures in ([TimeoutError()], [b'<script src="https://other.invalid/publish.js">'],
                         [b'<script src="publish.js">', b"subdomains=['thu'];urls=['unknown.cc/']"]):
            primary, backup = Mock(), Mock()
            primary.request.side_effect = failures
            backup.request.side_effect = [b"<script src = '/publish.js?v=123'>",
                                          b"subdomains=['thu'];urls=['qgfhbtzekrm.cc/']"]
            offline = Mock()
            offline.request.side_effect = TimeoutError()
            def client(url):
                return {routes.PUBLISHERS[2]: primary, routes.BACKUP: backup}.get(url, offline)
            self.routes.http = Mock(side_effect=client)
            self.assertEqual(self.routes.discover(), routes.SEEDS + ["https://thu.qgfhbtzekrm.cc"])
            self.assertCountEqual([c.args[0] for c in self.routes.http.call_args_list],
                                  [*routes.PUBLISHERS, routes.BACKUP])
            self.assertEqual(backup.request.call_args.args, ("GET", "/publish.js?v=123"))

    def test_direct_links_and_generated_mirrors_are_combined_once(self):
        github, gitlab, pages, backup = [Mock() for _ in routes.PUBLISHERS]
        github.request.side_effect = [b'<script src="publish.js">',
            b"const SPEED_LINES=[{url:'https://zdgtu.qgfhbtzekrm.cc'}, {url:'https://hcfg.kovhqpvfbfi.cc'}];"
            b"const OTHER=[{url:'https://extra.qgfhbtzekrm.cc'}]"]
        gitlab.request.return_value = (b"[01](https://zdgtu.qgfhbtzekrm.cc/) [02](https://joc1.qgfhbtzekrm.cc/) "
                                       b"[03](https://invalid.cc/path) [04](https://bad.unknown.cc/)")
        pages.request.side_effect = TimeoutError()
        backup.request.side_effect = [b'<script src="publish.js">', b"subdomains=['thu'];urls=['qgfhbtzekrm.cc/']"]
        self.routes.http = dict(zip(routes.PUBLISHERS, [github, gitlab, pages, backup])).__getitem__
        self.assertEqual(self.routes.discover(), routes.SEEDS + ["https://zdgtu.qgfhbtzekrm.cc",
            "https://hcfg.kovhqpvfbfi.cc", "https://joc1.qgfhbtzekrm.cc", "https://thu.qgfhbtzekrm.cc"])
        self.assertEqual(gitlab.request.call_args.args, ("GET", routes.GITLAB_README))

    def test_rotated_root_requires_two_independent_publishers(self):
        urls = ["https://aa.rotated.cc", "https://bb.rotated.cc"]
        pages = {publisher: urls for publisher in routes.PUBLISHERS[2:]}
        self.assertEqual(routes.verified_sites(pages), routes.SEEDS)
        pages[routes.GITHUB] = [urls[0], "https://xx.unconfirmed.cc", "https://aa.rotated.cc.invalid"]
        self.assertEqual(routes.verified_sites(pages), routes.SEEDS + urls)
        self.assertFalse(routes.trusted(urls[0]))

    def test_all_publishers_unavailable_keeps_last_good_routes(self):
        cached = "https://thu.qgfhbtzekrm.cc"
        self.routes.sites.append(cached)
        self.routes.remember(cached)
        self.routes.http = Mock(side_effect=routes.HGCoreError("offline"))
        self.routes.measure = {cached: 50}.get
        self.routes.run("refresh")
        self.assertIn("沿用缓存", self.routes.warning)
        self.assertEqual(self.routes.http.call_count, len(routes.PUBLISHERS) + 1)
        self.state.use_site.assert_called_once_with(cached, "")

    def test_reconnect_does_not_trigger_a_full_benchmark(self):
        self.routes.measure = Mock()
        self.routes.video = {"ok": True}
        self.state.client_error = ""
        self.routes.run("reconnect")
        self.state.reset_client.assert_called_once_with(force=True)
        self.routes.measure.assert_not_called()
        self.assertFalse(self.routes.video)
        self.assertFalse(self.routes.busy)

    def test_speed_and_manual_failover(self):
        slow, fast, failed = routes.SEEDS
        self.routes.measure = {slow: 500, fast: 50, failed: None}.get
        for preferred, expected in [("", fast), (slow, slow), (failed, fast)]:
            self.state.settings.data["base"] = preferred
            self.routes.run("speed")
            self.state.use_site.assert_called_with(expected, preferred)

    def test_new_playlist_origin_requires_same_episode_on_another_verified_mirror(self):
        self.routes.recover = Mock()
        site, mirror = "https://aa.rotated.cc", "https://bb.rotated.cc"
        self.routes.sites = [site, mirror]
        self.state.settings.data["base"] = "https://custom.invalid"
        self.routes.http = Mock()
        request = self.routes.http.return_value.request
        request.return_value = b'{"status":1,"data":{"streams":{"main":"https://new.example.org/v.m3u8"}}}'
        self.assertFalse(self.routes.confirm_media_host("https://custom.invalid", "new.example.org", 9, 2))
        self.routes.http.assert_not_called()
        self.assertTrue(self.routes.confirm_media_host(site, "new.example.org", 9, 2))
        self.routes.http.assert_called_once_with(mirror)
        self.assertEqual(request.call_args.args, ("POST", "/api/videos/9/episodes/2/playback"))
        self.assertFalse(request.call_args.kwargs["allow_redirects"])
        self.assertFalse(self.routes.confirm_media_host(site, "other.example.org", 9, 2))
        self.routes.recover.assert_called_once()
        request.return_value = b'{"status":1,"data":{"videos":[{"index":3,"url":"https://new.example.org/v.m3u8"}]}}'
        self.assertFalse(self.routes.confirm_media_host(site, "new.example.org", 9, 1, 2))
        self.assertTrue(self.routes.confirm_media_host(site, "new.example.org", 9, 1, 3))

    def test_failed_connections_trigger_one_refresh_with_cooldown(self):
        with patch.object(routes.threading, "Thread") as thread, patch.object(routes.time, "monotonic", return_value=10) as now:
            self.routes.recover()
            self.assertEqual(self.routes.busy, "refresh")
            self.routes.busy = ""
            self.routes.recover()
            thread.assert_called_once()
            now.return_value = 311
            self.routes.recover()
            self.assertEqual(thread.call_count, 2)

    def test_open_refreshes_then_probes_selected_site_and_merges_concurrent_opens(self):
        r = self.routes
        r.discover = Mock(return_value=routes.SEEDS)
        r.measure = {routes.SEEDS[0]: 410, routes.SEEDS[1]: 50}.get
        self.state.get_client.return_value = self.state.client
        self.state.use_site.side_effect = lambda url, base: setattr(self.state.client, "base", url)
        seen = []
        r.test_video = lambda site: seen.append(site.base)
        # Run each queued worker explicitly so we can open during both stages.
        with patch.object(routes.threading, "Thread") as thread, patch.object(routes, "ThreadPoolExecutor") as pool:
            pool.return_value.__enter__.return_value.map.side_effect = map
            r.on_open()
            r.on_open()
            self.assertEqual(r.busy, "refresh")
            r.run("refresh")
            self.assertEqual(r.busy, "video")
            r.on_open()
            r.run("video")
            self.assertEqual(seen, [routes.SEEDS[1]])
            self.assertTrue(r.status()["video"]["ok"])
            self.assertFalse(r.busy)
            r.on_open()
            self.assertEqual([c.kwargs["args"][0] for c in thread.call_args_list], ["refresh", "video", "refresh"])

    def test_open_joins_maintenance_refresh_and_keeps_warning_when_using_cached_site(self):
        r = self.routes
        r.discover = Mock(side_effect=routes.HGCoreError("offline"))
        r.measure = lambda url: 40
        self.state.get_client.return_value = self.state.client
        r.test_video = Mock(side_effect=routes.HGCoreError("分片无效"))
        with patch.object(routes.threading, "Thread") as thread, patch.object(routes, "ThreadPoolExecutor") as pool:
            pool.return_value.__enter__.return_value.map.side_effect = map
            r.launch("refresh")
            r.on_open()
            r.run("refresh")
            r.run("video")
            self.assertEqual(thread.call_count, 2)
            self.assertIn("沿用缓存", r.warning)
            self.assertEqual(r.status()["video"]["text"], "分片无效")
            self.assertFalse(r.opening)
            self.assertFalse(r.busy)

    def test_open_queues_after_manual_work_and_follows_new_settings(self):
        r = self.routes
        r.discover = Mock(return_value=routes.SEEDS)
        r.measure = lambda url: 40
        r.test_video = Mock()
        with patch.object(routes.threading, "Thread") as thread, patch.object(routes, "ThreadPoolExecutor") as pool:
            pool.return_value.__enter__.return_value.map.side_effect = map
            r.launch("reconnect")
            r.on_open()
            r.launch("speed", queue=True)
            r.run("reconnect")
            self.assertEqual(r.busy, "refresh")
            r.launch("speed", queue=True)
            r.run("refresh")
            self.assertEqual(r.busy, "speed")
            r.run("speed")
            self.assertEqual(r.busy, "video")
            r.run("video")
            self.assertEqual(thread.call_count, 4)
            r.test_video.assert_called_once()
            self.assertFalse(r.busy)

    def test_video_http_error_reports_status_without_signed_url_and_releases_slot(self):
        self.state.get_client.return_value = self.state.client
        error = routes.HTTPError("https://example.org/media?secret", 403, "Forbidden", {}, None)
        self.routes.test_video = Mock(side_effect=error)
        self.routes.run("video")
        video = self.routes.status()["video"]
        self.assertFalse(video["ok"])
        self.assertEqual(video["text"], "视频源请求失败（HTTP 403）")
        self.state.playback.slots.release.assert_called_once()

    def test_video_status_belongs_to_site(self):
        self.state.get_client.return_value = self.state.client
        self.state.client.base = routes.SEEDS[0]
        self.routes.test_video = Mock()
        self.routes.run("video")
        self.assertTrue(self.routes.status()["video"]["ok"])
        self.state.client.base = routes.SEEDS[1]
        self.assertEqual(self.routes.status()["video"], {})


class OptimizationRegressionTests(unittest.TestCase):
    def test_online_playback_slots_isolated_from_local_media_slots(self):
        import playback as pb
        state = Mock()
        state.media = media.MediaService(lambda: Path("."), slots=1)
        state.settings.proxy_urls.return_value = []
        state.get_client.return_value.base = "https://huangguoai.com"
        state.get_client.return_value.playback.return_value = {"url": "https://test.tjyyjk.cn/main.m3u8"}
        service = pb.Playback(state, slots=1)
        with state.media.slots:
            with patch.object(pb.Playlist, "fetch", return_value=(b"#EXTM3U", "application/vnd.apple.mpegurl", None)):
                res = service.start("alice", 42, 1, True)
            self.assertEqual(res["kind"], "hls")

    def test_api_rejected_does_not_retry_across_proxies(self):
        import urllib.error
        client = hg_site.HttpClient("https://example.com", proxies=["http://p1.invalid", "http://p2.invalid"], retries=2)
        err = urllib.error.HTTPError("https://example.com/x", 404, "Not Found", {}, io.BytesIO(b"missing"))
        for opener in [client._direct, *client._proxy_openers]:
            opener.open = Mock(side_effect=err)
        with self.assertRaises(hg_site.ApiRejected):
            client.request("GET", "/x")
        total_calls = sum(o.open.call_count for o in [client._direct, *client._proxy_openers])
        self.assertEqual(total_calls, 1)

    def test_broken_renewal_result_keeps_current_playlist(self):
        import playback as pb
        first = Mock()
        first.initial = (b"#EXTM3U\n#EXTINF:3,\n1", "test", None)
        session = pb.StreamSession(first, lambda: Mock(initial=None))
        session.refresh_at = 0
        self.assertIs(session.current(), first)
        self.assertIs(session.playlist, first)

    def test_image_proxy_rejects_userinfo_and_nonstandard_port(self):
        h = server.AppHandler.__new__(server.AppHandler)
        for bad in (
            "https://user:pass@pic.hfdqcn.cn/upload_01/a.jpg",
            "https://pic.hfdqcn.cn:8443/upload_01/a.jpg",
        ):
            with self.assertRaises(hg_site.HGCoreError):
                h.handle_image(bad)

    def test_static_asset_caching_and_304(self):
        h = server.AppHandler.__new__(server.AppHandler)
        h.headers = {"Accept-Encoding": "gzip"}
        h.wfile = io.BytesIO()
        sent = {}
        h.send_response = lambda code: sent.__setitem__("status", code)
        h.send_header = lambda k, v: sent.setdefault("headers", {}).__setitem__(k, v)
        h.end_headers = lambda: None
        h.serve_static("app.js", versioned=True)
        self.assertEqual(sent["status"], 200)
        self.assertIn("immutable", sent["headers"]["Cache-Control"])
        self.assertEqual(sent["headers"].get("Content-Encoding"), "gzip")
        etag = sent["headers"]["ETag"]

        sent2 = {}
        h.headers = {"If-None-Match": etag}
        h.send_response = lambda code: sent2.__setitem__("status", code)
        h.send_header = lambda k, v: sent2.setdefault("headers", {}).__setitem__(k, v)
        h.serve_static("app.js", versioned=True)
        self.assertEqual(sent2["status"], 304)

    def test_invalid_query_int_returns_400(self):
        h = server.AppHandler.__new__(server.AppHandler)
        h.state = Mock()
        h.headers = {"X-Trim-Userid": "1001", "X-Trim-Isadmin": "true"}
        h.send_json = Mock()
        h.api_get("/api/detail", {"id": ["not-a-number"]})
        self.assertEqual(h.send_json.call_args.args[1], 400)

    def test_maintain_survives_non_os_exception(self):
        import threading
        import maintenance
        state = Mock()
        state.routes.launch.side_effect = RuntimeError("boom")
        stop = threading.Event()
        def stop_after_cleanup():
            stop.set()
        state.playback.cleanup.side_effect = stop_after_cleanup
        logs = []
        with tempfile.TemporaryDirectory() as tmp:
            state.jobs.lock = threading.Lock()
            state.jobs.jobs = {}
            state.jobs.logs_dir = Path(tmp)
            maintenance.maintain(state, Path(tmp), stop, logs.append)
        state.media.cleanup.assert_called_once()
        state.playback.cleanup.assert_called_once()
        self.assertTrue(any("boom" in msg for msg in logs))
