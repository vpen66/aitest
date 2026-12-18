import asyncio
import base64
from io import BytesIO
import json
import unittest
from unittest.mock import AsyncMock

from PIL import Image

from aitestlib.actions import _await_feedback
from aitestlib.engine import Engine
from aitestlib.executor import execute_until
from aitestlib.live import Live
from aitestlib.mcpsrv import Server, TOOLS
from aitestlib.vision import Vision


class LiveTest(unittest.IsolatedAsyncioTestCase):
    async def test_server_cursor_wait_replay_and_overflow(self):
        eng = Engine('', {})
        eng.conn = AsyncMock(closed=False)
        eng.live.update({'route': '/test'})
        server = Server(AsyncMock(return_value=eng))

        async def read(**args):
            return json.loads(await server.call('live_state', args))

        first = await read()
        pending = asyncio.create_task(read(wait_ms=800))
        await asyncio.sleep(.01)
        self.assertFalse(pending.done())
        eng.live.emit('notice', text='first')
        self.assertEqual((await pending)['events'][0]['text'], 'first')
        eng.live.emit('notice', text='second')
        self.assertEqual(len((await read(since=first['cursor']))['events']), 2)
        self.assertEqual([e['text'] for e in (await read(delta=True))['events']], ['second'])
        self.assertEqual((await read(wait_ms=1))['events'], [])
        for _ in range(257):
            eng.live.emit('notice')
        self.assertTrue((await read(delta=True))['reset'])
        self.assertNotIn('state', await read())
        self.assertFalse((await read())['changed'])
        self.assertIn('state', await read(full=True))

    async def test_query_ui_arguments_and_sections(self):
        eng = Engine('', {})
        eng.conn = AsyncMock(closed=False)
        eng.ensure = AsyncMock()
        eng.ev = AsyncMock(return_value={'fields': []})
        server = Server(AsyncMock(return_value=eng))
        for args in ({'include': []}, {'include': ['html']}, {'scope': 'invalid'}, {'limit': True}):
            with self.assertRaises(ValueError):
                await server.call('query_ui', args)
        eng.ev.assert_not_called()
        self.assertEqual(json.loads(await server.call('query_ui', {'query': '双"引号'})), {'fields': []})
        self.assertIn('query_ui', {t['name'] for t in TOOLS})

    async def test_snapshots_deltas_and_reconnect(self):
        live = Live()
        live.update({'busy': True, 'layer': '新增'})
        first = await live.read()
        live.update(dict(first['state']))
        live.update({'busy': False, 'layer': '新增'})
        changes = await live.read(first['cursor'])
        self.assertEqual([e['changes'] for e in changes['events']], [{'busy': False}])
        self.assertTrue((await Live().read(changes['cursor']))['reset'])
        for i in range(270):
            live.emit('notice', text=str(i))
        self.assertTrue((await live.read(first['cursor']))['reset'])
        self.assertEqual(len(live.history), 256)

    async def test_cursor_pagination_and_waiters(self):
        live = Live()
        cursor = live.cursor
        a, b = [asyncio.create_task(live.read(cursor, 1000)) for _ in range(2)]
        await asyncio.sleep(0)
        for i in range(42):
            live.emit('notice', text=str(i))
        first = await a
        self.assertEqual(first, await b)
        self.assertTrue(first['more'])
        second = await live.read(first['cursor'])
        self.assertEqual([e['text'] for e in second['events']], ['40', '41'])
        self.assertFalse(second['more'])
        self.assertEqual((await live.read(second['cursor'], 1))['events'], [])

    async def test_transient_and_network_data(self):
        eng = Engine('', {})
        eng._on_event({'method': 'Runtime.bindingCalled', 'params': {'name': '__aitWake', 'payload': json.dumps({
            'signals': [{'text': '编码已存在', 'error': True}], 'state': {'errors': []}})}})
        eng._on_event({'method': 'Network.requestWillBeSent', 'params': {'type': 'Fetch', 'requestId': '1',
                       'request': {'method': 'POST', 'url': 'https://example.test/api?private=1', 'postData': 'private'}}})
        eng._on_event({'method': 'Network.loadingFailed', 'params': {'requestId': '1'}})
        self.assertEqual([e['kind'] for e in eng.live.history], ['validation_error', 'state', 'request', 'network_error'])
        self.assertNotIn('private', str(eng.live.history))

    async def test_submission_full_read_only_once(self):
        eng = AsyncMock()
        eng.state.side_effect = [{}, {'messages': ['保存成功']}]
        eng.dump.return_value = {'messages': ['保存成功']}
        self.assertEqual(await _await_feedback(eng), eng.dump.return_value)
        eng.wait_change.assert_awaited_once()
        eng.dump.assert_awaited_once()

    async def test_mcp_read_during_page_lock(self):
        eng = Engine('', {})
        eng.conn = AsyncMock(closed=False)
        eng.live.update({'route': '/test'})
        server = Server(AsyncMock(return_value=eng))
        server.engine = eng
        async with server.page_lock:
            data = json.loads(await asyncio.wait_for(server.call('live_state', {}), .2))
        self.assertEqual(data['state'], eng.live.state)
        self.assertFalse(data['streaming'])
        eng.conn.call.assert_not_called()
        self.assertTrue({'live_state', 'live_frame', 'execute_until'} <= {t['name'] for t in TOOLS})


class ExecutorTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.eng = Engine('', {})
        self.eng.live.update({'layer': '', 'layer_open': False, 'errors': []})
        self.eng.live_sync = AsyncMock(side_effect=lambda: self.eng.live.state)
        self.eng.wait_idle = AsyncMock(return_value=True)
        self.eng.click = AsyncMock(return_value={})
        self.eng.fill = AsyncMock(return_value={})
        self.eng.shot = AsyncMock()

    async def test_plans_expand_and_pause_between_fields(self):
        def change(*args, **kwargs):
            self.eng.live.emit('validation_error', text='无效')
            return {}
        self.eng.fill.side_effect = change
        result = await execute_until(self.eng, [{'fill': {'名称': '示例', '年龄': 18}}, {'click': '提交'}])
        self.assertEqual((result['reason'], result['planned']), ('validation_error', 3))
        self.eng.fill.assert_awaited_once()
        self.eng.click.assert_not_called()
        with self.assertRaises(ValueError):
            await execute_until(self.eng, [{'fill': {str(n): n for n in range(51)}}])

    async def test_expected_transient_error_and_mixed_error(self):
        step = {'click': '检查', 'expect': {'error': '填写名称'}}
        self.eng.live.emit('validation_error', text='请填写名称')
        self.assertEqual((await execute_until(self.eng, [step]))['reason'], 'expect')
        def validation(*args, **kwargs):
            self.eng.live.emit('validation_error', text='请填写名称')
        self.eng.click.side_effect = validation
        self.assertEqual((await execute_until(self.eng, [step]))['completed'], 1)
        def mixed(*args, **kwargs):
            validation()
            self.eng.live.emit('validation_error', text='另一个错误')
        self.eng.click.side_effect = mixed
        self.assertEqual((await execute_until(self.eng, [step]))['reason'], 'validation_error')
        with self.assertRaises(ValueError):
            await execute_until(self.eng, [{'click': '检查', 'expect': {'error': ' '}}])

    async def test_expected_error_does_not_suppress_network_failure(self):
        def emit(*args, **kwargs):
            self.eng.live.emit('validation_error', text='错误')
            self.eng.live.emit('network_error', status=500)
        self.eng.click.side_effect = emit
        result = await execute_until(self.eng, [{'click': '检查', 'wait_for': {'error': '错误'}}])
        self.assertEqual(result['reason'], 'network_error')

    async def test_existing_validation_error_allows_safe_dismiss_actions(self):
        self.eng.live.update({'errors': ['请至少选择一项操作或功能权限']})

        def dismiss(*args, **kwargs):
            state = dict(self.eng.live.state)
            state['errors'] = []
            self.eng.live.update(state)

        self.eng.click.side_effect = dismiss
        result = await execute_until(self.eng, [{'click': '放弃修改'}])
        self.assertEqual(result['status'], 'completed')
        self.eng.click.assert_awaited_once()

    async def test_existing_validation_error_still_blocks_unrelated_click(self):
        self.eng.live.update({'errors': ['请至少选择一项操作或功能权限']})
        result = await execute_until(self.eng, [{'click': '保存'}])
        self.assertEqual(result['reason'], 'validation_error')
        self.eng.click.assert_not_awaited()

    async def test_choice_and_pagination(self):
        self.eng.choice = AsyncMock(return_value={'count': 1, 'checked': True})
        self.eng.paginate = AsyncMock()
        result = await execute_until(self.eng, [{'radio': {'option': '当天'}},
                                     {'switch': {'label': '可用', 'checked': True}}, {'paginate':'next'}])
        self.assertEqual(result['completed'], 3, result)
        self.assertEqual(self.eng.choice.await_count, 2)
        self.eng.paginate.assert_awaited_once_with(target='next')

    async def test_metrics_breakdown(self):
        self.eng.conn = AsyncMock(closed=False)
        server = Server(AsyncMock(return_value=self.eng))
        await server.call('execute_until', {'actions': [{'fill': {'甲': 1, '乙': 2}}]})
        self.eng.click.side_effect = lambda *a, **kw: self.eng.live.emit('network_error')
        await server.call('execute_until', {'actions': [{'click': '检查'}]})
        server.quality.record('batch', 0, '', {'script':'js 1\n# js skip\njs 2'})
        server.quality.record('batch', 0, '', {'script':'click js'})
        server.quality.image('abc', True, 15)
        data = json.loads(await server.call('metrics', {}))
        self.assertEqual(data['plans']['average_length'], 1.5)
        self.assertEqual(data['plans']['pause_reasons'], {'network_error': 1})
        self.assertEqual(data['js'], {'batches': 1, 'commands': 2, 'batch_pct': 50})
        self.assertEqual(data['vision']['saved_base64_bytes'], 12)

    async def test_invalid_later_action_is_rejected_before_run(self):
        for bad in ({'submit': None}, {'js': '1'}, {'press': 'bad'}, {'fill': {}},
                    {'click': 'a', 'wait_for': {'bad': 1}}, {'click': 'a', 'timeout': float('nan')}):
            with self.assertRaises(ValueError):
                await execute_until(self.eng, [{'click': '新增'}, bad])
        self.eng.click.assert_not_called()

    async def test_duplicate_button_requires_unique_row(self):
        for target in ({'text': '查看', 'row': ''}, {'text': '查看', 'row': '甲', 'first': True}):
            with self.assertRaises(ValueError):
                await execute_until(self.eng, [{'click': target}])
        outcome = await execute_until(self.eng, [{'click': {'text': '查看', 'row': '甲'}}])
        self.assertEqual(outcome['status'], 'completed')
        self.eng.click.assert_awaited_once_with('查看', row='甲', strict=True, exact=True, scope='auto', role=None)

    async def test_expected_layer_continues_no_shot(self):
        state = {'layer_open': True, 'layer': '新增商品'}
        self.eng.click.side_effect = lambda *a, **kw: self.eng.live.update(state)
        self.eng.state = AsyncMock(return_value=state)
        result = await execute_until(self.eng, [{'click': '新增', 'wait_for': {'layer': '商品'}}, {'fill': {'名称': '示例'}}])
        self.assertEqual(result['completed'], 2)
        self.eng.shot.assert_not_called()

    async def test_unexpected_dialog_prevents_next_action(self):
        self.eng.click.side_effect = lambda *a, **kw: self.eng.live.update({'layer_open': True, 'layer': '删除确认'})
        result = await execute_until(self.eng, [{'click': '新增'}, {'click': '确定'}])
        self.assertEqual(result['reason'], 'unexpected_dialog')
        self.eng.click.assert_awaited_once()

    async def test_vision_auto_only_on_unrecognized_state(self):
        self.eng.conn = AsyncMock(closed=False)
        self.eng.conn.call.return_value = {'data': 'jpeg'}
        server = Server(AsyncMock(return_value=self.eng))
        args = {'actions': [{'click': '新增'}], 'vision': 'auto'}
        await server.call('execute_until', args)
        self.eng.conn.call.assert_not_called()
        self.eng.click.side_effect = RuntimeError('missing')
        result = json.loads(await server.call('execute_until', args))
        self.assertEqual(result['image'], 'jpeg')
        self.assertEqual(self.eng.conn.call.await_args.args[0], 'Page.captureScreenshot')

    async def test_delayed_error_interrupts_wait_without_replay(self):
        async def stalled(*args, **kwargs):
            self.eng.live.emit('validation_error', text='编码已存在')
            await asyncio.sleep(10)
        self.eng.wait_idle.side_effect = stalled
        result = await asyncio.wait_for(execute_until(self.eng, [{'click': '新增'}, {'click': '继续'}]), .5)
        self.assertEqual(result['reason'], 'validation_error')
        self.eng.click.assert_awaited_once()

    async def test_write_stops_and_preserves_evidence(self):
        self.eng.click.side_effect = lambda *a, **kw: self.eng.live.emit('request', method='POST')
        result = await execute_until(self.eng, [{'click': '保存'}, {'click': '继续'}])
        self.assertEqual(result['reason'], 'unexpected_write')
        self.eng.click.assert_awaited_once()

    async def test_cancel_during_wait_releases_lock(self):
        server = Server(AsyncMock(return_value=self.eng))
        entered = asyncio.Event()
        async def idle(*args, **kwargs):
            entered.set()
            await asyncio.sleep(20)
        self.eng.wait_idle.side_effect = idle
        task = asyncio.create_task(server.call('execute_until', {'actions': [{'click': '新增'}, {'click': '另一个'}]}))
        await asyncio.wait_for(entered.wait(), .5)
        server.cancel(task)
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(server.page_lock.locked())
        self.eng.click.assert_awaited_once()


class VisionTest(unittest.IsolatedAsyncioTestCase):
    async def test_first_frame_wait_timeout_and_shutdown(self):
        conn, vision = AsyncMock(), Vision(Live())
        await vision.start(conn)
        with self.assertRaisesRegex(ValueError, '等待首帧'):
            await vision.read(wait_ms=1)
        pending = asyncio.create_task(vision.read())
        await asyncio.sleep(0)
        await vision.stop(conn)
        with self.assertRaisesRegex(ValueError, '已关闭'):
            await pending
        await vision.start(conn)
        pending = asyncio.create_task(vision.read())
        await asyncio.sleep(0)
        self.assertFalse(pending.done())
        out = BytesIO()
        Image.new('RGB', (320, 240), 'blue').save(out, 'JPEG')
        vision.push(conn, {'sessionId': 1, 'data':base64.b64encode(out.getvalue()).decode('ascii')})
        data, cropped, original = await pending
        self.assertFalse(cropped)
        self.assertEqual(len(data), original)
        self.assertIsNone((await vision.read())[0])
        self.assertEqual((await vision.read(mode='full'))[0], data)
        self.assertEqual((await vision.read(crop=False))[0], data)
        await vision.stop(conn)

    async def test_duplicate_filter_crop_and_stop(self):
        conn = AsyncMock()
        vision = Vision(Live())
        await vision.start(conn)
        image = Image.new('RGB', (640, 480), 'white')
        for i in range(3):
            if i == 2:
                image.paste('red', (40, 40, 90, 90))
            out = BytesIO()
            image.save(out, 'JPEG')
            vision.push(conn, {'sessionId': i, 'data': base64.b64encode(out.getvalue()).decode('ascii')})
            await vision.task
        self.assertEqual(vision.count, 2)
        self.assertEqual(sum(c.args[0] == 'Page.screencastFrameAck' for c in conn.call.await_args_list), 3)
        with Image.open(BytesIO(base64.b64decode(vision.image(True)))) as crop:
            self.assertLess(crop.width, 200)
        await vision.stop(conn)
        with self.assertRaises(ValueError):
            vision.image()
