import asyncio
import unittest
from unittest.mock import AsyncMock

from aitestlib import rules, scenario as sc
from aitestlib.engine import Engine


class QualityGuards(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = Engine("", {})
        self.engine.state = AsyncMock(return_value={"route": "#/orders"})
        self.request = dict(
            method="GET",
            url="https://example.test/orders?id=10&tag=a&tag=b",
            status=200,
            finished=True,
            resource_type="Fetch",
            resp='{"id":10,"amount":"0.20"}',
        )

    async def test_exact_query_and_json(self):
        self.engine.requests.append(self.request)
        for spec in [
            {"query_equals": {"id": "1"}},
            {"json": {"id": {"equals": 1}}},
            {"json": {"amount": {"equals_decimal": "0.20000000000000001"}}},
            {"json": {"id": {"type": "string"}}},
        ]:
            _, fails = await sc.observe(self.engine, {"response": {"path_exact": "/orders", **spec}}, 0)
            self.assertTrue(fails)
        spec = {
            "method": "GET",
            "query_equals": {"tag": ["a", "b"]},
            "json": {"amount": {"equals_decimal": "0.2"}, "id": {"type": "integer", "gt": 0}},
        }
        self.assertFalse((await sc.observe(self.engine, {"response": spec}, 0))[1])

    async def test_identity_before_result(self):
        self.engine.requests.extend(
            [self.request, dict(self.request, url="https://example.test/orders?id=2", status=500)]
        )
        self.assertFalse(
            sc.check(self.engine, {"response": {"method": "GET", "query": "id=10", "status": 200}}, {}, 0)
        )
        for extra in ({"match": "unique"}, {"count": 1}, {"status": 200}):
            self.assertTrue(sc.check(self.engine, {"response": {"method": "GET", **extra}}, {}, 0))

    async def test_absence_and_route(self):
        spec = {"route": "#/orders", "no_write": True}
        self.assertFalse((await sc.observe(self.engine, spec, 0, 0.03))[1])
        asyncio.get_running_loop().call_later(
            0.015, self.engine.requests.append, dict(self.request, method="POST")
        )
        self.assertIn("写请求", str((await sc.observe(self.engine, spec, 0, 0.03))[1]))

    async def test_pending_request(self):
        self.engine.requests.append(dict(self.request, finished=False))
        self.assertFalse(await self.engine.wait_idle(0.12, 0.02))
        self.engine.requests[0]["finished"] = True
        self.assertTrue(await self.engine.wait_idle(0.12, 0.02))

    async def test_cleanup_fails_closed(self):
        self.engine.api = AsyncMock(return_value={"status": 500, "body": "{}"})
        delete = {"api": {"method": "DELETE", "path": "/a"}}
        self.assertTrue(await sc._run_sub(self.engine, [delete], "cleanup"))
        self.assertTrue(sc.validate({"mutates": True, "steps": [dict(delete, rollback=[]), delete]}))
        self.assertTrue(sc.validate({"mutates": True, "steps": [dict(delete, rollback=[delete]), delete]}))
        self.assertTrue(sc.validate({"steps": []}))

    def test_readiness_is_not_an_oracle(self):
        with self.assertRaises(ValueError):
            rules.compile_plan(
                {
                    "version": 1,
                    "actions": {"a": {"steps": [{"goto": "#/orders", "wait_for": {"route": "#/orders"}}]}},
                    "rules": [{"id": "amount", "source": "PRD", "use": "a"}],
                }
            )

    async def test_delayed_duplicate_does_not_pass_first_hit(self):
        self.engine.requests.append(self.request)
        spec = {"response": {"method": "GET", "path_exact": "/orders", "match": "unique"}}
        asyncio.get_running_loop().call_later(0.01, self.engine.requests.append, self.request.copy())
        self.assertIn("请求数", str((await sc.observe(self.engine, spec, 0, 0.04))[1]))

    async def test_old_large_json_is_evicted_not_silently_trusted(self):
        body = '{"x":"' + ("x" * 4500) + '","id":10}'
        self.engine.conn = AsyncMock()
        self.engine.conn.call.return_value = {"body": body}
        requests = [dict(self.request) for _ in range(17)]
        for i, rec in enumerate(requests):
            await self.engine._fetch_body(str(i), rec)
        self.assertTrue(requests[0]["resp_truncated"])
        self.assertEqual(requests[-1]["resp"], body)
        self.engine.requests = requests
        spec = {"method": "GET", "json": {"id": {"equals": 10}}}
        self.assertFalse(sc.check(self.engine, {"response": spec}, {}, 0))
        self.assertTrue(sc.check(self.engine, {"response": dict(spec, match="first")}, {}, 0))

    def test_write_preflight(self):
        step = {"api": {"path": "/api/1", "method": "PUT"}}
        self.assertTrue(sc.validate({"steps": [step]}))
        self.assertTrue(
            sc.validate({"steps": [step], "mutates": True, "cleanup": [{"api": {"path": "/api/1"}}]})
        )
        self.assertTrue(
            sc.validate({"steps": [step], "mutates": True, "cleanup": [step], "ignore_writes": [{}]})
        )

    async def test_failed_setup_does_not_modify_data(self):
        import tempfile

        self.engine.api = AsyncMock()
        self.engine.shot = AsyncMock()
        step = {"api": {"path": "/api/1", "method": "PUT"}}
        with tempfile.TemporaryDirectory() as folder:
            results = await sc.run(
                self.engine,
                {
                    "steps": [{"expect": {"route": "other"}, "timeout": 0.01}, step],
                    "mutates": True,
                    "cleanup": [step],
                },
                folder,
                stop_on_fail=True,
                verbose=False,
            )
        self.assertFalse(results[0]["ok"])
        self.engine.api.assert_not_awaited()

    def test_optional_schema(self):
        from aitestlib.contracts import check_schema

        try:
            import jsonschema
        except ImportError:
            with self.assertRaisesRegex(ValueError, "aitest"):
                check_schema("{}", {"type": "object"})
            return
        self.assertTrue(jsonschema.Draft202012Validator)
        self.assertFalse(check_schema('{"id":1}', {"type": "object", "required": ["id"]}))
        self.assertTrue(check_schema("{}", {"required": ["id"]}))
        with self.assertRaises(ValueError):
            check_schema("{}", {"$ref": "https://example.test/unknown"})

    async def test_failed_write_is_read_once_before_recovery(self):
        import tempfile

        self.engine.shot = AsyncMock()
        self.engine.api = AsyncMock(
            side_effect=[
                {"status": 200, "body": '{"code":1}'},
                {"status": 200, "body": '{"amount":50}'},
                {"status": 204},
            ]
        )
        data = {
            "mutates": True,
            "steps": [
                {
                    "api": {"method": "PUT", "path": "/order", "expect_json": {"code": {"equals": 0}}},
                    "on_failure_verify": {"path": "/order", "expect_json": {"amount": {"equals": 50}}},
                }
            ],
            "cleanup": [{"api": {"method": "DELETE", "path": "/order"}}],
        }
        with tempfile.TemporaryDirectory() as folder:
            rows = await sc.run(self.engine, data, folder, verbose=False)
        self.assertEqual([c.args[0] for c in self.engine.api.await_args_list], ["PUT", "GET", "DELETE"])
        self.assertFalse(rows[0]["ok"])
        self.assertEqual(rows[0]["diagnosis"]["readback"], "matched")
        self.assertFalse(rows[0]["diagnosis"]["safe_to_retry"])
