import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from aitestlib.engine import Engine
from aitestlib.explore import Explorer
from aitestlib.ops import run_lines
from aitestlib.probe import Probe, _matrix_values, _run_cases, matrix
from aitestlib.record import Recorder
from aitestlib.scenario import _ignored_write, check, execute_action, load


def request(url, method="GET", status=200, resource_type="Fetch"):
    return {"url": url, "method": method, "status": status, "resource_type": resource_type}


class SingleDestinationTest(unittest.IsolatedAsyncioTestCase):
    async def test_first_empty_response_is_returned_without_retry_or_auth_copy(self):
        engine = Engine("", {})
        engine.requests = [request("https://api.example.test/events"), request("https://other.test/events-history")]
        engine.auth = ("Authorization", "test-token")
        engine.ev = AsyncMock(return_value=json.dumps({"status": 204, "body": ""}))

        result = await engine.api("POST", "/events?flag=true", {"done": True})

        self.assertEqual(result, {"status": 204, "body": ""})
        engine.ev.assert_awaited_once()
        script = engine.ev.await_args.args[0]
        self.assertIn("https://api.example.test/events?flag=true", script)
        self.assertIn('"redirect": "error"', script)
        self.assertNotIn("other.test", script)
        self.assertNotIn("test-token", script)

    async def test_ambiguous_origins_require_base_before_dispatch(self):
        engine = Engine("", {})
        engine.requests = [request("https://one.test/graphql"), request("https://two.test/graphql")]
        engine.ev = AsyncMock()
        with self.assertRaisesRegex(RuntimeError, "指定 base"):
            await engine.api("POST", "/graphql", {})
        for path in ("//other.test/events", "/\\other.test/events", "/events#target"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                await engine.api("POST", path, {}, base="https://one.test")
        engine.ev.assert_not_called()


class RecordingTest(unittest.TestCase):
    def test_keeps_repeated_apply_actions_and_exact_empty_or_quoted_input(self):
        with TemporaryDirectory() as directory:
            engine = Engine("", {})
            recorder = Recorder(engine, directory, "A: B")
            click = {"t": "click", "name": 'Apply "now"', "role": "button", "scope": "page", "form": "#filter"}
            recorder._absorb(click)
            recorder._absorb(click)
            recorder._absorb({"t": "set", "field": "Reason", "value": "  "})
            recorder._absorb({"t": "set", "field": "Reason", "value": ""})
            _, path = recorder.write()
            scene = load(path)
        step = {"text": 'Apply "now"', "role": "button", "scope": "page", "context": ["#filter"], "strict": True}
        self.assertTrue(scene["mutates"])
        self.assertEqual(scene["steps"], [{"click": step}] * 2 + [{"fill": {"Reason": "  "}}, {"fill": {"Reason": ""}}])

    def test_network_profile_uses_browser_resource_type_and_origin(self):
        engine = Engine("", {})
        recorder = Recorder(engine, "", "test")
        explorer = Explorer(engine, "", "test")
        engine.requests = [request("https://one.test/graphql"), request("https://two.test/graphql"),
                           request("https://one.test/graphql?x=1"), request("https://one.test/api/bitmap", resource_type="Image")]
        explorer._snapshot_api(0)
        expected = [("https://one.test", "/graphql"), ("https://two.test", "/graphql")]
        for api in (recorder.build()["api"], explorer.build()["api"]):
            self.assertEqual([(r["origin"], r["path"]) for r in api], expected)


class ExplicitFilterTest(unittest.IsolatedAsyncioTestCase):
    async def test_filter_uses_field_type_and_explicit_action(self):
        engine = Engine("", {})
        engine.ensure = AsyncMock()
        engine.ev = AsyncMock(return_value="select")
        engine.select = AsyncMock()
        engine.click = AsyncMock()
        engine.wait_idle = AsyncMock()
        engine._click_any = AsyncMock()

        await execute_action(engine, "filter", {"fields": {"Region": "South"}, "apply": "Appliquer"})

        engine.select.assert_awaited_once_with("Region", "South", row=None)
        self.assertEqual(engine.click.await_args.args, ("Appliquer",))
        self.assertTrue(engine.click.await_args.kwargs["strict"])
        engine._click_any.assert_not_called()


class ProbeEvidenceTest(unittest.IsolatedAsyncioTestCase):
    async def test_http_rejection_stops_the_entire_matrix(self):
        engine = Engine("", {})
        engine.dump = AsyncMock(return_value={"url": "https://test.invalid/form", "form": {"fields": [
            {"label": "Discount reason", "value": "value", "inputType": "text", "error": "Invalid"},
            {"label": "Count", "value": "5", "inputType": "number"},
        ]}})
        engine.type_into = AsyncMock(return_value={"took": True, "actual": ""})
        engine.arm_validation = AsyncMock()
        engine.take_validation = AsyncMock(return_value=False)
        engine.wait_idle = AsyncMock()

        async def submit(*_, **__):
            engine.requests.append(request("https://test.invalid/graphql", "POST", 422))

        engine.click = AsyncMock(side_effect=submit)
        with TemporaryDirectory() as directory:
            path, cases = await matrix(engine, None, "test", directory, submit="Appliquer", emit=lambda _: None)
            self.assertEqual(load(path)["steps"], ["dump"])
            self.assertTrue(Path(path).with_suffix(".json").exists())
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0]["verdict"], "HTTP 422 拒绝")
        self.assertEqual(cases[0]["field_error"], "Invalid")
        self.assertEqual(engine.click.await_args.kwargs["scope"], "page")
        engine.click.assert_awaited_once()
        engine.type_into.assert_awaited_once_with("Discount reason", "")

    def test_layer_disappearance_and_field_error_are_unclassified_without_evidence(self):
        case = {"layer_closed": True, "field_error": "Invalid", "requests": []}
        self.assertEqual(Probe.verdict(case), "结果未知")
        self.assertEqual(_matrix_values({"label": "Discount reason", "inputType": "text"})[:2], ["", " "])


class ActionTargetTest(unittest.IsolatedAsyncioTestCase):
    async def test_selector_only_click_needs_no_text(self):
        engine = Engine("", {})
        engine.click = AsyncMock(return_value={})

        await execute_action(engine, "click", {"selector": ".shopping_cart_link"})

        self.assertEqual(engine.click.await_args.args, ("",))
        self.assertFalse(engine.click.await_args.kwargs["exact"])
        self.assertTrue(engine.click.await_args.kwargs["strict"])

    async def test_click_without_any_target_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "selector"):
            await execute_action(Engine("", {}), "click", {})

    async def test_optional_click_is_forwarded(self):
        engine = Engine("", {})
        engine.click = AsyncMock(return_value={})

        await execute_action(engine, "click", {"text": "Search", "role": "link", "required": False})

        self.assertFalse(engine.click.await_args.kwargs["required"])

    async def test_first_match_is_forwarded_to_click(self):
        engine = Engine("", {})
        engine.click = AsyncMock(return_value={})

        await execute_action(engine, "click", {"text": "Close", "role": "button", "first": True})

        self.assertTrue(engine.click.await_args.kwargs["first"])

    async def test_batch_click_reads_json_spec(self):
        engine = Engine("", {})
        engine.click = AsyncMock(return_value={})

        errors = (await run_lines(engine, ['click {"text":"Add","selector":".x"}'], emit=lambda _: None))["errors"]

        self.assertEqual(errors, [])
        self.assertEqual(engine.click.await_args.args, ("Add",))
        self.assertEqual(engine.click.await_args.kwargs["selector"], ".x")


class ProbeFeedbackTest(unittest.IsolatedAsyncioTestCase):
    async def test_feedback_is_printed_when_message_is_empty(self):
        class Stub:
            async def run_one_for(self, field, value):
                return {"stop": True, "message": "", "feedback": {
                    "notifications": ["Epic sadface: Username is required"]}}

            @staticmethod
            def verdict(rec):
                return "结果未知"

        lines = []
        await _run_cases(Stub(), [("Username", "")], lines.append)
        self.assertIn("Epic sadface: Username is required", lines[0])


class PressTest(unittest.IsolatedAsyncioTestCase):
    async def test_enter_carries_carriage_return_text(self):
        engine = Engine("", {})
        calls = []

        async def call(method, params, timeout=None):
            calls.append(params)

        engine.conn = type("Conn", (), {"call": staticmethod(call)})()
        await engine.press("Enter")

        self.assertEqual(calls[0]["text"], "\r")
        self.assertNotIn("text", calls[1])


class MouseDispatchTest(unittest.IsolatedAsyncioTestCase):
    async def test_press_carries_left_button_state(self):
        engine = Engine("", {})
        calls = []

        async def call(method, params, timeout=None):
            calls.append((method, params))

        engine.conn = type("Conn", (), {"call": staticmethod(call)})()
        await engine._mouse(10, 20)

        events = [params for method, params in calls if method == "Input.dispatchMouseEvent"]
        self.assertEqual([params["type"] for params in events],
                         ["mouseMoved", "mousePressed", "mouseReleased"])
        self.assertEqual(events[1]["buttons"], 1)
        self.assertEqual(events[2]["buttons"], 0)


class TextAbsenceTest(unittest.TestCase):
    def test_no_text_reports_copy_that_should_be_gone(self):
        self.assertEqual(check(None, {"no_text": "Backpack"}, {"text": "Cart: Backpack"}, 0),
                         ["页面文本仍含「Backpack」"])
        self.assertEqual(check(None, {"no_text": "Backpack"}, {"text": "Cart"}, 0), [])


class IgnoreWriteTest(unittest.TestCase):
    def test_telemetry_pattern_needs_method_and_path(self):
        write = {"method": "POST", "url": "https://x.test/ins-502b/v2/events"}
        self.assertTrue(_ignored_write(write, [{"method": "POST", "path_contains": "ins-502b"}]))
        self.assertFalse(_ignored_write(write, [{"method": "GET", "path_contains": "ins-502b"}]))
        self.assertFalse(_ignored_write(write, [{"path_contains": "/orders"}]))
        self.assertFalse(_ignored_write(write, None))
