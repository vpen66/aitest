import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from aitestlib import explore as discovery
from aitestlib.scenario import load


def entry(name, *, scope="row", tag="button"):
    return {"name": name, "scope": scope, "tag": tag, "role": "button", "table": ""}


class FakePage:
    url = "https://example.test/orders"
    auth = None

    def __init__(self, controls, close_controls=()):
        self.controls = controls
        self.close_controls = list(close_controls)
        self.layer = False
        self.clicks = []
        self.write_on_open = False

    async def ev(self, expr):
        if expr == "location.href":
            return self.url
        if expr == "location.origin":
            return self.url.rsplit("/", 1)[0]
        if expr == "window.__ait.route()":
            return "/orders"
        if expr == "!!window.__ait.layer()":
            return self.layer
        prefix = f"({discovery.ENTRY_JS})("
        if not expr.startswith(prefix):
            raise AssertionError(expr)
        args = json.loads(expr[len(prefix):-1])
        if self.url != args["expectedUrl"] or self.layer != args["inLayer"]:
            return None
        controls = self.close_controls if self.layer else self.controls
        target = args["entry"]
        if target is None:
            return controls
        matches = [item for item in controls if item["name"] == target["name"]]
        if matches != [target]:
            return False
        self.clicks.append(target["name"])
        self.layer = not self.layer
        return True

    async def ensure(self):
        pass

    async def dump(self):
        return {"table": {"columns": ["Order", "Actions"], "rowCount": 1},
                "layer": {"title": "Order record", "fields": [{"label": "Reference", "required": True}]}
                if self.layer else None}

    async def wait_idle(self, *_):
        pass

    async def wait_layer(self, *_):
        return self.layer

    async def press(self, key):
        if key != "Escape":
            raise AssertionError(key)
        self.layer = False

    def mark(self):
        return 0

    def since(self, _):
        return []

    def writes_since(self, _):
        return [{"method": "POST"}] if self.write_on_open and self.layer else []


class LearnEntryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        sleep = patch.object(discovery, "asyncio_sleep", new_callable=AsyncMock)
        sleep.start()
        self.addCleanup(sleep.stop)
        self.log = []

    async def explore(self, page, **kwargs):
        pages, scenario = await discovery.explore(
            page, self.directory.name, "orders", True, 1,
            reuse=True, current=True, emit=self.log.append, **kwargs,
        )
        return json.loads(Path(pages).read_text())["routes"]["/orders"], load(scenario)

    async def test_unknown_controls_are_observed_without_clicks(self):
        page = FakePage([entry("Inspect record"), entry("Archive now")])
        record, _ = await self.explore(page)
        self.assertEqual(record["entry_candidates"], page.controls)
        self.assertNotIn("confirmed_entry", record)
        self.assertEqual(page.clicks, [])

    async def test_confirmed_english_entry_and_close_are_reused(self):
        page = FakePage([entry("Inspect record")], [entry("Back to list", scope="page")])
        record, scenario = await self.explore(page, open_action="Inspect record", close_action="Back to list")
        self.assertEqual(page.clicks, ["Inspect record", "Back to list"])
        self.assertEqual(record["confirmed_entry"], page.controls[0])
        self.assertEqual(record["fields"], [{"label": "Reference", "required": True, "via": "Inspect record"}])
        self.assertFalse(any("open" in step for step in scenario["steps"]))
        record, _ = await self.explore(page)
        self.assertTrue(record["reused"])
        self.assertEqual(len(page.clicks), 2)
        page.controls += [entry("Extra action")]
        record, _ = await self.explore(page)
        self.assertFalse(record["reused"])
        self.assertEqual(page.clicks, ["Inspect record", "Back to list"] * 2)

    async def test_renamed_ambiguous_and_other_site_entries(self):
        for changed in ([entry("Ouvrir")], [entry("Inspect record"), entry("Inspect record", scope="page")]):
            with self.subTest(changed=changed):
                page = FakePage([entry("Inspect record")])
                await self.explore(page, open_action="Inspect record")
                page.controls = changed
                record, _ = await self.explore(page)
                self.assertNotIn("confirmed_entry", record)
                self.assertEqual(page.clicks, ["Inspect record"])
        page.url = "https://foreign.test/orders"
        with self.assertRaisesRegex(ValueError, "其他站点"):
            await self.explore(page)
        self.assertEqual(page.clicks, ["Inspect record"])

    async def test_detected_write_stops_and_forgets_previous_confirmation(self):
        page = FakePage([entry("Inspect record")])
        await self.explore(page, open_action="Inspect record")
        page.controls.append(entry("Extra action"))
        page.write_on_open = True
        with self.assertRaisesRegex(ValueError, "疑似写请求"):
            await self.explore(page)
        self.assertTrue(page.layer)
        page.layer = False
        record, _ = await self.explore(page)
        self.assertNotIn("confirmed_entry", record)
        self.assertEqual(page.clicks, ["Inspect record"] * 2)
