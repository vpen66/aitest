import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock

from aitestlib.cdp import CDPError, Conn
from aitestlib.mcpsrv import Server, ToolFailure
from aitestlib.mcp_policy import Policy


class BrowserStub:
    def __init__(self):
        self.conn = type("Connection", (), {"closed": False})()
        self.eval_calls = []

    def mark(self):
        return 0

    def writes_since(self, mark):
        return []

    def since(self, mark):
        return []

    def network(self, **args):
        if self.eval_calls:
            return [{"path": "/started"}]
        return []

    async def dump(self):
        return {"route": "/ready"}

    async def state(self, mark=None):
        return {"route": "/ready"}

    async def ev(self, expression):
        self.eval_calls.append(expression)
        return expression

    async def close(self):
        pass


class MCPTimeoutTest(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_returns_batch_progress_and_releases_page(self):
        browser = BrowserStub()
        server = Server(AsyncMock(return_value=browser), policy=Policy('debug'))
        with self.assertRaisesRegex(ToolFailure, r"(?s)started.*第 3 行 `wait`"):
            await server.call("batch", {"script": "js started\n# note\nwait 60\njs skipped", "timeout_seconds": 1})
        self.assertEqual(browser.eval_calls, ["started"])
        self.assertIn("/ready", await server.call("page_state", {}))

    async def test_wait_infinity_fails_with_line_number(self):
        server = Server(AsyncMock(return_value=BrowserStub()))
        with self.assertRaisesRegex(ToolFailure, r"第 1 行 wait: .*有限非负数"):
            await server.call("batch", {"script": "wait inf"})

    async def test_wait_over_cap_is_rejected_before_sleeping(self):
        browser = BrowserStub()
        server = Server(AsyncMock(return_value=browser))
        with self.assertRaisesRegex(ToolFailure, r"第 1 行 wait: .*上限 60s.*0\.8"):
            await server.call("batch", {"script": "wait 800"})
        self.assertEqual(browser.eval_calls, [])

    async def test_timed_out_batch_file_stops_at_step_boundary_and_runs_cleanup(self):
        browser = BrowserStub()
        browser.api = AsyncMock(return_value={"status": 200})
        server = Server(AsyncMock(return_value=browser))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "case.yml"
            path.write_text(f"shots_dir: {folder!r}\nsteps:\n  - wait: 1.2\n"
                            "  - api: {method: GET, path: /skip}\n"
                            "cleanup:\n  - api: {method: GET, path: /cleanup}\n", encoding="utf-8")
            with self.assertRaisesRegex(ToolFailure, r"第 1 行 `files`.*清理"):
                await server.call("batch", {"script": f"files {path}\ndump", "timeout_seconds": 1})
            await server.close()
        browser.api.assert_awaited_once_with("GET", "/cleanup", None, None)
        self.assertEqual(browser.eval_calls, [])

    async def test_cdp_response_timeout_names_method_and_clears_pending(self):
        async def messages():
            await asyncio.Event().wait()
            yield ""

        ws = type("Socket", (), {"__aiter__": lambda _: messages(), "send": AsyncMock()})()
        conn = Conn(ws)
        try:
            with self.assertRaisesRegex(CDPError, r"CDP Runtime.evaluate .*未响应"):
                await conn.call("Runtime.evaluate", timeout=0.01)
            self.assertEqual(conn.pending, {})
        finally:
            conn.reader.cancel()
            await asyncio.gather(conn.reader, return_exceptions=True)


class MCPStdioTest(unittest.IsolatedAsyncioTestCase):
    async def test_busy_stdio_serves_network_and_ping_then_honors_cancellation(self):
        root = Path(__file__).resolve().parents[1]
        child = ("import sys, asyncio; sys.path.insert(0, 'tests'); "
                 "from test_mcp_timeout import BrowserStub; from aitestlib.mcpsrv import serve; "
                 "from unittest.mock import AsyncMock; "
                 "from aitestlib.mcp_policy import Policy; "
                 "asyncio.run(serve(AsyncMock(return_value=BrowserStub()),policy=Policy('debug')))")
        proc = await asyncio.create_subprocess_exec(sys.executable, "-c", child, cwd=root,
                                                   stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)

        async def send(method, *, request_id=None, params=None):
            message = {"jsonrpc": "2.0", "method": method}
            if request_id is not None:
                message["id"] = request_id
            if params is not None:
                message["params"] = params
            proc.stdin.write((json.dumps(message) + "\n").encode())
            await proc.stdin.drain()

        async def call(request_id, name, **arguments):
            await send("tools/call", request_id=request_id, params={"name": name, "arguments": arguments})

        async def recv():
            return json.loads(await asyncio.wait_for(proc.stdout.readline(), 3))

        try:
            await call(1, "page_state")
            self.assertEqual((await recv())["id"], 1)
            await call(2, "batch", script="js started\nwait 60\njs skipped")
            await send("ping", request_id=3)
            self.assertEqual((await recv())["id"], 3)
            await call(4, "network")
            net = await recv()
            self.assertEqual(net["id"], 4)
            self.assertIn("/started", net["result"]["content"][0]["text"])
            await send("notifications/cancelled", params={"requestId": 2})
            await call(5, "page_state")
            state = await recv()
            self.assertEqual(state["id"], 5)
            self.assertIn("/ready", state["result"]["content"][0]["text"])
            proc.stdin.close()
            self.assertEqual(await asyncio.wait_for(proc.wait(), 3), 0)
            self.assertEqual(await proc.stdout.read(), b"")
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
