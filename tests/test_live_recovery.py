"""实时 MCP 的事件隔离、负向测试与连接生命周期。"""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from aitestlib.cdp import CDPPermissionError, CDPUnavailable
from aitestlib.engine import Engine
from aitestlib.executor import execute_until
from aitestlib.live import Live
from aitestlib.mcpsrv import Server, ToolFailure
from aitestlib.mcp_quality import QualitySession


def engine(target='main'):
    eng = Engine('local', {'id': target})
    eng.conn = AsyncMock(closed=False)
    eng.close = AsyncMock()
    eng.live.update({'origin': 'https://example.test', 'errors': [], 'busy': False})
    eng.live_sync = AsyncMock(side_effect=lambda: eng.live.state)
    eng.wait_idle = AsyncMock(return_value=True)
    eng.click = AsyncMock()
    return eng


class StreamsTest(unittest.IsolatedAsyncioTestCase):
    async def test_visual_flood_does_not_consume_business_cursor(self):
        live = Live()
        cursor = live.cursor
        live.emit('validation_error', text='未通过')
        for i in range(5000):
            live.emit('visual_change', frame=i)
        result = await live.read(cursor)
        self.assertEqual(result['visual']['frame'], 4999)
        self.assertEqual([e['kind'] for e in result['events']], ['validation_error'])
        self.assertEqual(live.seq, 1)
        pending = asyncio.create_task(live.read(live.cursor, 1000))
        await asyncio.sleep(0)
        live.emit('visual_change', frame=5000)
        await asyncio.sleep(0)
        self.assertFalse(pending.done())
        live.emit('notice', text='结束')
        self.assertEqual((await pending)['events'][0]['text'], '结束')

    async def test_standalone_visual_subscription(self):
        live = Live()
        pending = asyncio.create_task(live.read(live.cursor, 2000, visual_since={}))
        await asyncio.sleep(0)
        live.emit('visual_change', frame=1)
        update = await asyncio.wait_for(pending, .3)
        self.assertEqual(update['events'], [])
        self.assertEqual(update['visual']['frame'], 1)


class RecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_retry_before_first_action_only(self):
        eng = engine()
        opener = AsyncMock(side_effect=[CDPUnavailable('starting'), eng])
        srv = Server(opener)
        await srv.call('execute_until', {'actions': [{'click': '确认'}]})
        eng.click.assert_awaited_once()
        self.assertEqual(opener.await_count, 2)
        stats = json.loads(await srv.call('metrics', {}))['timing']
        self.assertEqual((stats['attach_attempts'], stats['recoveries']), (2, 1))
        eng.click.side_effect = CDPUnavailable('disconnected')
        result = json.loads(await srv.call('execute_until', {'actions': [{'click': '确认'}, {'click': '继续'}]}))
        self.assertEqual(result['reason'], 'unknown_state')
        self.assertEqual(eng.click.await_count, 2)
        self.assertEqual(opener.await_count, 2)

    async def test_no_retries_on_permission_error(self):
        opener = AsyncMock(side_effect=CDPPermissionError('permission'))
        with self.assertRaises(CDPPermissionError):
            await Server(opener).call('live_state', {})
        opener.assert_awaited_once()

    async def test_reconnect_different_tab_blocks_action(self):
        old, new = engine(), engine('other')
        old.conn.closed = True
        srv = Server(AsyncMock(return_value=new))
        srv.engine = old
        with self.assertRaises(ToolFailure):
            await srv.call('execute_until', {'actions':[{'click':'删除'}]})
        new.click.assert_not_called()
        new.close.assert_awaited_once()

    async def test_timing_excludes_overlapping_tool_time_from_idle(self):
        q = QualitySession()
        with patch('aitestlib.mcp_quality.time.monotonic', return_value=13):
            q.begin(10)
            q.begin(11)
            q.record('a', 10, '', {})
            q.record('b', 11, '', {})
        with patch('aitestlib.mcp_quality.time.monotonic', return_value=16):
            q.begin(15)
            q.record('c', 15, '', {})
            t = q.metrics()['timing']
        self.assertEqual((t['busy_ms'], t['idle_gap_ms'], t['tool_sum_ms']), (4000, 2000, 6000))


class RejectionTest(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, responses, text='金额无效', allow=True):
        eng = engine()
        def submit(*args, **kwargs):
            for i, (path, status, failed) in enumerate(responses):
                rec = dict(method='PUT', url='https://example.test' + path, resource_type='Fetch',
                           id=str(i), status=None, finished=False)
                eng.requests.append(rec)
                eng.live.network(rec)
                rec.update(status=status, finished=True, network_error=failed)
                eng.live.network(rec, done=True)
            if text:
                eng.live.emit('validation_error', text=text)
        eng.click.side_effect = submit
        spec = {'method':'PUT', 'path_exact':'/validate', 'status':400}
        return await execute_until(eng, [{'click':'检查', 'expect':{'response':spec,'error':'金额无效'}}], allow)

    async def test_contract_and_message_both_required(self):
        correct = [('/validate',400,False)]
        self.assertEqual((await self.run_case(correct))['completed'], 1)
        self.assertEqual((await self.run_case(correct, allow=False))['reason'], 'unexpected_write')
        self.assertEqual((await self.run_case(correct, text=''))['reason'], 'expect')
        self.assertEqual((await self.run_case(correct, text='另一个错误'))['reason'], 'validation_error')
        for bad in [[('/other',400,False)], [('/validate',401,False)], [('/validate',400,True)],
                    correct * 2, correct + [('/other',500,False)]]:
            self.assertEqual((await self.run_case(bad))['reason'], 'network_error', bad)

    async def test_invalid_locator_or_contract_stops_before_actions(self):
        eng = engine()
        for bad in [{'click':{'role':'button'}}, {'click':{'text':'确认','row_exact':True}},
                    {'click':'检查','expect':{'response':{'method':'PUT','status':400}}}]:
            with self.assertRaises(ValueError):
                await execute_until(eng, [{'click':'预备'}, bad])
        eng.click.assert_not_called()

    async def test_locator_context_passed_to_strict_driver(self):
        eng = engine()
        target = {'text':'编辑', 'role':'button', 'scope':'layer', 'context':['#orders'],
                  'row':'甲 编辑', 'row_exact':True}
        await execute_until(eng, [{'click':target}])
        self.assertEqual(eng.click.await_args.kwargs, {**{k:v for k,v in target.items() if k!='text'},
                                                       'strict':True, 'exact':True})
