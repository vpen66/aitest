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
    from aitestlib.mcpsrv import Server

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

    async def connect():
        return await Engine(endpoint, pick_target(endpoint, target[3])).open()

    server = Server(connect)
    try:
        original = json.loads(await server.call('live_state', {}))
        tab = server.engine.target['id']
        await server.engine._ws.close()
        await asyncio.wait_for(server.engine.conn.reader, 2)
        recovered = json.loads(await server.call('live_state', {'delta': True}))
        assert recovered['reset'] and original['cursor'] != recovered['cursor']
        assert server.engine.target['id'] == tab and server.quality.recoveries == 1
        print('CDP reconnect: same tab, new cursor', flush=True)
    finally:
        await server.close()
    proc = await asyncio.create_subprocess_exec(
        cli, "mcp-serve", *target, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        limit=4 * 1024 * 1024,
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
        if name == 'live_frame':
            import base64
            from io import BytesIO
            from PIL import Image
            with Image.open(BytesIO(base64.b64decode(result['content'][0]['data']))) as image:
                x, y, right, bottom = json.loads(result['content'][1]['text'])['box']
                assert (right - x, bottom - y) == image.size
                return image.size
        text = result["content"][0]["text"]
        return json.loads(text) if text.startswith(("{", "[")) else text

    try:
        live = await call('live_state')
        assert not live['streaming']
        ui = await call('query_ui')
        assert all('value' not in f for f in ui['fields']) and ui['tabs'][0]['selected'], ui
        fields = (await call('query_ui', include=['values']))['fields']
        assert 'test-only-marker' not in str(fields) and any(f.get('redacted') for f in fields), fields
        run = await call('execute_until', actions=[{'fill': {'金额': '15', '备注': '测试备注'}}, {'click': '查询',
                         'wait_for': {'text': '企业1号'}}, {'click': '取消', 'expect': {'text': '恢复金额10'}}])
        assert run['completed'] == 4, run
        assert (await call('query_ui', include=['values'], query='备注'))['fields'][0]['value'] == '测试备注'
        delta = await call('live_state', wait_ms=300)
        assert any(e['kind'] == 'response' and e['path'] == '/orders' for e in delta['events']), delta
        paused = await call('execute_until', actions=[{'click': '瞬时错误'}, {'click': '保存'}])
        assert paused['reason'] == 'validation_error' and paused['completed'] == 0, paused
        expected = await call('execute_until', actions=[{'click':'瞬时错误', 'wait_for':{'error':'金额无效'}}])
        assert expected['completed'] == 1, expected
        rejected = await call('execute_until', allow_writes=True, actions=[
            {'click': {'text': '校验订单', 'role': 'button', 'context': ['#checks'], 'scope': 'page'},
             'wait_for': {'response': {'method': 'PUT', 'path_exact': '/validate', 'status': 400}, 'error': '金额无效'}},
            {'check': {'text': '恢复金额10'}}, {'query_ui': {'query': '金额', 'include': ['values']}}
        ])
        assert rejected['completed'] == 3 and rejected['writes'] == 1, rejected
        assert rejected['observations'][0]['ui']['fields'][0]['value'] == '10', rejected
        # 先滚动到按钮，让首帧和局部更新处于同一个视口。
        hovered = await call('execute_until', actions=[{'hover':'局部更新'}])
        assert hovered['completed'] == 1, hovered
        await call('live_state', vision='stream')
        full = await call('live_frame')
        baseline = await call('live_state')
        changed = await call('execute_until', actions=[{'click':'局部更新'}])
        assert changed['completed'] == 1, changed
        for _ in range(5):
            update = await call('live_state', wait_ms=100)
            assert all(e['kind'] != 'visual_change' for e in update['events'])
            if update['visual']['frame'] > baseline['visual']['frame']:
                break
        crop = await call('live_frame')
        await call('live_state', vision='off')
        print('auto crop', full, crop, flush=True)
        assert crop[0] * crop[1] < full[0] * full[1]
        await call('batch', script='expect text 恢复金额10')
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
        tracked = await call('run_scenario', test_data={'alias':'order-probe','authorized':True,'recovery':'restore'},
                             scenario={'mutates':True, 'steps':[{'api':{'method':'PUT','path':'/record','base':origin,
                                       'body':{'amount':17},'expect_status':200}},
                                       {'verify_persistence':{'path':'/record','base':origin,'expect_json':{'amount':{'equals':17}}}}],
                                       'cleanup':[{'api':{'method':'PUT','path':'/record','base':origin,'body':{'amount':10}}}],
                                       'verify_cleanup':{'path':'/record','base':origin,'expect_json':{'amount':{'equals':10}}}})
        assert 'verified' in tracked, tracked
        plan = {
            "scenarios": {"example": {"source": "MCP", "steps": [{"expect": "不存在的文案", "timeout": 0.1}]}}
        }
        await call("plan_tests", plan=plan)
        await call("execute_plan", error=True, plan=plan, out=str(folder))
        assert (await call("coverage"))["total"]["failed"] == 1
        assert (await call("diagnose_failure"))["example"][0]["diagnosis"]["category"] == "ASSERTION_MISMATCH"
        assert (await call("get_evidence"))["example"][0]["shot"]
        assert "查询" in await call("page_state")
        metrics = await call('metrics')
        assert metrics['test_data'][-1]['status']=='verified' and not metrics['test_data'][-1]['residual']
        assert metrics['plans']['pause_reasons'] == {'validation_error': 1}, metrics
        assert metrics['vision']['cropped'] == 1 and metrics['vision']['saved_base64_bytes'] > 0, metrics
        assert metrics['timing']['cdp_calls'] > 0 and metrics['cursor_resets'] == 0, metrics
        print('timing', metrics['timing'], flush=True)
        print('stdio MCP', metrics['calls'], metrics['plans'], metrics['vision'], flush=True)
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
