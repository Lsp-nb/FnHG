import hashlib
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build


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
