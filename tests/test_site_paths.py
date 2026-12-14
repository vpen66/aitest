import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from aitestlib import paths
from aitestlib.cleanup import artifact_roots, plan_cleanup


CLI = Path(__file__).resolve().parents[1] / "aitest"


class PathsTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.project = Path(workspace.name).resolve()
        env = mock.patch.dict(os.environ, {"AITEST_SITE": ""})
        env.start()
        self.addCleanup(env.stop)

    def config(self, data):
        paths.save_config(self.project, data)

    def test_legacy_when_nothing_configured(self):
        site = paths.resolve(self.project)
        self.assertIsNone(site.name)
        self.assertEqual(site.root, self.project / ".aitest")

    def test_explicit_site_and_env(self):
        self.assertEqual(paths.resolve(self.project, site="A1").root,
                         self.project / ".aitest" / "sites" / "a1")
        with mock.patch.dict(os.environ, {"AITEST_SITE": "a2"}):
            self.assertEqual(paths.resolve(self.project).name, "a2")

    def test_default_site(self):
        self.config({"default_site": "b2b-admin"})
        self.assertEqual(paths.resolve(self.project).root,
                         self.project / ".aitest" / "sites" / "b2b-admin")

    def test_malformed_config_falls_back(self):
        self.config({"default_site": 123, "sites": {"x": {"origin": 7}, "y": "bad"}})
        self.assertIsNone(paths.resolve(self.project).name)
        self.assertIsNone(paths.resolve(self.project, origin="https://example.com").name)

    def test_origin_match_beats_default(self):
        self.config({"default_site": "b2b-admin",
                     "sites": {"b2b-enterprise": {"origin": "https://enterprise.example.com"},
                               "b2b-admin": {"origin": "https://admin.example.com"}}})
        site = paths.resolve(self.project, origin="https://enterprise.example.com/orders?x=1")
        self.assertEqual(site.name, "b2b-enterprise")
        self.assertEqual(site.source, "页面 origin 匹配")

    def test_unregistered_origin_falls_back(self):
        self.config({"sites": {"b2b-enterprise": {"origin": "https://enterprise.example.com"}}})
        self.assertIsNone(paths.resolve(self.project, origin="https://other.example.com").name)

    def test_explicit_site_rejects_mismatched_origin(self):
        self.config({"sites": {"b2b-admin": {"origin": "https://admin.example.com"}}})
        with self.assertRaises(ValueError) as caught:
            paths.resolve(self.project, site="b2b-admin", origin="https://enterprise.example.com")
        self.assertIn("--allow-site-mismatch", str(caught.exception))
        site = paths.resolve(self.project, site="b2b-admin", origin="https://enterprise.example.com",
                             allow_mismatch=True)
        self.assertEqual(site.name, "b2b-admin")

    def test_site_name_must_be_a_safe_directory(self):
        for bad in ("../escape", "a/b", "A B", "", "站 点"):
            with self.assertRaises(ValueError):
                paths.validate_name(bad)

    def test_origin_normalization(self):
        self.assertEqual(paths.origin_of("HTTPS://Example.COM:443/a?b=1"), "https://example.com")
        self.assertEqual(paths.origin_of("http://example.com:8080/x"), "http://example.com:8080")
        self.assertIsNone(paths.origin_of("about:blank"))
        self.assertIsNone(paths.origin_of("https://example.com:bad/x"))

    def test_slug_from_origin(self):
        self.assertEqual(paths.slug_from_origin("https://enterprise.demo.example.com:8443"),
                         "enterprise-demo-example-com")


class ArtifactRootsTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.project = Path(workspace.name).resolve()
        self.root = self.project / ".aitest"

    def artifact(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("sample", encoding="utf-8")
        return path

    def test_legacy_and_site_roots(self):
        legacy = self.artifact("shots/run-1/a.png")
        site = self.artifact("sites/b2b/shots/run-1/b.png")
        bases = artifact_roots(self.root)
        self.assertEqual(bases, [self.root, self.root / "sites" / "b2b"])
        found = {entry.path for base in bases
                 for entry in plan_cleanup(base, days=0, run_id=None, evidence=False)}
        self.assertEqual(found, {legacy, site})

    def test_site_filter_and_validation(self):
        self.artifact("sites/b2b/shots/run-1/a.png")
        self.artifact("sites/other/shots/run-1/b.png")
        self.assertEqual(artifact_roots(self.root, site="b2b"),
                         [self.root / "sites" / "b2b"])
        for bad in ("../x", "a/b", ".."):
            with self.assertRaises(ValueError):
                artifact_roots(self.root, site=bad)
        self.assertIn(self.root, artifact_roots(self.root, site=""))


class SiteCliTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.project = Path(workspace.name).resolve()
        self.env = {**os.environ, "AITEST_SITE": "", "AITEST_HOME": str(self.project / ".home")}

    def cli(self, *argv):
        return subprocess.run([sys.executable, str(CLI), *argv], capture_output=True, text=True,
                              env=self.env, timeout=60)

    def test_add_use_current_and_migrate(self):
        legacy = self.project / ".aitest" / "scenarios" / "a.yaml"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text("name: a\n", encoding="utf-8")

        added = self.cli("site", "add", "b2b-enterprise", "--origin", "https://enterprise.example.com",
                         "--project", str(self.project))
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertIn("b2b-enterprise", added.stdout)

        used = self.cli("site", "use", "b2b-enterprise", "--project", str(self.project))
        self.assertEqual(used.returncode, 0, used.stderr)

        current = self.cli("site", "current", "--project", str(self.project))
        self.assertEqual(current.returncode, 0, current.stderr)
        self.assertEqual(current.stdout.strip(), str(self.project / ".aitest" / "sites" / "b2b-enterprise"))

        preview = self.cli("site", "migrate", "b2b-enterprise", "--project", str(self.project))
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertTrue(legacy.exists(), "预览不应改动文件")

        applied = self.cli("site", "migrate", "b2b-enterprise", "--apply", "--project", str(self.project))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertFalse(legacy.exists())
        self.assertTrue((self.project / ".aitest" / "sites" / "b2b-enterprise" / "scenarios" / "a.yaml").exists())

        listed = self.cli("site", "list", "--project", str(self.project))
        self.assertIn("b2b-enterprise", listed.stdout)
        self.assertIn("默认", listed.stdout)

    def test_site_rejects_unknown_use(self):
        result = self.cli("site", "use", "nope", "--project", str(self.project))
        self.assertEqual(result.returncode, 2)
        self.assertIn("还没登记", result.stderr)


if __name__ == "__main__":
    unittest.main()
