import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / "huangguo"
git = shutil.which("git")
bash = Path(git).parents[1] / "bin/bash.exe" if os.name == "nt" and git else shutil.which("bash")


class LifecycleTests(unittest.TestCase):
    def test_install_directory_and_desktop_access(self):
        wizard = json.loads((ROOT / "wizard/install").read_text("utf8"))[0]["items"][0]
        self.assertEqual(wizard["field"], "wizard_storage_mode")
        self.assertEqual(wizard["initValue"], "choose")
        self.assertEqual([option["value"] for option in wizard["options"]], ["choose", "default"])
        self.assertIn("手动选择", wizard["options"][0]["label"])
        self.assertEqual([o["value"] for o in wizard["options"] if "推荐" in o["label"]], ["choose"])
        manifest = (ROOT / "manifest").read_text("utf8").splitlines()
        self.assertIn("disable_authorization_path=false", manifest)
        self.assertIn("micro_app=true", manifest)
        resource = json.loads((ROOT / "config/resource").read_text("utf8"))
        self.assertEqual(resource["data-share"]["shares"][0]["name"], "huangguo/downloads")
        self.assertEqual(resource["api-scope"], ["trim.file.sharedAccess"])
        entry = json.loads((ROOT / "app/ui/config").read_text("utf8"))[".url"]["huangguo.main"]
        self.assertIs(entry["allUsers"], False)
        self.assertEqual(entry["control"]["accessPerm"], "editable")
        self.assertEqual(entry["gatewaySocket"], "app.sock")

    @unittest.skipUnless(bash and Path(bash).exists(), "Requires Bash")
    def test_storage_prompt_only_for_new_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            scripts = shutil.copytree(ROOT / "cmd", directory / "cmd")
            marker = directory / ".choose-download-dir"

            def invoke(script, mode=None):
                env = os.environ.copy()
                env.pop("wizard_storage_mode", None)
                if mode is not None:
                    env["wizard_storage_mode"] = mode
                subprocess.run([bash, "-c", 'export TRIM_PKGVAR="$PWD"; bash "$1"', "test",
                                (scripts / script).as_posix()], cwd=tmp, check=True,
                               env=env)

            for mode, guided in [(None, True), ("default", False), ("", True), ("choose", True)]:
                invoke("install_callback", mode)
                self.assertEqual(marker.is_dir(), guided)

            # An upgrade can follow a first run where the user left the prompt open.
            invoke("upgrade_callback")
            self.assertFalse(marker.exists())
            (directory / "browser.id").write_text("existing", encoding="utf8")
            invoke("install_callback", "choose")
            self.assertFalse(marker.exists())
            (directory / "browser.id").unlink()
            config = directory / "config.json"
            config.write_text('{"output_dir":"/existing"}', encoding="utf8")
            for script in ("install_callback", "upgrade_callback"):
                marker.mkdir()
                invoke(script)
                self.assertFalse(marker.exists())
                self.assertEqual(json.loads(config.read_text("utf8")), {"output_dir": "/existing"})

    def test_wizard(self):
        item = json.loads((ROOT / "wizard/uninstall").read_text("utf8"))[0]["items"][0]
        self.assertEqual((item["type"], item["field"], item["initValue"]),
                         ("radio", "wizard_data_action", "keep"))
        self.assertEqual([x["value"] for x in item["options"]], ["keep", "delete"])
        self.assertTrue(item["rules"][0]["required"])

    @unittest.skipUnless(bash and Path(bash).exists(), "Requires Bash")
    def test_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "test space/@appdata/huangguo"
            root.mkdir(parents=True)
            managed = ["install-dir", "config.log", "browser.id", "personal.sqlite3", "personal.sqlite3-journal", "config.json", "jobs.json", "library.json", "routes.json",
                       "download_records.json", "media_hosts.txt", "app.log.1",
                       "logs/0123456789ab.log", "logs/0123456789ab.log.1",
                       "cache/images/" + "a"*64 + ".jpg"]
            protected = ["downloads/cover.jpg", "downloads/image.png", "downloads/EP01.mp4", "downloads/.folder_id.txt",
                         "logs/personal.log", "cache/images/cover.jpg", "other.json"]
            for name in managed + protected:
                p = root / name
                p.parent.mkdir(exist_ok=True, parents=True)
                p.write_bytes(b"sample")

            def invoke(action, script="uninstall_callback", directory=root, ok=True):
                env = dict(os.environ, TRIM_APPNAME="huangguo")
                env.pop("wizard_data_action", None)
                if action is not None:
                    env["wizard_data_action"] = action
                result = subprocess.run([bash, "-c", 'export TRIM_PKGVAR="$PWD"; bash "$1"',
                                         "test", (ROOT / "cmd" / script).as_posix()],
                                        cwd=directory, env=env, capture_output=True)
                self.assertEqual(result.returncode == 0, ok, result.stderr)

            (root / ".choose-download-dir").mkdir()
            invoke("delete", "uninstall_init")
            invoke("delete", "upgrade_callback")
            invoke("delete", directory=root.parent, ok=False)
            for action in (None, "", "unknown", "keep"):
                invoke(action)
                self.assertTrue(all((root / n).exists() for n in managed + protected))
            invoke("delete")
            invoke("delete")
            self.assertFalse((root / ".choose-download-dir").exists())
            self.assertFalse(any((root / n).exists() for n in managed))
            for name in protected:
                self.assertEqual((root / name).read_bytes(), b"sample")
