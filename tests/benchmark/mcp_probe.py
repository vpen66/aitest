"""对临时订单页走 stdio MCP，测量相同导航在两种等待方式下的耗时。"""

import asyncio
import json
from statistics import median
import sys
import time


async def probe(cli, target, env, origin, folder):
    sys.path.insert(0, str(cli.parent))
    from aitestlib.cdp import pick_target
    from aitestlib.engine import Engine

    endpoint = target[1]
    engine = await Engine(endpoint, pick_target(endpoint, target[3])).open()
    durations = {"settle_1.2": [], "adaptive": []}
    try:
        for i in range(3):
            for name, wait in [("settle_1.2", 1.2), ("adaptive", None)]:
                at = time.monotonic()
                await engine.goto(f"{origin}/bench?iteration={i}-{name}", settle=wait)
                durations[name].append(round(1000 * (time.monotonic() - at)))
                assert "就绪" in (await engine.dump())["text"]
    finally:
        await engine.close()
    print("navigation median ms", {k: median(v) for k, v in durations.items()}, flush=True)
    proc = await asyncio.create_subprocess_exec(
        cli, "mcp-serve", *target, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
    )
    seq = 0

    async def call(name, error=False, **args):
        nonlocal seq
        seq += 1
        request = {
            "jsonrpc": "2.0",
            "id": seq,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }
        proc.stdin.write((json.dumps(request) + "\n").encode())
        await proc.stdin.drain()
        result = json.loads(await asyncio.wait_for(proc.stdout.readline(), 12))["result"]
        assert bool(result.get("isError")) == error, result
        text = result["content"][0]["text"]
        return json.loads(text) if text.startswith(("{", "[")) else text

    try:
        snap = await call("inspect_feature")
        draft = await call("plan_tests", snapshot_id=snap["snapshot_id"])
        assert any(item["strategy"] == "race" for item in draft["pending"])
        ref = next(k for k, v in snap["snapshot"]["controls"].items() if v.get("text") == "查询")
        await call("act", ref=ref, snapshot_id=snap["snapshot_id"], action="click")
        await call("batch", script="expect text 企业1号")
        assert not await call("layout", selector="button")
        current = await call("inspect_feature")
        diff = await call("inspect_feature", since=current["snapshot_id"])
        assert diff["changes"]["controls"] == {}
        await call("verify_persistence", path="/record", base=origin, expect_json={"amount": {"equals": 10}})
        plan = {
            "scenarios": {"example": {"source": "MCP", "steps": [{"expect": "不存在的文案", "timeout": 0.1}]}}
        }
        await call("plan_tests", plan=plan)
        await call("execute_plan", error=True, plan=plan, out=str(folder))
        assert (await call("coverage"))["total"]["failed"] == 1
        assert (await call("diagnose_failure"))["example"][0]["diagnosis"]["category"] == "ASSERTION_MISMATCH"
        assert (await call("get_evidence"))["example"][0]["shot"]
        assert "查询" in await call("page_state")
        print("stdio MCP", (await call("metrics"))["calls"], flush=True)
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
