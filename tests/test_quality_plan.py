import json
from itertools import combinations, product
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock

import yaml

from aitestlib import planning, quality, rules
from aitestlib.contracts import check_json
from aitestlib.engine import Engine
from aitestlib.history import history, learn, load_plan
from aitestlib.mcpsrv import Server, ToolFailure
from aitestlib.strategies import pairwise


def view(**kwargs):
    return {"source": "QA-1", "steps": [{"expect": {"route": "home"}, "timeout": 0.02}], **kwargs}


class PlanningTest(unittest.TestCase):
    def test_pair_coverage(self):
        fields = {"a": [1, 2], "b": [3, 4], "c": [False, True], "d": ["X", "Y", "Z"]}
        rows = list(pairwise(fields))
        self.assertLess(len(rows), 24)
        for a, b in combinations(fields, 2):
            self.assertEqual({(r[a], r[b]) for r in rows}, set(product(fields[a], fields[b])))
        with self.assertRaises(ValueError):
            list(pairwise({"a": [1] * 100, "b": [0] * 100}))

    def test_decision_table(self):
        spec = {
            "version": 1,
            "actions": {"a": {"steps": [{"fill": {"金额": "{{value}}"}}, {"expect": {"text": "{{message}}"}}]}},
            "rules": [
                {
                    "id": "r",
                    "source": "QA",
                    "use": "a",
                    "decision": [{"input": {"value": "0"}, "expected": {"message": "不允许"}}],
                }
            ],
        }
        self.assertEqual(rules.compile_plan(spec)["r.decision-1.yaml"]["steps"][1]["expect"]["text"], "不允许")

    def test_coverage_includes_candidates(self):
        data = planning.preview(
            {
                "feature": "X",
                "operations": ["新增"],
                "strategies": ["normal", "required"],
                "fields": [{"label": "金额", "required": True}],
            }
        )
        self.assertEqual(len(data["pending"]), 2)
        self.assertIn("金额", data["pending"][1]["name"])

    def test_graph_bounded(self):
        edges = [
            {"id": name, "from": a, "to": b, "steps": [{"click": name}], "expect": {"route": b}}
            for name, a, b in [("open", "a", "b"), ("cancel", "b", "a"), ("unreachable", "c", "b")]
        ]
        plan = {"graph": {"start": "a", "source": "PRD", "transitions": edges}}
        info = planning.preview(plan)
        self.assertEqual(info["cases"]["edge-cancel"]["transitions"], ["open", "cancel"])
        self.assertEqual(len(info["pending"]), 1)
        plan["graph"]["max_depth"] = 1
        self.assertEqual(len(planning.preview(plan)["pending"]), 2)

    def test_dag(self):
        cases = {
            "a": view(parallel=True, resources=["x"]),
            "b": view(parallel=True, resources=["x"]),
            "c": view(parallel=True),
            "d": view(depends_on=["b"]),
        }
        self.assertEqual(planning.schedule(cases), [["a", "c"], ["b"], ["d"]])
        cases["a"]["depends_on"] = ["a"]
        self.assertRaises(ValueError, planning.schedule, cases)

    def test_structured_contract(self):
        text = '{"a":[{"id":1}],"amount":0.010000000000000001,"max":"0.02","none":null}'
        self.assertFalse(
            check_json(
                text,
                {
                    "a": {"length": 1, "any": {"id": {"equals": 1}}},
                    "amount": {"lt_field": "max", "equals_decimal": "0.010000000000000001"},
                    "none": {"exists": True, "type": "null"},
                    "absent": {"exists": False},
                },
            )
        )
        self.assertTrue(check_json(text, {"a.0.id": {"equals": True}}))
        self.assertTrue(check_json(text, {"amount": {"equals_decimal": ".01"}}))
        self.assertTrue(check_json("null", {"x": {"not_equals": 0}}))
        self.assertRaises(ValueError, check_json, text, {"x": {"invalid": 1}})


class ExecutionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.eng = Engine("", {"url": "https://example.test"})
        self.eng.conn = type("Connection", (), {"closed": False})()
        self.eng.ev = AsyncMock(return_value=["url", 123])
        self.eng.state = AsyncMock(return_value={"route": "home"})
        self.eng.dump = AsyncMock(return_value={"buttons": ["保存"]})
        self.eng.shot = AsyncMock()
        self.server = Server(AsyncMock(return_value=self.eng))

    async def test_coverage_and_evidence(self):
        plan = {
            "pending": [{"name": "没有账号"}],
            "scenarios": {
                "first": view(min_level=3),
                "second": view(depends_on=["first"]),
                "third": view(risk="high"),
            },
        }
        report = await quality.execute(plan, self.eng, self.folder)
        counts = report["total"]
        self.assertEqual(
            (counts["passed"], counts["blocked"], counts["insufficient"], counts["pending"]), (1, 1, 1, 1)
        )
        self.assertEqual(counts["coverage_pct"], 50)
        self.assertEqual(report["high_risk"]["passed"], 1)
        self.assertTrue((Path(report["directory"]) / "defects.md").exists())

    async def test_plan_mcp_and_diagnostics(self):
        plan = {"feature": "Orders", "revision": "v1", "site": "qa", "scenarios": {"one": view()}}
        args = {"plan": plan, "out": str(self.folder)}
        await self.server.call("plan_tests", {"plan": plan})
        self.server.open_browser.assert_not_awaited()
        await self.server.call("execute_plan", args)
        self.eng.state.return_value = {"route": "login"}
        with self.assertRaises(ToolFailure):
            await self.server.call("execute_plan", args)
        reply = json.loads(await self.server.call("coverage", {}))
        self.assertEqual(reply["total"]["failed"], 1)
        item = json.loads(await self.server.call("diagnose_failure", {}))["one"][0]
        self.assertFalse(item["diagnosis"]["safe_to_retry"])
        self.assertEqual(json.loads(await self.server.call("metrics", {}))["calls"]["execute_plan"], 2)
        self.assertEqual(history(self.folder)["regressions"][0]["id"], "one")
        memory = self.folder / "memory.yaml"
        memory.write_text(yaml.safe_dump(learn(self.server.quality.last)))
        self.assertTrue(load_plan(plan=plan, knowledge=memory)["pending"])
        self.assertRaises(ValueError, load_plan, plan={**plan, "revision": "other"}, knowledge=memory)

    async def test_snapshot_identity(self):
        first = json.loads(await self.server.call("inspect_feature", {}))
        self.eng.dump.return_value = {"buttons": ["取消"]}
        with self.assertRaisesRegex(ValueError, "页面已变化"):
            await self.server.call("act", {"ref": "b1", "snapshot_id": first["snapshot_id"], "action": "click"})
        snap = json.loads(await self.server.call("inspect_feature", {}))
        self.eng.dump.return_value = {"buttons": ["取消"], "messages": ["OK"]}
        diff = json.loads(await self.server.call("inspect_feature", {"since": snap["snapshot_id"]}))
        self.assertEqual(diff["changes"], {"controls": {}, "messages": ["OK"]})

    async def test_cleanup_does_not_go_green_on_bad_readback(self):
        self.eng.api = AsyncMock(
            side_effect=[
                {"status": 200, "body": '{"ok":true}'},
                {"status": 200},
                {"status": 200, "body": '{"amount":3}'},
            ]
        )
        plan = {
            "scenarios": {
                "write": view(
                    mutates=True,
                    steps=[
                        {"api": {"method": "PUT", "path": "/record", "expect_json": {"ok": {"equals": True}}}}
                    ],
                    cleanup=[{"api": {"method": "PUT", "path": "/record"}}],
                    verify_cleanup={"path": "/record", "expect_json": {"amount": {"equals": 1}}},
                ),
                "after": view(),
            }
        }
        result = await quality.execute(plan, self.eng, self.folder)
        self.assertEqual([r["status"] for r in result["cases"]], ["failed", "blocked"])
        self.assertEqual(result["cases"][0]["restore"], "failed")
