import asyncio
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aitestlib import rules, scenario, suite
from aitestlib.cli import _cmd_planned_suite, build_parser


ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "examples/workflow/purchase-rules.yaml"
WORKERS = ROOT / "examples/workflow/workers.yaml"


class RuleWorkflowTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.workspace = Path(workspace.name)

    def test_generate_api_boundaries_and_ui_with_existing_yaml_runner_format(self):
        paths = rules.generate(PLAN, self.workspace)
        self.assertEqual(len(paths), 4)
        amounts = {"below": ("-0.01", 400), "at": ("0.00", 400), "above": ("0.01", 200)}
        for case, (amount, status) in amounts.items():
            data = scenario.load(str(self.workspace / f"purchase-draft-amount.{case}.yaml"))
            self.assertIn("PURCHASE-01", data["source"])
            self.assertEqual(data["covers"], ["backend/purchase/*"])
            self.assertEqual(data["steps"][0]["api"]["body"]["amount"], amount)
            self.assertEqual(data["steps"][0]["api"]["expect_status"], status)
            self.assertEqual(data["steps"][0]["api"]["path"], "${draft_path}")
        ui = scenario.load(str(self.workspace / "purchase-draft-amount-ui.zero-message.yaml"))
        self.assertEqual(ui["steps"][4]["expect"], {"error": "金额必须大于零", "no_write": True})

    def test_generate_rejects_missing_expectation_source_before_writing(self):
        plan = scenario.yaml.safe_load(PLAN.read_text(encoding="utf-8"))
        plan["rules"][0].pop("source")
        with self.assertRaisesRegex(ValueError, "需要 source"):
            rules.compile_plan(plan)
        handwritten = self.workspace / "purchase-draft-amount.at.yaml"
        handwritten.write_text("name: 手写用例\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "不会覆盖手写"):
            rules.generate(PLAN, self.workspace)
        self.assertEqual(list(self.workspace.iterdir()), [handwritten])
        self.assertEqual(handwritten.read_text(encoding="utf-8"), "name: 手写用例\n")

    def test_selection_matches_backend_frontend_and_falls_back_on_unknown(self):
        paths = list(map(str, rules.generate(PLAN, self.workspace)))
        legacy = self.workspace / "legacy.yaml"
        legacy.write_text("steps: [{expect: ready}]\n", encoding="utf-8")
        paths.append(str(legacy))
        backend, _ = suite.select_paths(paths, ["backend/purchase/Draft.java"])
        self.assertEqual(backend, paths)
        frontend, _ = suite.select_paths(paths, ["frontend/purchase/forms/Draft.vue"])
        self.assertEqual([Path(path).name for path in frontend],
                         ["purchase-draft-amount-ui.zero-message.yaml", "legacy.yaml"])
        fallback, reason = suite.select_paths(paths, ["frontend/purchase/Draft.vue", "shared/format.py"])
        self.assertEqual(fallback, paths)
        self.assertIn("回退全套件", reason)
        self.assertEqual(suite.select_paths(paths, [])[0], [])

    def test_cli_preview_composes_git_selection_and_worker_planning_offline(self):
        repo = self.workspace

        def git(*args):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

        git("init", "-q")
        output = repo / ".aitest" / "generated"
        rules.generate(PLAN, output)
        (repo / ".gitignore").write_text(".aitest/\n", encoding="utf-8")
        git("add", ".gitignore")
        git("-c", "user.email=aitest@example.test", "-c", "user.name=aitest", "-c", "commit.gpgsign=false",
            "commit", "-qm", "base")
        frontend = repo / "frontend" / "purchase"
        frontend.mkdir(parents=True)
        (frontend / "Draft.vue").touch()
        result = subprocess.run([sys.executable, str(ROOT / "aitest"), "run", "--suite", str(output),
                                 "--changed", "HEAD", "--workers", str(WORKERS), "--list"],
                                cwd=repo, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("选中 1/4", result.stdout)
        self.assertIn("purchase-draft-amount-ui.zero-message.yaml", result.stdout)
        self.assertNotIn("purchase-draft-amount.above.yaml", result.stdout)


class FakeEngine:
    instances = []
    reject_invalid = True

    def __init__(self, endpoint, target):
        self.endpoint = endpoint
        self.target = target
        self.closed = False
        self.amount = "1.00"
        self.paths = []
        self.instances.append(self)

    async def open(self):
        return self

    async def close(self):
        self.closed = True

    async def dump(self):
        return {"text": self.target["text"]}

    def mark(self):
        return 0

    def since(self, mark):
        return []

    def writes_since(self, mark):
        return []

    async def shot(self, path):
        Path(path).touch()

    async def api(self, method, path, body, base):
        self.paths.append(path)
        await asyncio.sleep(0)
        if method == "PUT":
            if self.reject_invalid and body["amount"] in {"-0.01", "0.00"}:
                return {"status": 400, "body": "{}"}
            self.amount = body["amount"]
        return {"status": 200, "body": f'{{"amount":"{self.amount}"}}'}


class WorkerWorkflowTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FakeEngine.instances = []
        self.workers = suite.load_workers(str(WORKERS))

    @staticmethod
    def target(worker):
        return worker.endpoint, {"text": worker.guard["text"]}

    async def test_worker_runs_are_concurrent_and_never_share_an_engine(self):
        together = asyncio.Event()
        workers_running = set()

        async def run_case(case, engine, worker):
            self.assertEqual(engine.endpoint, worker.endpoint)
            workers_running.add(worker.scope)
            if len(workers_running) == 2:
                together.set()
            await asyncio.wait_for(together.wait(), timeout=1)
            return 0, False

        with patch.object(suite, "_worker_target", self.target), patch.object(suite, "Engine", FakeEngine):
            outcome = await suite.run_parallel([("a",), ("b",)], self.workers, run_case)
        self.assertEqual(outcome, (0, False))
        self.assertEqual(len(workers_running), 2)
        self.assertTrue(all(engine.closed for engine in FakeEngine.instances))

    async def test_workers_refuse_shared_browser_or_wrong_identity(self):
        execute = AsyncMock()
        with patch.object(suite, "_worker_target", return_value=("same-browser", {})):
            with self.assertRaisesRegex(ValueError, "同一个 Chrome"):
                await suite.run_parallel([("a",)], self.workers, execute)
        with patch.object(suite, "_worker_target", side_effect=lambda w: (w.endpoint, {"text": "错误账号"})), \
                patch.object(suite, "Engine", FakeEngine):
            with self.assertRaisesRegex(ValueError, "身份核对失败"):
                await suite.run_parallel([("a",)], self.workers, execute)
        execute.assert_not_awaited()
        self.assertTrue(all(engine.closed for engine in FakeEngine.instances))

    async def test_cleanup_failure_retires_worker_without_running_next_case(self):
        execute = AsyncMock(return_value=(1, True))
        with patch.object(suite, "_worker_target", self.target), patch.object(suite, "Engine", FakeEngine), \
                redirect_stdout(StringIO()):
            outcome = await suite.run_parallel([("a",), ("b",)], self.workers[:1], execute)
        self.assertEqual(outcome, (1, True))
        execute.assert_awaited_once()

    async def test_write_fixture_must_be_different_for_each_worker(self):
        case = rules.compile_plan(scenario.yaml.safe_load(PLAN.read_text(encoding="utf-8")))
        data = case["purchase-draft-amount.at.yaml"]
        suite.validate_parallel(data, "case", self.workers)
        self.workers[1].variables["draft_path"] = self.workers[0].variables["draft_path"]
        with self.assertRaisesRegex(ValueError, "draft_path 必须互不相同"):
            suite.validate_parallel(data, "case", self.workers)

    async def test_serial_cases_keep_their_order_between_parallel_batches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = []
            for name, independent in (("10", True), ("20", False), ("30", True)):
                path = root / f"{name}.yaml"
                path.write_text(scenario.yaml.safe_dump({"parallel": independent, "steps": [{"expect": "scope"}]}),
                                encoding="utf-8")
                files.append(str(path))
            args = build_parser().parse_args(["run", "--suite", directory, "--workers", str(WORKERS)])
            events = []
            serial = FakeEngine("serial", {"text": "scope"})

            async def batch(cases, workers, execute):
                events.append(("parallel", Path(cases[0][0]).stem))
                return 0, False

            async def execute_case(args, engine, path, *unused, **kwargs):
                self.assertIs(engine, serial)
                events.append(("serial", Path(path).stem))
                return 0, False

            with patch.object(suite, "run_parallel", batch), patch("aitestlib.cli._open", return_value=serial), \
                    patch("aitestlib.cli._execute_case", execute_case), redirect_stdout(StringIO()):
                self.assertEqual(await _cmd_planned_suite(args, files, []), 0)
            self.assertEqual(events, [("parallel", "10"), ("serial", "20"), ("parallel", "30")])
            self.assertTrue(serial.closed)

    async def test_generated_parallel_suite_writes_reports_and_catches_wrong_acceptance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = sorted(str(path) for path in rules.generate(PLAN, root / "generated")
                           if "amount-ui" not in path.name)
            args = build_parser().parse_args(["run", "--suite", str(root / "generated"), "--workers", str(WORKERS),
                                              "--shots", str(root / "shots"), "--report", str(root / "reports")])
            with patch.object(suite, "_worker_target", self.target), patch.object(suite, "Engine", FakeEngine), \
                    redirect_stdout(StringIO()):
                self.assertEqual(await _cmd_planned_suite(args, paths, []), 0)
                with patch.object(FakeEngine, "reject_invalid", False):
                    self.assertEqual(await _cmd_planned_suite(args, paths, []), 1)
            for engine in FakeEngine.instances:
                worker = next(w for w in self.workers if w.endpoint == engine.endpoint)
                self.assertEqual(set(engine.paths), {worker.variables["draft_path"]})
                self.assertEqual(engine.amount, "1.00")
                self.assertTrue(engine.closed)
            self.assertEqual(len(list((root / "reports").glob("*.md"))), 3)
            self.assertEqual(len(list((root / "shots").glob("*/purchase-draft-amount.*/01-FAIL.png"))), 2)


if __name__ == "__main__":
    unittest.main()
