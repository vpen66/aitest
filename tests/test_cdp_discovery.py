import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from urllib.error import URLError

from aitestlib import discovery
from aitestlib.cdp import CDPError, CDPPermissionError, list_targets
from aitestlib.mcpsrv import Server


FIRST = "http://127.0.0.1:9311"
SECOND = "http://127.0.0.1:9312"
LEGACY = "http://127.0.0.1:9222"


def page(endpoint, name="orders"):
    return {"type": "page", "url": f"https://example.test/{name}", "title": name,
            "webSocketDebuggerUrl": f"{endpoint.replace('http:', 'ws:')}/devtools/page/{name}"}


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        profile = tempfile.TemporaryDirectory(prefix="aitest profile ")
        self.addCleanup(profile.cleanup)
        self.profile = profile.name

    def test_explicit_endpoint_does_not_check_metadata_or_other_endpoints(self):
        with patch.object(discovery, "chromium_ports") as processes, \
             patch.object(discovery, "list_targets", return_value=[page(FIRST)]) as connect:
            self.assertEqual(discovery.resolve_browser(FIRST + "/", {"endpoint": SECOND}, self.profile),
                             (FIRST, page(FIRST)))
        processes.assert_not_called()
        connect.assert_called_once_with(FIRST)

    def test_profile_port_before_9222_and_cached_tab_is_reused(self):
        (Path(self.profile) / "DevToolsActivePort").write_text("9311\n/devtools/browser/one\n", encoding="utf-8")
        cached = page(FIRST, "orders/open")
        session = {"endpoint": FIRST, "match": "orders", "ws": cached["webSocketDebuggerUrl"]}
        with patch.object(discovery, "chromium_ports", return_value=[]), \
             patch.object(discovery, "list_targets", return_value=[page(FIRST), cached]) as connect:
            self.assertEqual(discovery.endpoint_candidates(None, {}, self.profile)[0][0], FIRST)
            self.assertEqual(discovery.resolve_browser(None, session, self.profile, "orders"), (FIRST, cached))
        connect.assert_called_once_with(FIRST, timeout=1)

    def test_process_candidates_select_only_target_matching_browser(self):
        data = {FIRST: [page(FIRST, "home")], SECOND: [page(SECOND)]}
        with patch.object(discovery, "chromium_ports", return_value=[9311, 9312]), \
             patch.object(discovery, "list_targets", side_effect=lambda url, **_: data[url]) as connect:
            self.assertEqual(discovery.resolve_browser(None, {}, self.profile, "orders"),
                             (SECOND, data[SECOND][0]))
        self.assertEqual([call.args[0] for call in connect.call_args_list], [FIRST, SECOND])

    def test_stale_cache_falls_back_and_multiple_matches_need_explicit_selection(self):
        with patch.object(discovery, "chromium_ports", return_value=[9311, 9312]), \
             patch.object(discovery, "list_targets", side_effect=lambda url, **_: [page(url)]):
            with self.assertRaisesRegex(CDPError, "多个.*--endpoint"):
                discovery.resolve_browser(None, {}, self.profile, "orders")
        with patch.object(discovery, "chromium_ports", return_value=[]), \
             patch.object(discovery, "list_targets", side_effect=[CDPError("closed"), [page(LEGACY)]]) as connect:
            self.assertEqual(discovery.resolve_browser(None, {"endpoint": FIRST}, self.profile, "orders"),
                             (LEGACY, page(LEGACY)))
        self.assertEqual([call.args[0] for call in connect.call_args_list], [FIRST, LEGACY])

    def test_permission_denied_gives_actionable_message_and_stops(self):
        with patch("aitestlib.cdp.urllib.request.urlopen", side_effect=URLError(PermissionError(errno.EPERM, "denied"))) as request, \
             patch.object(discovery, "chromium_ports", return_value=[9311, 9312]):
            with self.assertRaisesRegex(CDPPermissionError, "9311.*batch 或 run"):
                discovery.resolve_browser(None, {}, self.profile)
        request.assert_called_once()

    @unittest.skipUnless(os.name == "posix", "本机进程端口发现支持 macOS/Linux")
    def test_process_discovery_reads_chromium_flags_and_dynamic_profile(self):
        (Path(self.profile) / "DevToolsActivePort").write_text("9312\n/devtools/browser/two\n", encoding="utf-8")
        processes = subprocess.CompletedProcess([], 0, stdout="\n".join([
            "/usr/bin/python3 server.py --remote-debugging-port=9999",
            "/usr/bin/chromium --type=renderer --remote-debugging-port=9555",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome --remote-debugging-port=9311",
            f"/usr/bin/chromium --user-data-dir={self.profile} --remote-debugging-port=0 https://example.test",
            "/usr/bin/chromium --remote-debugging-port=99999",
        ]))
        with patch.object(discovery.subprocess, "run", return_value=processes):
            self.assertEqual(discovery.chromium_ports(), [9311, 9312])

    def test_offline_cli_and_empty_batch_do_not_connect(self):
        cli = Path(__file__).resolve().parents[1] / "aitest"
        env = {**os.environ, "AITEST_HOME": self.profile, "AITEST_ENDPOINT": FIRST}
        result = subprocess.run([sys.executable, str(cli), "env", "--offline"], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"{FIRST}  (--endpoint / AITEST_ENDPOINT，未联网验证)", result.stdout)
        empty = Path(self.profile) / "empty.batch"
        empty.write_text("# 预检\n", encoding="utf-8")
        result = subprocess.run([sys.executable, str(cli), "batch", "--file", str(empty)], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("batch 没有命令", result.stderr)
        self.assertNotIn("CDP", result.stderr)

    def test_invalid_json_list_has_specific_error(self):
        with patch("aitestlib.cdp.urllib.request.urlopen") as request:
            request.return_value.__enter__.return_value.read.return_value = b'{"unexpected":true}'
            with self.assertRaisesRegex(CDPError, "未返回有效的 CDP 标签页列表"):
                list_targets(FIRST)


class MCPConnectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_reuses_the_connection(self):
        opener = AsyncMock()
        opener.return_value.conn.closed = False
        server = Server(opener)
        self.assertIs(await server.eng(), await server.eng())
        opener.assert_awaited_once()
