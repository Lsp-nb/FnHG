import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / 'huangguo' / 'app'
sys.path.insert(0, str(APP))
import fn_access
from hg_common import HGCoreError, Settings


class SharedAccessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        self.default = self.state / 'downloads'
        self.extra = self.state / '共享 剧集'
        env = patch.dict(os.environ, TRIM_API_TOKEN='test-only', TRIM_DATA_ACCESSIBLE_PATHS=str(self.extra))
        env.start()
        self.addCleanup(env.stop)

    def gateway(self, result, status=200, size=None):
        raw = result if isinstance(result, bytes) else json.dumps(result).encode('utf8')
        response = f'HTTP/1.1 {status} Result' + chr(13) + chr(10)
        response += f'Content-Length: {len(raw) if size is None else size}' + (chr(13) + chr(10)) * 2
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(response.encode('ascii') + raw)
        with patch.object(fn_access.socket, 'AF_UNIX', 1, create=True), \
                patch.object(fn_access.socket, 'socket', return_value=sock):
            paths = fn_access.shared_folders()
        sock.connect.assert_called_once_with('/var/run/trim_open_gateway_apiscope.socket')
        sock.settimeout.assert_called_once_with(fn_access._TIMEOUT)
        sock.close.assert_called_once()
        request = b''.join(call.args[0] for call in sock.sendall.call_args_list)
        return paths, request

    def test_gateway_request_and_token_rotation(self):
        reply = {'code': 0, 'data': {'paths': [str(self.extra)] * 2}}
        for token in ('first-fake', 'second-fake'):
            os.environ['TRIM_API_TOKEN'] = token
            paths, request = self.gateway(reply)
            self.assertEqual(paths, [self.extra])
            lines = request.decode().splitlines()
            self.assertEqual(lines[0], 'POST /api/v1/trimapp HTTP/1.1')
            self.assertIn('Authorization: Bearer ' + token, lines)
            body = json.loads(lines[-1])
            self.assertTrue(body.pop('reqId'))
            self.assertEqual(body, {'req': 'trim.file.getSharedAccessibleFolders', 'data': {}, 'appName': 'huangguo'})
        self.assertEqual(self.gateway({'code': 0, 'data': {'paths': []}})[0], [])

    def test_invalid_gateway_response_never_grants(self):
        valid = {'code': 0, 'data': {'paths': [str(self.extra)]}}
        self.assertIsNone(self.gateway(valid, status=403)[0])
        self.assertIsNone(self.gateway(valid, size=4096)[0])
        with patch.object(fn_access, '_MAX_BYTES', 12):
            self.assertIsNone(self.gateway(valid)[0])
        for result in [b'bad', [], {}, {'code': 0}, {**valid, 'code': False}, {**valid, 'code': 1},
                       {**valid, 'reqId': 'other'}, {'code': 0, 'data': {'paths': str(self.extra)}}]:
            with self.subTest(result=result):
                self.assertIsNone(self.gateway(result)[0])
        for value in ['', None, 2, 'relative/path', str(self.state.anchor), str(self.extra / '..'),
                      str(self.extra) + chr(0), str(self.extra) + chr(10)]:
            with self.subTest(path=value):
                self.assertIsNone(self.gateway({'code': 0, 'data': {'paths': [str(self.extra), value]}})[0])

    def test_no_gateway_needed_for_default_and_no_token_in_config(self):
        with patch.object(fn_access, 'shared_folders') as query:
            settings = Settings(self.state, self.default)
            settings.save({'output_dir': 'series', 'allowed_roots': [str(self.extra)], 'TRIM_API_TOKEN': 'test-only'})
            self.assertEqual(settings.output_root(), self.default / 'series')
            self.assertEqual(settings.allowed_roots(), [self.default])
            self.assertNotIn('test-only', json.dumps(settings.public()))
            self.assertNotIn('test-only', settings.path.read_text('utf8'))
            query.assert_not_called()

    def test_picker_uses_version_independently_of_startup_paths(self):
        os.environ.pop('TRIM_API_TOKEN')
        for part in ('MAJOR', 'MINOR', 'BUILD'):
            os.environ.pop('TRIM_SYS_VERSION_' + part, None)
        settings = Settings(self.state, self.default)
        for raw, version, supported in [
                ('1.2.1202', '1.2.1202', True), ('1.2.401', '1.2.0401', True),
                ('fnOS v1.2.0400', '1.2.0400', False), ('1.1.3100', '1.1.3100', False),
                ('v1.10.0001-beta', '1.10.0001', True), ('unknown', '', True), ('', '', True)]:
            with self.subTest(raw=raw), patch.dict(os.environ, TRIM_SYS_VERSION=raw):
                self.assertEqual(settings.refresh_access_info(), {
                    'access_mode': 'startup', 'picker_supported': supported, 'system_version': version})
                self.assertEqual(settings.allowed_roots(), [self.default, self.extra])

    def test_dynamic_failure_does_not_restore_startup_grants_or_hide_picker(self):
        settings = Settings(self.state, self.default)
        with patch.dict(os.environ, TRIM_SYS_VERSION='missing', TRIM_SYS_VERSION_MAJOR='1',
                        TRIM_SYS_VERSION_MINOR='2', TRIM_SYS_VERSION_BUILD='1202'),                 patch.object(fn_access, 'shared_folders', side_effect=[[self.extra], None, None]):
            info = settings.refresh_access_info()
            self.assertEqual(info, {'system_version': '1.2.1202', 'access_mode': 'live', 'picker_supported': True})
            self.assertEqual(settings.allowed_roots(), [self.default, self.extra])
            for _ in range(2):
                info = settings.refresh_access_info()
                self.assertEqual(info['access_mode'], 'unavailable')
                self.assertTrue(info['picker_supported'])
                self.assertEqual(settings.allowed_roots(), [self.default])
                os.environ.pop('TRIM_API_TOKEN', None)

    def test_startup_grants_are_updated_after_service_restart(self):
        os.environ.pop('TRIM_API_TOKEN')
        current = Settings(self.state, self.default)
        os.environ['TRIM_DATA_ACCESSIBLE_PATHS'] = str(self.state / 'new')
        restarted = Settings(self.state, self.default)
        self.assertEqual(current.allowed_roots(), [self.default, self.extra])
        self.assertEqual(restarted.allowed_roots(), [self.default, self.state / 'new'])
        self.assertEqual(restarted.refresh_access_info()['access_mode'], 'startup')

    def test_legacy_roots_without_open_api(self):
        os.environ.pop('TRIM_API_TOKEN')
        os.environ['TRIM_DATA_ACCESSIBLE_PATHS'] = os.pathsep.join(['relative', str(self.extra), str(self.extra)])
        settings = Settings(self.state, self.default)
        self.assertFalse(settings.refresh_access())
        self.assertEqual(settings.allowed_roots(), [self.default, self.extra])
        self.assertEqual(settings.output_root(candidate=self.extra), self.extra)

    def test_revoke_and_reauthorise_with_running_service(self):
        settings = Settings(self.state, self.default)
        settings.save({'output_dir': str(self.extra / 'video')})
        with patch.object(fn_access, 'shared_folders', return_value=[self.extra]) as query:
            self.assertTrue(settings.refresh_access())
            self.assertEqual(settings.public()['allowed_roots'], [str(self.default), str(self.extra)])
            self.assertEqual(settings.output_root(create=False), self.extra / 'video')
            query.assert_called_once()
            with self.assertRaises(HGCoreError):
                settings.output_root(candidate=str(self.extra) + '-other')
            query.return_value = []
            with self.assertRaises(HGCoreError):
                settings.output_root()
            self.assertFalse(self.extra.exists())
            self.assertTrue(settings.refresh_access())
            self.assertEqual(settings.public()['allowed_roots'], [str(self.default)])
            query.return_value = [self.extra]
            self.assertEqual(settings.output_root(), self.extra / 'video')
            query.return_value = None
            self.assertFalse(settings.refresh_access())
            self.assertEqual(settings.allowed_roots(), [self.default])
            with self.assertRaises(HGCoreError):
                settings.output_root(create=False)
            self.assertEqual(settings.output_root(candidate=''), self.default)

    def test_timeout_never_reinstates_startup_paths(self):
        settings = Settings(self.state, self.default)
        with patch.object(fn_access.socket, 'AF_UNIX', 1, create=True), \
                patch.object(fn_access._Gateway, 'connect', side_effect=TimeoutError('test-only')):
            self.assertFalse(settings.refresh_access())
            with self.assertRaises(HGCoreError) as failure:
                settings.output_root(candidate=self.extra)
            self.assertNotIn('test-only', str(failure.exception))
        os.environ.pop('TRIM_API_TOKEN')
        self.assertFalse(settings.refresh_access())
        self.assertEqual(settings.allowed_roots(), [self.default])

    def test_read_only_directory_is_not_accepted_for_downloads(self):
        settings = Settings(self.state, self.default)
        self.extra.mkdir()
        with patch.object(fn_access, 'shared_folders', return_value=[self.extra]), patch('os.access', return_value=False):
            self.assertEqual(settings.output_root(create=False, candidate=self.extra), self.extra)
            with self.assertRaisesRegex(HGCoreError, '无法写入'):
                settings.output_root(candidate=self.extra)
