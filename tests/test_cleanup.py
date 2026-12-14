import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from aitestlib.cleanup import plan_cleanup


CLI = Path(__file__).resolve().parents[1] / "aitest"
RUN = "20261119-102543-purchase-orders-readonly"


class CleanTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.project = Path(workspace.name).resolve()
        self.root = self.project / ".aitest"

    def artifact(self, name, *, old=False):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("sample", encoding="utf-8")
        if old:
            past = time.time() - 8 * 86400
            os.utime(path, (past, past))
        return path

    def clean(self, *args):
        result = subprocess.run([sys.executable, str(CLI), "clean", "--project", str(self.project), *args],
                                capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_preview_and_retention_preserve_other_artifacts(self):
        old_shot = self.artifact("shots/02-FAIL.png", old=True)
        old_log = self.artifact(f"tmp/{RUN}/details.log", old=True)
        protected = [self.artifact(name, old=True) for name in (
            "shots/notes.md", "fixtures/photo.jpg", "scenarios/demo.yaml", "discovery/pages.json",
            "reports/demo.md", f"reports/{RUN}/evidence/failure.png", "journals/demo.json",
            "home/chrome-profile/profile.png", "uploads/legacy.png",
        )]
        recent_shot = self.artifact(f"shots/{RUN}/03-FAIL.png")

        preview = self.clean()
        self.assertIn(str(old_shot), preview)
        self.assertIn(str(old_log), preview)
        self.assertTrue(old_shot.exists() and old_log.exists())
        self.assertIn("已删除 2 个文件", self.clean("--apply"))
        self.assertFalse(old_shot.exists() or old_log.exists())
        for file in [*protected, recent_shot]:
            self.assertTrue(file.exists(), file)
        self.assertIn("没有符合条件的文件", self.clean("--apply"))

    def test_run_scope_with_explicit_evidence(self):
        target = self.artifact(f"shots/{RUN}/purchase-orders.readonly/02-FAIL.png")
        temporary = self.artifact(f"tmp/{RUN}/probe.json")
        evidence = self.artifact(f"reports/{RUN}/evidence/response.json")
        report = self.artifact(f"reports/{RUN}/summary.md")
        other = self.artifact(f"shots/{RUN}-retry/02-FAIL.png", old=True)
        legacy = self.artifact("shots/02-FAIL.png", old=True)
        self.assertIn("已删除 2 个文件", self.clean("--run-id", RUN, "--apply"))
        self.assertFalse(target.exists() or temporary.exists())
        self.assertTrue(evidence.exists())
        self.assertIn("已删除 1 个文件", self.clean("--run-id", RUN, "--include-evidence", "--apply"))
        self.assertFalse(evidence.exists())
        self.assertTrue(report.exists() and other.exists() and legacy.exists())

    def test_links_are_outside_the_cleanup_scope(self):
        outside = self.project / "outside"
        outside.mkdir()
        image = outside / "keep.png"
        image.write_text("keep", encoding="utf-8")
        shots = self.root / "shots"
        shots.mkdir(parents=True)
        try:
            (shots / RUN).symlink_to(outside, target_is_directory=True)
            (shots / "link.png").symlink_to(image)
            (self.root / "reports").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"符号链接不可用：{error}")
        self.assertIn("没有符合条件的文件", self.clean("--older-than", "0", "--include-evidence", "--apply"))
        self.assertTrue(image.exists() and (shots / RUN).is_symlink() and (shots / "link.png").is_symlink())

    def test_rejects_traversal_and_changed_files(self):
        path = self.artifact(f"tmp/{RUN}/data.json")
        for unsafe in ("..", "../reports", "/tmp", "run."):
            with self.assertRaises(ValueError):
                plan_cleanup(self.root, days=0, run_id=unsafe, evidence=True)
        artifact, = plan_cleanup(self.root, days=0, run_id=RUN, evidence=False)
        path.write_text("new run data", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "变更"):
            artifact.remove(self.root)
        self.assertEqual(path.read_text(encoding="utf-8"), "new run data")
