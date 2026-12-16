"""在临时 Chrome 与本地内存订单页上验证检测能力。运行 python3 tests/benchmark/run.py。"""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import urlopen

import yaml


ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / ".aitest" / "reports" / "benchmark"
CLI = ROOT / "aitest"


class Orders(BaseHTTPRequestHandler):
    amount = 10

    def log_message(self, *args):
        pass

    def reply(self, body, mime="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/orders?"):
            self.reply(json.dumps({"id": int(self.path.split("=")[-1]), "amount": 10}).encode())
        elif self.path == "/record":
            self.reply(json.dumps({"amount": Orders.amount}).encode())
        elif self.path == "/rejected":
            self.reply(b'{"code":409}')
        elif self.path.startswith("/bench"):
            self.reply(Path(__file__).with_name("orders.html").read_bytes(), "text/html")
        else:
            self.send_error(404)

    def do_PUT(self):
        if self.path == '/validate':
            return self.send_error(400)
        if self.path != "/record":
            return self.send_error(404)
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not data.get("drop"):
            Orders.amount = data["amount"]
        self.reply(b'{"code":0}')


def plan(origin, broken):
    base = origin + "/bench?" + ("defects&" if broken else "") + "case="
    cases = {}

    def case(key, button, text, value=None, **kwargs):
        steps = [{"goto": base + key + "#" + key, "wait_for": {"text": "就绪"}}]
        if value is not None:
            steps.append({"fill": {"金额": value}})
        if key == "duplicate":
            steps.append({"click": button})
        steps.append({"click": button, "expect": {"text": text}, "timeout": 0.55})
        cases[key] = {"source": "benchmark-v1", "steps": steps, "risk": "high", **kwargs}
        return steps

    case("required", "保存", "金额必填", "")
    case("limit", "保存", "超过上限", "101")
    query = case("filter", "查询", "企业1号")
    query[-1]["expect"]["response"] = {
        "method": "GET",
        "path_exact": "/orders",
        "query_equals": {"enterprise_id": "1"},
        "json": {"id": {"equals": 1}},
    }
    case("wrong", "保存", "订单1 金额50", "50")
    read = {"path": "/record", "base": origin, "expect_json": {"amount": {"equals_decimal": "10"}}}
    persist = case(
        "persist",
        "保存",
        "保存完成",
        "50",
        mutates=True,
        min_level=4,
        cleanup=[
            {
                "api": {
                    "method": "PUT",
                    "base": origin,
                    "path": "/record",
                    "body": {"amount": 10},
                    "expect_json": {"code": {"equals": 0}},
                }
            }
        ],
        verify_cleanup=read,
    )
    persist[-1]["wait_for"] = {"response": {"method": "PUT", "path_exact": "/record", "status": 200}}
    persist.append({"verify_persistence": {**read, "expect_json": {"amount": {"equals_decimal": "50"}}}})
    case("duplicate", "保存", "记录1条")
    case("cancel", "取消", "恢复金额10", "30")
    case("isolation", "切换", "企业乙金额20", "45")
    case("list", "查询", "明细10元 列表10元")
    case("business", "保存", "业务拒绝")
    case("hidden", "切换", "人员为空")
    case("race", "快速查询", "最后结果2 查询结束")
    return {
        "feature": "订单基准",
        "site": "benchmark",
        "revision": "broken" if broken else "good",
        "scenarios": cases,
    }


def run(home, origin):
    env = {
        **os.environ,
        "AITEST_HOME": str(home),
        "AITEST_CHROME_ARGS": "--headless=new --disable-background-networking",
    }

    def invoke(*args, codes=(0,)):
        result = subprocess.run([CLI, *args], cwd=ROOT, env=env, capture_output=True, text=True, timeout=55)
        if result.returncode not in codes:
            raise RuntimeError(result.stdout + result.stderr)
        return result.stdout

    invoke("chrome", "--profile", home / "profile", "--port", "0", "--url", origin + "/bench")
    endpoint = json.loads((home / "session.json").read_text())["endpoint"]
    target = ["--endpoint", endpoint, "--match", origin + "/bench", "--site", "benchmark"]
    try:
        from mcp_probe import probe

        invoke("attach", *target)
        asyncio.run(probe(CLI, target, env, origin, home / "mcp"))
        for broken in (False, True):
            path = home / "plan.yaml"
            path.write_text(yaml.safe_dump(plan(origin, broken), allow_unicode=True, sort_keys=False))
            summary = json.loads(invoke("execute", path, "--out", REPORTS, *target, codes=(0, 1)))
            details = json.loads((Path(summary["directory"]) / "quality.json").read_text())
            print(summary["version"], summary["total"], summary["elapsed_ms"], summary["directory"], flush=True)
            for row in details["cases"]:
                if row["status"] != ("failed" if broken else "passed"):
                    raise AssertionError(row)
                if broken:
                    failed = [
                        (st["action"], st["diagnosis"]["category"]) for st in row["steps"] if not st["ok"]
                    ]
                    expected = {
                        "persist": ("verify_persistence", "CONTRACT"),
                        "filter": ("click", "REQUEST_MISMATCH"),
                    }
                    if failed != [expected.get(row["id"], ("click", "ASSERTION_MISMATCH"))]:
                        raise AssertionError(row)
                    if row["id"] != "persist" and "页面文本不含" not in Path(row["report"]).read_text():
                        raise AssertionError("未命中预设断言")
                if row["id"] == "persist" and row["restore"] != "verified":
                    raise AssertionError(row)
            assert len(details["cases"]) == 12 and Orders.amount == 10
    finally:
        close_browser(endpoint)
    from roles import verify_workers

    verify_workers(CLI, home, origin, env, close_browser)


def close_browser(endpoint):
    from websockets.asyncio.client import connect

    async def close():
        with urlopen(endpoint + "/json/version", timeout=3) as response:
            ws = json.load(response)["webSocketDebuggerUrl"]
        async with connect(ws) as socket:
            await socket.send('{"id":1,"method":"Browser.close"}')
            await socket.recv()

    asyncio.run(close())
    time.sleep(0.5)


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 0), Orders) as server, tempfile.TemporaryDirectory() as tmp:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            run(Path(tmp), f"http://127.0.0.1:{server.server_port}")
        finally:
            server.shutdown()
