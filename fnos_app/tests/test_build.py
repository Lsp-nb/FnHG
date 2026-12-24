import hashlib
import io
import shutil
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build
import release


class ReleaseTests(unittest.TestCase):
    def test_manifest_version_is_unambiguous(self):
        self.assertEqual(build.manifest_version('os_min_version=1.1.3100\nversion=0.0.1'), '0.0.1')
        for raw in ['os_min_version=1.1.3100', 'version=0.0', 'version=0.00.2',
                    'version=0.0.1-beta', 'version=0.0.1\nversion=0.0.2']:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                build.manifest_version(raw)

    def test_compare_versions_numerically(self):
        self.assertTrue(release.should_publish('0.0.10', '0.0.9'))
        self.assertFalse(release.should_publish('0.0.9', '0.0.10'))
        self.assertFalse(release.should_publish('0.0.1', '0.0.1'))

    def test_version_correction_is_limited_to_the_misnumbered_release(self):
        before = 'd8370c957cee8c0f8b5118ad6d76194a073f0b8d'
        self.assertTrue(release.should_publish('0.1.1', '0.1.4', before=before))
        self.assertFalse(release.should_publish('0.1.1', '0.1.4', before='a' * 40))
        self.assertFalse(release.should_publish('0.1.1', '0.1.4'))
        self.assertFalse(release.should_publish('0.1.0', '0.1.4', before=before))
        self.assertFalse(release.should_publish('0.1.1', '0.1.3', before=before))
        self.assertTrue(release.should_publish('0.1.2', '0.1.1'))

    def test_notes_only_describe_the_matching_release(self):
        log = '## 0.0.10 · 示例\n错误章节\n## 0.0.1 · 正式版\n### 播放\n本次内容\n## 0.0.2\n其他章节'
        notes = release.release_notes('0.0.1', log, '')
        self.assertIn('本次内容', notes)
        self.assertNotIn('章节', notes)
        self.assertIn('未签名', notes)
        self.assertIn('huangguo-0.0.1-x86_64.fpk.sha256', notes)
        self.assertIn('huangguo-0.0.1-arm64.fpk.sha256', notes)
        self.assertIn('aarch64', notes)
        self.assertIn('新内容', release.release_notes('0.0.3', log, '0.0.3 新内容'))
        self.assertNotIn('其他章节', release.release_notes('0.0.3', log, '0.0.2 其他章节'))

    def test_architecture_names_and_staged_manifests(self):
        expected = {'x86': 'huangguo-0.0.2-x86_64.fpk', 'arm': 'huangguo-0.0.2-arm64.fpk'}
        self.assertEqual(build.target_names('0.0.2'), expected)
        source = build.PACKAGE / 'manifest'
        original = source.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / 'manifest'
            for platform, filename in expected.items():
                self.assertEqual(build.target_names('0.0.2', platform), {platform: filename})
                manifest.write_bytes(original)
                build.set_platform(manifest.parent, platform)
                fields = build.manifest_fields(manifest.read_text('utf8'))
                self.assertEqual(fields['platform'], platform)
                self.assertEqual(fields['appname'], 'huangguo')
                self.assertEqual(source.read_bytes(), original)
            with self.assertRaises(ValueError):
                build.set_platform(manifest.parent, 'armv7')
            for content in ('version=0.0.2', 'platform=x86' + chr(10) + 'platform=arm'):
                manifest.write_text(content, 'utf8')
                with self.assertRaises(ValueError):
                    build.set_platform(manifest.parent, 'arm')

    def test_existing_second_package_prevents_partial_build(self):
        version = build.manifest_version((build.PACKAGE / 'manifest').read_text('utf8'))
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / build.target_names(version)['arm']
            old.write_bytes(b'existing build')
            with (
                patch.object(sys, 'argv', ['build.py', '--out', tmp, '--nosign']),
                patch.object(shutil, 'which', return_value='fnpack'),
                patch.object(build.subprocess, 'run') as run,
                patch.object(sys, 'stderr', io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                build.main()
            run.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [old])
            self.assertEqual(old.read_bytes(), b'existing build')

    def test_same_version_player_edit_changes_only_its_asset_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = shutil.copytree(build.PACKAGE, Path(tmp) / 'huangguo')
            web = src / 'app/www'
            version = build.manifest_version((src / 'manifest').read_text('utf8'))
            build.prepare_version(src)
            original = (web / 'index.html').read_text('utf8')
            before = build.asset_url(web, 'player.js', version)
            self.assertIn(before, original)
            with (web / 'player.js').open('ab') as player:
                player.write(b'\n// change')
            build.prepare_version(src)
            after = build.asset_url(web, 'player.js', version)
            self.assertNotEqual(before, after)
            self.assertEqual(original.replace(before, after), (web / 'index.html').read_text('utf8'))

    def test_manifest_only_bump_updates_staged_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = shutil.copytree(build.PACKAGE, Path(tmp) / 'huangguo')
            manifest = src / 'manifest'
            old = manifest.read_text('utf8')
            version = build.manifest_version(old)
            new = version.rsplit('.', 1)[0] + '.' + str(int(version.split('.')[-1]) + 1)
            manifest.write_text(old.replace('version=' + version + '\n', 'version=' + new + '\n'), 'utf8')
            build.prepare_version(src)
            self.assertIn('changelog=' + new + ' ', manifest.read_text('utf8'))
            self.assertIn(f'VERSION = "{new}"', (src / 'app/server.py').read_text('utf8'))
            web = src / 'app/www'
            html = (web / 'index.html').read_text('utf8')
            self.assertIn('app.js?v=' + new, html)
            self.assertIn('artplayer.min.js?v=5.4.0', html)
            self.assertIn('hls.min.js?v=1.6.15', html)
            self.assertIn('fn-callback.js?v=' + new, (web / 'fn-callback.html').read_text('utf8'))


class AssetBuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name)
        self.module = self.src / 'app/www' / build.ASSETS[0][0]
        self.module.parent.mkdir(parents=True)

    def test_offline_module_is_verified(self):
        self.module.write_bytes(b'wrong version')
        with patch.object(build, 'urlopen') as fetch:
            with self.assertRaisesRegex(ValueError, 'unmodified'):
                build.prepare_modules(self.src)
            fetch.assert_not_called()

    def test_unexpected_archive_is_rejected(self):
        with patch.object(build, 'urlopen', return_value=io.BytesIO(b'unexpected')):
            with self.assertRaisesRegex(ValueError, 'checksum'):
                build.prepare_modules(self.src)
        self.assertFalse(self.module.exists())

    def test_stage_only_verified_module(self):
        buf = io.BytesIO()
        content = b'export const TrimApp = {}'
        with tarfile.open(fileobj=buf, mode='w:gz') as archive:
            entry = tarfile.TarInfo('package/dist/index.js')
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
        data = buf.getvalue()
        asset = (self.module.name, 'fixture.tgz', entry.name,
                 hashlib.sha256(data).hexdigest(), hashlib.sha256(content).hexdigest())
        with patch.object(build, 'ASSETS', (asset,)):
            with patch.object(build, 'urlopen', return_value=io.BytesIO(data)) as fetch:
                build.prepare_modules(self.src)
                build.prepare_modules(self.src)
                fetch.assert_called_once_with('https://registry.npmjs.org/fixture.tgz', timeout=30)
        self.assertEqual(self.module.read_bytes(), content)

    def test_desktop_icons_are_generated_in_clean_package(self):
        for name in ('ICON.PNG', 'ICON_256.PNG'):
            (self.src / name).write_bytes((build.PACKAGE / name).read_bytes())
        build.prepare_icons(self.src)
        for size, name in ((64, 'ICON.PNG'), (256, 'ICON_256.PNG')):
            icon = self.src / f'app/ui/images/icon_{size}.png'
            self.assertEqual(icon.read_bytes(), (build.PACKAGE / name).read_bytes())
