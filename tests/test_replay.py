import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from aitestlib import scenario


CLI = Path(__file__).resolve().parents[1] / "aitest"


class ReplayParametersTest(unittest.TestCase):
    def test_included_parameters_bind_independently_for_each_run(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "_form.yaml").write_text(
                "parameters: [company]\nsteps:\n  - select: {企业: '${company}'}\n", encoding="utf-8")
            path = directory / "add.yaml"
            path.write_text("includes: [_form.yaml]\nsteps:\n  - cancel\n", encoding="utf-8")
            plan = scenario.load(path)
            for company in ("甲公司", "乙公司"):
                bound = scenario.bind_parameters(plan, {"company": company})
                step = scenario.render(bound["steps"][0], bound["vars"])
                self.assertEqual(step, {"select": {"企业": company}})
            self.assertNotIn("vars", plan)

    def test_invalid_parameters_fail_before_attempting_cdp(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "add.yaml"
            path.write_text("parameters: [company]\nsteps: [cancel]\n", encoding="utf-8")
            for options, expected in (
                ([], "缺少场景参数：company"),
                (["--param", "other=x"], "未声明的场景参数：other"),
                (["--param", "company=x", "--param", "company=y"], "参数名不能重复"),
            ):
                with self.subTest(options=options):
                    result = subprocess.run([sys.executable, str(CLI), "run", str(path), *options],
                                            capture_output=True, text=True, encoding="utf-8")
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(expected, result.stderr)


class ReplayCheckboxTest(unittest.IsolatedAsyncioTestCase):
    async def test_checkbox_assertion_only_reads_and_reports_ambiguity(self):
        engine = AsyncMock()
        control = {"group": "付款", "row": "地址", "column": "必填", "checked": True}
        engine.checkbox.return_value = {"count": 2}
        _, fails = await scenario.observe(engine, {"checkbox": control}, 0)
        self.assertIn("命中 2 个", fails[0])
        engine.checkbox.assert_awaited_once_with(**control, read_only=True)
        engine.dump.assert_not_awaited()

    async def test_checkbox_requires_explicit_boolean_target(self):
        engine = AsyncMock()
        with self.assertRaisesRegex(ValueError, "布尔 checked"):
            await scenario.execute_action(engine, "checkbox", {"selector": "#address", "checked": "false"})
        engine.checkbox.assert_not_awaited()
