import asyncio
import base64
import json
import os
from io import BytesIO
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image

from aitestlib.acceptance import Acceptance
from aitestlib.blackbox import Workspace, init_workspace
from aitestlib.data_ledger import WriteAudit
from aitestlib.dynamic_session import DynamicSession
from aitestlib.engine import Engine
from aitestlib.executor import execute_until
from aitestlib.exploration import Exploration
from aitestlib.flow import run_flow
from aitestlib.flow import prepare_suite
from aitestlib.inspection import page_inventory
from aitestlib.live import Live
from aitestlib.mcpsrv import Server, _save_replayable_suite
from aitestlib.result_summary import pause_summary, project_plan
from aitestlib.vision import Vision


class ArgumentValidationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = init_workspace(Path(self.folder.name) / 'box', 'https://example.test')
        self.server = Server(AsyncMock(), workspace=Workspace(self.root))

    async def test_blackbox_files_unknown_and_missing_arguments(self):
        with self.assertRaisesRegex(ValueError, '不支持参数 limit.*action、path、offset、content'):
            await self.server.call('blackbox_files', {'action': 'list', 'limit': 10})
        with self.assertRaisesRegex(ValueError, '缺少参数 action'):
            await self.server.call('blackbox_files', {})
        with self.assertRaisesRegex(ValueError, '指定工作区相对路径'):
            await self.server.call('blackbox_files', {'action': 'read'})
        with self.assertRaisesRegex(ValueError, '报告需要 1–500000 个字符'):
            await self.server.call('blackbox_files', {'action': 'write', 'path': 'reports/a.md'})

    def test_blackbox_advertises_run_suite_instead_of_single_flow_tools(self):
        names = {tool['name'] for tool in self.server.tools}
        self.assertIn('run_suite', names)
        self.assertIn('field_validation_batch', names)
        self.assertIn('page_inventory', names)
        self.assertNotIn('run_flow', names)
        self.assertNotIn('execute_until', names)
        self.assertNotIn('field_validation', names)

    async def test_tool_help_redirects_action_names_to_run_suite(self):
        with self.assertRaisesRegex(ValueError, 'run_suite.*tool_help'):
            await self.server.call('tool_help', {'name': 'expect_dialog'})

    async def test_blackbox_files_path_duplicate_offset_and_size_limits(self):
        (self.root / 'contracts/input.md').write_text('hello', encoding='utf-8')
        (self.root / 'misc').mkdir()
        (self.root / 'misc/outside.md').write_text('private', encoding='utf-8')
        for path in ('../outside.md', '/tmp/input.md', 'contracts/../input.md', 'contracts/sub/file.md'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, '只允许目录/文件名'):
                await self.server.call('blackbox_files', {'action': 'read', 'path': path})
        with self.assertRaisesRegex(ValueError, '输入只读'):
            await self.server.call('blackbox_files', {'action': 'read', 'path': 'misc/outside.md'})
        await self.server.call('blackbox_files', {'action': 'write', 'path': 'reports/once.md', 'content': 'abc'})
        with self.assertRaises(FileExistsError):
            await self.server.call('blackbox_files', {'action': 'write', 'path': 'reports/once.md', 'content': 'abc'})
        with self.assertRaisesRegex(ValueError, 'offset 超出文件长度'):
            await self.server.call('blackbox_files', {'action': 'read', 'path': 'reports/once.md', 'offset': 99})
        (self.root / 'contracts/large.md').write_bytes(b'a' * 4_000_001)
        with self.assertRaisesRegex(ValueError, '限 4 MB'):
            await self.server.call('blackbox_files', {'action': 'read', 'path': 'contracts/large.md'})
        try:
            (self.root / 'contracts/link.md').symlink_to(self.root / 'misc/outside.md')
        except OSError:
            pass
        else:
            with self.assertRaisesRegex(ValueError, '拒绝符号链接'):
                await self.server.call('blackbox_files', {'action': 'read', 'path': 'contracts/link.md'})


class FlowResultTests(unittest.IsolatedAsyncioTestCase):
    def make_engine(self):
        eng = Engine('', {})
        eng.live.update({'route': '/start', 'url': 'https://example.test/start', 'title': 'Start',
                         'layer': '', 'layer_open': False, 'layer_stack': [], 'errors': [],
                         'notices': [], 'fields': []})
        eng.live_sync = AsyncMock(side_effect=lambda: eng.live.state)
        eng.wait_idle = AsyncMock(return_value=True)
        eng.click = AsyncMock(return_value={})
        eng.state = AsyncMock(side_effect=lambda: dict(eng.live.state))
        eng.dump = AsyncMock(return_value={})
        return eng

    async def test_plan_result_aggregates_page_ui_network_and_assertion(self):
        eng = self.make_engine()

        async def click(*args, **kwargs):
            eng.requests.append({'id': 'w1', 'method': 'PUT', 'url': 'https://example.test/api/configs/5',
                                 'status': 200, 'finished': True, 'resource_type': 'Fetch', 'ms': 8})
            eng.live.emit('input', fields=['审核模式'])
            eng.live.emit('notice', text='规则已保存')
            eng.live.update({'route': '/done', 'url': 'https://example.test/done', 'title': 'Done',
                             'notices': ['规则已保存'], 'fields': ['审核模式']})
            return {}

        eng.click.side_effect = click
        result = await execute_until(eng, [{'click': '保存', 'expect': {'route': '/done'}}])
        self.assertEqual((result['status'], result['completed']), ('completed', 1))
        self.assertEqual(result['page']['url'], 'https://example.test/done')
        self.assertTrue(result['page']['changed'])
        self.assertIn('规则已保存', result['ui_delta']['messages'])
        self.assertEqual(result['ui_delta']['changed_fields'], [{'label': '审核模式'}])
        self.assertEqual(result['network_delta']['requests'][0]['request_id'], 'w1')
        self.assertEqual(result['network_delta']['writes'][0]['outcome'], 'http_success')
        assertion = result['assertions'][0]
        self.assertTrue(assertion['ok'])
        self.assertEqual(assertion['expected'], {'route': '/done'})
        self.assertEqual(assertion['actual']['route'], '/done')
        self.assertIn('w1', assertion['request_ids'])
        self.assertIsNone(result['pause'])

    async def test_top_level_validation_expectation_is_an_expected_interaction(self):
        eng = self.make_engine()
        message = '请输入大于 0 且最多两位小数的金额'
        eng.dump.return_value = {'layer': {'fields': [
            {'label': '订单金额阈值', 'value': '0', 'invalid': True, 'error': message}]},
            'errors': [message]}

        def invalid(*args, **kwargs):
            eng.live.emit('validation_error', text='请输入年累计额度')
            eng.live.emit('validation_error', text=message)
            eng.live.update({'errors': ['请输入年累计额度', message]})
            return {}

        eng.click.side_effect = invalid
        result = await execute_until(eng, [{'click': '保存'}], expect={'validation': {
            'field': '订单金额阈值', 'state': 'invalid', 'message': message}})
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['expected_interactions'], 1)
        self.assertIsNone(result['pause'])
        self.assertEqual(result['assertions'][0]['interaction'], 'expected_interaction')
        self.assertIn(message, result['assertions'][0]['actual']['errors'])

    async def test_expected_dialog_can_click_declared_action_without_pause(self):
        eng = self.make_engine()

        async def click(text, **kwargs):
            if text == '取 消':
                eng.live.update({'layer_open': True, 'layer': '放弃未保存的修改?',
                                 'layer_stack': [1], 'fields': [], 'errors': []})
            else:
                eng.live.update({'layer_open': False, 'layer': '', 'layer_stack': [],
                                 'fields': [], 'errors': []})
            return {}

        eng.click.side_effect = click
        result = await execute_until(eng, [{'click': '取 消'}], expect_dialog={
            'title': '放弃未保存的修改?', 'action': '继续编辑'})
        self.assertEqual((result['status'], result['completed'], result['planned']), ('completed', 2, 2))
        self.assertIsNone(result['pause'])
        self.assertEqual(result['expected_interactions'], 1)
        self.assertEqual([call.args[0] for call in eng.click.await_args_list], ['取 消', '继续编辑'])
        self.assertTrue(all(item['ok'] for item in result['assertions']))

    async def test_pause_classification_distinguishes_business_and_runtime(self):
        eng = self.make_engine()
        eng.click.side_effect = lambda *a, **k: eng.live.emit('validation_error', text='必填')
        result = await execute_until(eng, [{'click': '保存'}])
        self.assertEqual(result['reason'], 'validation_error')
        self.assertEqual(result['pause']['classification'], 'recoverable_business_error')
        self.assertEqual(pause_summary('network_error', None, 0, 1)['classification'],
                         'unexpected_runtime_error')

    async def test_run_flow_merges_stages_and_keeps_stage_assertion_ids(self):
        eng = self.make_engine()

        async def click(text, **kwargs):
            route = '/one' if text == '一' else '/two'
            eng.requests.append({'id': text, 'method': 'GET', 'url': 'https://example.test' + route,
                                 'status': 200, 'finished': True, 'resource_type': 'Fetch'})
            eng.live.update({'route': route, 'url': 'https://example.test' + route, 'title': text})
            return {}

        eng.click.side_effect = click
        result = await run_flow(eng, [
            {'name': '第一阶段', 'actions': [{'click': '一', 'expect': {'route': '/one'}}]},
            {'name': '第二阶段', 'actions': [{'click': '二', 'expect': {'route': '/two'}}]},
        ])
        self.assertEqual((result['status'], result['actions_completed'], result['actions_total']),
                         ('completed', 2, 2))
        self.assertEqual([item['id'] for item in result['assertions']], ['s1-a1', 's2-a1'])
        self.assertEqual(result['page']['url'], 'https://example.test/two')
        self.assertTrue(result['page']['changed'])
        self.assertEqual({item['request_id'] for item in result['network_delta']['requests']}, {'一', '二'})
        self.assertEqual(len(result['stages']), 2)
        self.assertTrue(all(stage['assertions'] for stage in result['stages']))

    async def test_run_flow_requires_at_least_one_verifiable_condition(self):
        with self.assertRaisesRegex(ValueError, '至少需要一个'):
            await run_flow(self.make_engine(), [{'name': 'x', 'actions': [{'click': '保存'}]}])

    async def test_interrupted_plan_marks_unreached_assertion_not_evaluated(self):
        eng = self.make_engine()

        async def click(*args, **kwargs):
            eng.live.update({'layer': '确认', 'layer_open': True, 'layer_stack': ['确认']})
            return {}

        eng.click.side_effect = click
        result = await execute_until(eng, [{'click': '查看', 'expect': {'route': '/start'}, 'timeout': 0.05}])
        self.assertEqual(result['reason'], 'unexpected_dialog')
        self.assertEqual(result['assertions'][0]['status'], 'not_evaluated')
        self.assertIsNone(result['assertions'][0]['ok'])
        self.assertIsNone(result['assertions'][0]['failure'])
        self.assertTrue(result['assertions'][0]['evaluation_reason'])

    async def test_reached_but_false_assertion_still_marks_failed(self):
        eng = self.make_engine()
        result = await execute_until(eng, [{'click': '查看',
                                            'wait_for': {'route': '/missing'}, 'timeout': 0.05}])
        self.assertEqual(result['assertions'][0]['status'], 'failed')
        self.assertIs(result['assertions'][0]['ok'], False)

    async def test_network_interruption_marks_unreached_assertion_blocked(self):
        eng = self.make_engine()

        async def click(*args, **kwargs):
            eng.live.emit('network_error')
            return {}

        eng.click.side_effect = click
        result = await execute_until(eng, [{'click': '保存', 'expect': {'route': '/start'}, 'timeout': 0.05}])
        self.assertEqual(result['assertions'][0]['status'], 'blocked')
        self.assertIsNone(result['assertions'][0]['ok'])

    def test_prepare_suite_requires_multiple_valid_cases_before_execution(self):
        one = {'id': 'one', 'stages': [{'name': 'x', 'actions': [{'check': {'route': '/'}}]}]}
        with self.assertRaisesRegex(ValueError, '2–24'):
            prepare_suite([one], True)
        second = {'id': 'two', 'stages': [{'name': 'y', 'actions': [{'click': '保存'}]}]}
        with self.assertRaisesRegex(ValueError, '至少需要一个'):
            prepare_suite([one, second], True)
        with self.assertRaisesRegex(ValueError, '用例 id 重复'):
            prepare_suite([one, {**one, 'name': 'duplicate'}], True)

    def test_include_projection_is_explicit_and_keeps_status(self):
        result = {'status': 'completed', 'completed': 1, 'planned': 1, 'reason': None,
                  'page': {'url': 'x'}, 'ui_delta': {'messages': []}, 'network_delta': {'requests': []},
                  'readback': {'status': 'pending'}, 'assertions': [], 'evidence': [],
                  'state': {'route': '/'}, 'table_diff': {'changed': True}}
        projected = project_plan(result, ['network'])
        self.assertEqual(projected['status'], 'completed')
        self.assertIn('network_delta', projected)
        self.assertIn('page', projected)
        self.assertIn('readback', projected)
        self.assertNotIn('state', projected)
        self.assertIn('page', project_plan(result, []))
        self.assertIn('state', project_plan(result, ['state']))

    async def test_query_ui_cache_reuses_revision_and_expires_on_change(self):
        eng = Engine('', {})
        eng.conn = AsyncMock(closed=False)
        eng.conn.closed = False
        eng.ev = AsyncMock(return_value={'fields': []})
        server = Server(AsyncMock(return_value=eng))
        server.engine = eng
        first = json.loads(await server.call('query_ui', {'include': ['fields']}))
        second = json.loads(await server.call('query_ui', {'include': ['fields']}))
        self.assertEqual(second['fields'], first['fields'])
        self.assertTrue(second['cached'])
        self.assertFalse(second['changed'])
        self.assertEqual(eng.ev.await_count, 2)
        eng.live.revision += 1
        eng.ev.return_value = {'fields': [{'label': '新控件'}]}
        third = json.loads(await server.call('query_ui', {'include': ['fields']}))
        self.assertEqual(third['fields'], [{'label': '新控件'}])
        self.assertEqual(eng.ev.await_count, 4)


class FrameProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_mode_accepts_scale_and_region_requires_selector(self):
        eng = Engine('', {})
        eng.conn = AsyncMock(closed=False)
        eng.conn.closed = False
        eng.vision = Vision(eng.live)
        eng.vision.active = True
        eng.vision.read = AsyncMock(return_value=('jpeg', False, 4))
        eng.vision.last_region = {'reason': 'requested_full', 'semantic_reason': 'no_target', 'source': 'full'}
        server = Server(AsyncMock(return_value=eng))
        server.engine = eng
        self.assertEqual(await server.call('live_frame', {'mode': 'full', 'scale': 2}), 'jpeg')
        self.assertEqual(eng.vision.read.await_args.kwargs['scale'], 2)
        with self.assertRaisesRegex(ValueError, 'mode=region 需要 selector'):
            await server.call('live_frame', {'mode': 'region'})
        eng.vision.focus = AsyncMock(return_value='focus')
        self.assertEqual(await server.call('live_frame', {'selector': 'img', 'index': 1, 'scale': 2,
                                                           'mode': 'region'}), 'focus')
        self.assertEqual(eng.vision.focus.await_args.kwargs['selector'], 'img')

    async def test_vision_full_scale_returns_resized_metadata(self):
        conn = AsyncMock()
        vision = Vision(Live())
        await vision.start(conn)
        out = BytesIO()
        Image.new('RGB', (100, 50), 'white').save(out, 'JPEG')
        vision.push(conn, {'sessionId': 1, 'data': base64.b64encode(out.getvalue()).decode('ascii')})
        await vision.task
        data, cropped, original = await vision.read(mode='full', scale=2, wait_ms=0)
        self.assertFalse(cropped)
        self.assertEqual(len(data), len(data))
        self.assertEqual(original, len(vision.frame))
        with Image.open(BytesIO(base64.b64decode(data))) as image:
            self.assertEqual(image.size, (200, 100))
        self.assertEqual(vision.last_region['original_size'], [100, 50])
        self.assertEqual(vision.last_region['returned_size'], [200, 100])
        self.assertEqual(vision.last_region['mode'], 'full')
        await vision.stop(conn)


class EvidenceAndReportingTests(unittest.IsolatedAsyncioTestCase):
    def test_write_audit_links_only_passed_get_readback(self):
        eng = Engine('', {})
        eng.requests = [
            {'id': 'w1', 'method': 'PUT', 'url': 'https://example.test/api/orders/1?secret=1',
             'status': 200, 'finished': True},
            {'id': 'g1', 'method': 'GET', 'url': 'https://example.test/api/orders/1',
             'status': 200, 'finished': True},
        ]
        audit = WriteAudit()
        audit.collect(eng, 'execute_until')
        before = audit.summary()
        self.assertEqual(before['writes']['successful'], 1)
        self.assertEqual(before['readbacks'], {'verified': 0, 'pending': 0, 'failed': 0, 'observed': 1})
        self.assertEqual(before['needs_readback'], 1)
        self.assertNotIn('secret', json.dumps(before))
        self.assertEqual(audit.readback_candidates(eng)[0]['readback_request_id'], 'g1')
        self.assertEqual(audit.readback_candidates(eng)[0]['state'], 'observed')
        audit.note_assertions(eng, [{'status': 'passed', 'actual': {'request_id': 'w1'}}])
        self.assertEqual(audit.summary()['readbacks']['verified'], 0)
        audit.note_assertions(eng, [{'status': 'passed', 'actual': {'request_id': 'g1'}}])
        after = audit.summary()
        self.assertEqual(after['readbacks']['verified'], 1)
        self.assertEqual(after['readbacks']['pending'], 0)
        self.assertEqual(after['needs_readback'], 0)
        self.assertEqual(audit.readback_candidates(eng), [])

    def test_readback_candidate_exposes_safe_fields_without_claiming_verified(self):
        eng = Engine('', {})
        eng.requests = [
            {'id': 'w1', 'method': 'POST', 'url': 'https://example.test/api/units', 'status': 200, 'finished': True},
            {'id': 'g1', 'method': 'GET', 'url': 'https://example.test/api/units', 'status': 200,
             'finished': True, 'resp': json.dumps({'data': {'name': '公斤', 'code': 'kg', 'password': 'secret'}})},
        ]
        audit = WriteAudit()
        audit.collect(eng, 'execute_until')
        item = audit.readback_candidates(eng)[0]
        self.assertEqual(item['state'], 'observed')
        self.assertEqual(item['observed_fields']['data.name'], '公斤')
        self.assertNotIn('data.password', item['observed_fields'])
        self.assertEqual(item['suggested_expect']['response']['path_exact'], '/api/units')
        self.assertEqual(audit.summary()['readbacks']['verified'], 0)

    def test_saved_suite_is_deduplicated_and_versions_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = init_workspace(Path(folder) / 'box', 'https://example.test')
            workspace = Workspace(root)
            prepared = [{'id': 'a', 'name': 'A', 'stages': [{'name': 'A', 'actions': []}], 'cleanup': None},
                        {'id': 'b', 'name': 'B', 'stages': [{'name': 'B', 'actions': []}], 'cleanup': None}]
            first = _save_replayable_suite(workspace, prepared, workspace.origin, {'url': 'https://example.test/a'})
            same = _save_replayable_suite(workspace, prepared, workspace.origin, {'url': 'https://example.test/a'})
            self.assertEqual(same, first)
            changed = json.loads(json.dumps(prepared))
            changed[0]['stages'][0]['actions'] = [{'check': {'text': 'ok'}}]
            second = _save_replayable_suite(workspace, changed, workspace.origin, {'url': 'https://example.test/a'})
            self.assertNotEqual(second, first)
            data = json.loads((root / second).read_text())
            self.assertEqual(data['suite_version'], 2)

    def test_exploration_status_assertions_and_pause_classes(self):
        archive = Exploration()
        result = {'status': 'completed', 'completed': 1, 'assertions': [
            {'id': 'a1', 'step': 1, 'ok': True, 'status': 'passed', 'expected': {'route': '/done'},
             'actual': {'route': '/done'}, 'request_ids': ['r1']}],
            'evidence': [{'saved': 'evidence/one.png'}], 'readback': {'writes': 0, 'requests': []}}
        archive.record('execute_until', 'case', result)
        self.assertEqual(result['verification'], 'verified')
        row = archive.summary()['entries'][0]
        self.assertEqual(row['assertions'][0]['id'], 'case:a1')
        self.assertEqual(row['assertions'][0]['evidence'], ['evidence/one.png'])
        self.assertEqual(archive.summary()['assertions'],
                         {'total': 1, 'passed': 1, 'failed': 0, 'not_evaluated': 0, 'blocked': 0})
        paused = {'status': 'completed', 'completed': 1, 'assertions': [],
                  'readback': {'writes': 0, 'requests': []}}
        archive.record('execute_until', 'ignored', paused)
        self.assertEqual(archive.summary()['outcomes']['verified'], 1)
        archive.record('execute_until', 'paused-case', {
            'status': 'paused', 'completed': 0, 'reason': 'validation_error',
            'pause': {'classification': 'recoverable_business_error'},
            'assertions': [], 'readback': {'writes': 0, 'requests': []}})
        summary = archive.summary()
        self.assertEqual(summary['pause_classes'], {'recoverable_business_error': 1})

    def test_exploration_separates_not_evaluated_from_failed_assertions(self):
        archive = Exploration()
        archive.record('run_suite', 'case', {
            'status': 'paused', 'completed': 0, 'reason': 'unexpected_dialog',
            'pause': {'classification': 'recoverable_business_error'},
            'assertions': [{'id': 'a1', 'step': 1, 'ok': None, 'status': 'not_evaluated',
                            'expected': {'route': '/'}, 'actual': {}}],
            'readback': {'writes': 0, 'requests': []}})
        summary = archive.summary()
        self.assertEqual(summary['assertions'],
                         {'total': 1, 'passed': 0, 'failed': 0, 'not_evaluated': 1, 'blocked': 0})
        self.assertEqual(summary['outcomes'], {'paused': 1})

    def test_acceptance_exploration_mode_and_write_accounting(self):
        with tempfile.TemporaryDirectory() as folder:
            root = init_workspace(Path(folder) / 'box', 'https://example.test')
            acceptance = Acceptance(Workspace(root))
            summary = acceptance.summary(write_audit={'total': 4, 'readbacks': {'verified': 2}})
            self.assertEqual(summary['status'], 'exploration_review')
            self.assertEqual((summary['mode'], summary['planned_cases'], summary['coverage_mode']),
                             ('exploration', 0, 'no_predefined_plan'))
            self.assertEqual((summary['writes_dispatched'], summary['exploration_writes_dispatched'],
                              summary['write_audit_total'], summary['readbacks_verified']), (0, 4, 4, 2))
            self.assertEqual(summary['writes_dispatched_scope'], 'planned_acceptance_only')

    def test_acceptance_later_save_keeps_metrics_and_evidence_details(self):
        with tempfile.TemporaryDirectory() as folder:
            root = init_workspace(Path(folder) / 'box', 'https://example.test')
            acceptance = Acceptance(Workspace(root))
            item = {'saved': 'evidence/shot.png', 'case_id': 'case', 'reason': 'write_success',
                    'cursor': 'abc:1', 'request_ids': ['r1'], 'assertion_ids': ['case:a1']}
            acceptance.record_evidence(item)
            name = acceptance.save({'calls': {'execute_until': 1}}, {'total': 1, 'readbacks': {'verified': 1}})
            acceptance.save()
            saved = json.loads((root / 'reports' / name).read_text(encoding='utf-8'))
            self.assertEqual(saved['metrics'], {'calls': {'execute_until': 1}})
            self.assertEqual(saved['write_audit']['total'], 1)
            self.assertEqual(saved['evidence_details'][0]['assertion_ids'], ['case:a1'])

    async def test_server_auto_evidence_binds_successful_write(self):
        with tempfile.TemporaryDirectory() as folder:
            root = init_workspace(Path(folder) / 'box', 'https://example.test')
            workspace = Workspace(root)
            origin = workspace.origin
            eng = Engine('', {})
            eng.conn = AsyncMock(closed=False)
            eng.conn.closed = False
            eng.live.update({'origin': origin, 'route': '/', 'url': origin + '/', 'title': 'T',
                             'layer': '', 'layer_open': False, 'layer_stack': [], 'errors': [],
                             'notices': [], 'fields': []})
            eng.ev = AsyncMock(return_value=origin)
            eng.live_sync = AsyncMock(side_effect=lambda: eng.live.state)
            eng.wait_idle = AsyncMock(return_value=True)
            eng.state = AsyncMock(side_effect=lambda: dict(eng.live.state))
            eng.dump = AsyncMock(return_value={})

            async def click(*args, **kwargs):
                eng.requests.append({'id': 'w1', 'method': 'PUT', 'url': origin + '/api/configs/5',
                                     'status': 200, 'finished': True, 'resource_type': 'Fetch'})
                eng.live.update({'route': '/done', 'url': origin + '/done'})
                return {}

            eng.click = AsyncMock(side_effect=click)

            async def shot(path, *args, **kwargs):
                Path(path).write_bytes(b'png')
                return path

            eng.shot = AsyncMock(side_effect=shot)
            server = Server(AsyncMock(return_value=eng), workspace=workspace)
            server.engine = eng
            result = json.loads(await server.call('execute_until', {
                'case_id': 'evidence-case',
                'actions': [{'click': '保存', 'expect': {'route': '/done'}}]}))
            self.assertEqual(result['readback']['status'], 'pending')
            self.assertEqual(result['readback']['suggestions'][0]['state'], 'pending')
            self.assertEqual(result['readback']['suggestions'][0]['write_request_id'], 'w1')
            self.assertEqual(result['evidence'][0]['reason'], 'write_success')
            self.assertTrue((root / result['evidence'][0]['saved']).is_file())
            self.assertEqual(result['assertions'][0]['evidence'], [result['evidence'][0]['saved']])
            report = server.report()
            self.assertEqual(report['acceptance']['exploration']['runs'], 1)
            self.assertIn(result['evidence'][0]['saved'],
                          report['acceptance']['exploration']['evidence']['evidence-case'])
            self.assertEqual(report['acceptance']['evidence_details'][0]['assertion_ids'],
                             result['evidence'][0]['assertion_ids'])

    async def test_save_evidence_refreshes_metrics_after_quality_report(self):
        with tempfile.TemporaryDirectory() as folder:
            root = init_workspace(Path(folder) / 'box', 'https://example.test')
            workspace = Workspace(root)
            eng = Engine('', {})
            eng.conn = AsyncMock(closed=False)
            eng.conn.closed = False
            eng.live.update({'origin': workspace.origin, 'route': '/', 'url': workspace.origin + '/',
                             'title': 'T', 'layer': '', 'layer_open': False, 'layer_stack': [],
                             'errors': [], 'notices': [], 'fields': []})
            eng.ev = AsyncMock(return_value=workspace.origin)
            async def shot(path, *args, **kwargs):
                Path(path).write_bytes(b'png')
                return path
            eng.shot = AsyncMock(side_effect=shot)
            server = Server(AsyncMock(return_value=eng), workspace=workspace)
            server.engine = eng
            await server.call('quality_report', {})
            await server.call('tool_help', {'name': 'run_suite'})
            await server.call('save_evidence', {'case_id': 'fresh'})
            saved = json.loads((root / 'reports' / f'acceptance-{server.acceptance.id}.json').read_text())
            self.assertEqual(saved['metrics']['calls']['tool_help'], 1)
            self.assertIn('snapshot_at', saved)


class SuiteTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_suite_executes_cases_in_one_call_and_records_each_case(self):
        with tempfile.TemporaryDirectory() as folder:
            root = init_workspace(Path(folder) / 'box', 'https://example.test')
            workspace = Workspace(root)
            eng = Engine('', {})
            eng.conn = AsyncMock(closed=False)
            eng.conn.closed = False
            eng.live.update({'origin': workspace.origin, 'route': '/start',
                             'url': workspace.origin + '/start', 'title': 'T',
                             'layer': '', 'layer_open': False, 'layer_stack': [],
                             'errors': [], 'notices': [], 'fields': []})
            eng.ev = AsyncMock(return_value=workspace.origin)
            eng.live_sync = AsyncMock(side_effect=lambda: eng.live.state)
            eng.wait_idle = AsyncMock(return_value=True)
            eng.state = AsyncMock(side_effect=lambda: dict(eng.live.state))
            eng.dump = AsyncMock(return_value={})
            async def click(text, **kwargs):
                eng.live.update({'route': '/' + text.lower()})
                return {}
            eng.click = AsyncMock(side_effect=click)
            server = Server(AsyncMock(return_value=eng), workspace=workspace)
            server.engine = eng
            result = json.loads(await server.call('run_suite', {
                'case_id': 'suite-day', 'cases': [
                    {'id': 'a', 'stages': [{'name': 'A', 'actions': [
                        {'click': 'One', 'wait_for': {'route': '/one'}}]}]},
                    {'id': 'b', 'stages': [{'name': 'B', 'actions': [
                        {'click': 'Two', 'wait_for': {'route': '/two'}}]}]}]}))
            self.assertEqual((result['status'], result['cases_total'], result['cases_completed'],
                              result['actions_completed']), ('completed', 2, 2, 2))
            self.assertEqual([case['id'] for case in result['cases']], ['suite-day:a', 'suite-day:b'])
            self.assertEqual(result['assertions_total'], 2)
            self.assertEqual(result['assertions_passed'], 2)
            self.assertEqual(eng.click.await_count, 2)
            saved = result['saved_suite']
            self.assertTrue(saved.startswith('scenarios/suite-'))
            self.assertTrue((root / saved).is_file())
            saved_data = json.loads((root / saved).read_text())
            self.assertTrue(saved_data['page']['url'].endswith('/two'))
            self.assertEqual(server._known_suites(url=saved_data['page']['url'])[0]['path'], saved)
            with patch('aitestlib.inspection.page_inventory', AsyncMock(return_value={
                    'pages': [{'route': '/two', 'url': saved_data['page']['url']}]})):
                inventory = json.loads(await server.call('page_inventory', {}))
            self.assertEqual(inventory['known_suites'][0]['path'], saved)
            eng.click.reset_mock()
            replay = json.loads(await server.call('replay_suite', {'path': saved}))
            self.assertEqual((replay['status'], replay['cases_completed'], replay['cases_total']),
                             ('completed', 2, 2))
            self.assertEqual(replay['replayed_from'], saved)
            self.assertEqual(eng.click.await_count, 2)
            report = server.report()
            self.assertEqual(report['acceptance']['exploration']['runs'], 4)
            self.assertEqual(sorted(e['id'] for e in report['acceptance']['exploration']['entries'][:2]),
                             ['suite-day:a', 'suite-day:b'])
            self.assertEqual(report['metrics']['run_flows']['count'], 4)
            self.assertEqual(report['metrics']['suites'], {'count': 2, 'cases': 4, 'completed': 4})
            from aitestlib import cli
            eng.target = {'url': workspace.origin + '/'}
            eng.close = AsyncMock()
            with patch('aitestlib.cli._open', AsyncMock(return_value=eng)), patch('builtins.print'):
                code = await cli.cmd_replay_suite(SimpleNamespace(
                    suite=str(root / saved), allow_writes=True, on_pause='stop', timeout_seconds=30))
            self.assertEqual(code, 0)
            self.assertEqual(eng.click.await_count, 4)

    async def test_run_suite_stops_by_default_after_paused_case(self):
        with tempfile.TemporaryDirectory() as folder:
            root = init_workspace(Path(folder) / 'box', 'https://example.test')
            workspace = Workspace(root)
            eng = Engine('', {})
            eng.conn = AsyncMock(closed=False)
            eng.conn.closed = False
            eng.live.update({'origin': workspace.origin, 'route': '/start',
                             'url': workspace.origin + '/start', 'title': 'T',
                             'layer': '', 'layer_open': False, 'layer_stack': [],
                             'errors': [], 'notices': [], 'fields': []})
            eng.ev = AsyncMock(return_value=workspace.origin)
            eng.live_sync = AsyncMock(side_effect=lambda: eng.live.state)
            eng.wait_idle = AsyncMock(return_value=True)
            eng.state = AsyncMock(side_effect=lambda: dict(eng.live.state))
            eng.dump = AsyncMock(return_value={})
            eng.click = AsyncMock(return_value={})
            server = Server(AsyncMock(return_value=eng), workspace=workspace)
            server.engine = eng
            result = json.loads(await server.call('run_suite', {'cases': [
                {'id': 'a', 'stages': [{'name': 'A', 'actions': [
                    {'click': 'One', 'wait_for': {'route': '/one'}, 'timeout': 0.05}]}]},
                {'id': 'b', 'stages': [{'name': 'B', 'actions': [
                    {'click': 'Two', 'wait_for': {'route': '/two'}}]}]}]}))
            self.assertEqual((result['status'], result['cases_completed'], result['cases_remaining']),
                             ('paused', 0, 2))
            self.assertEqual(eng.click.await_count, 1)

    async def test_run_suite_checkpoint_resumes_only_unattempted_cases(self):
        with tempfile.TemporaryDirectory() as folder:
            root = init_workspace(Path(folder) / 'box', 'https://example.test')
            workspace = Workspace(root)
            eng = Engine('', {})
            eng.conn = AsyncMock(closed=False)
            eng.conn.closed = False
            eng.live.update({'origin': workspace.origin, 'route': '/start',
                             'url': workspace.origin + '/start', 'title': 'T',
                             'layer': '', 'layer_open': False, 'layer_stack': [],
                             'errors': [], 'notices': [], 'fields': []})
            eng.ev = AsyncMock(return_value=workspace.origin)
            eng.live_sync = AsyncMock(side_effect=lambda: eng.live.state)
            eng.wait_idle = AsyncMock(return_value=True)
            eng.state = AsyncMock(side_effect=lambda: dict(eng.live.state))
            eng.dump = AsyncMock(return_value={})

            async def click(text, **kwargs):
                routes = {'One': '/one', 'Two': '/wrong', 'Three': '/three', 'Fixed': '/fixed'}
                eng.live.update({'route': routes[text]})
                return {}

            eng.click = AsyncMock(side_effect=click)
            server = Server(AsyncMock(return_value=eng), workspace=workspace)
            server.engine = eng
            cases = [
                {'id': 'a', 'stages': [{'name': 'A', 'actions': [
                    {'click': 'One', 'wait_for': {'route': '/one'}}]}]},
                {'id': 'b', 'stages': [{'name': 'B', 'actions': [
                    {'click': 'Two', 'wait_for': {'route': '/two'}, 'timeout': 0.05}]}]},
                {'id': 'c', 'stages': [{'name': 'C', 'actions': [
                    {'click': 'Three', 'wait_for': {'route': '/three'}}]}]},
            ]
            first = json.loads(await server.call('run_suite', {'cases': cases}))
            self.assertEqual((first['status'], first['cases_completed'], first['checkpoint_cases']),
                             ('paused', 1, 1))
            self.assertTrue(first['checkpoint'])
            resumed = json.loads(await server.call('run_suite', {
                'checkpoint': first['checkpoint'],
                'resume_actions': [{'click': 'Fixed', 'wait_for': {'route': '/fixed'}}]}))
            self.assertEqual((resumed['status'], resumed['cases_completed'], resumed['cases_total'],
                              resumed['resumed']), ('completed', 2, 2, True))
            self.assertEqual([case['id'] for case in resumed['cases']], ['b-continued', 'c'])
            self.assertEqual(eng.click.await_count, 4)
            self.assertTrue(resumed['learned_draft'].startswith('scenarios/draft-resume-'))
            draft = json.loads((root / resumed['learned_draft']).read_text())
            self.assertEqual((draft['status'], draft['source_case_id']), ('draft', 'b'))
            with self.assertRaisesRegex(ValueError, 'checkpoint 不存在或已使用'):
                await server.call('run_suite', {'checkpoint': first['checkpoint']})

    async def test_run_suite_runs_case_cleanup_after_success_and_pause(self):
        with tempfile.TemporaryDirectory() as folder:
            root = init_workspace(Path(folder) / 'box', 'https://example.test')
            workspace = Workspace(root)
            eng = Engine('', {})
            eng.conn = AsyncMock(closed=False)
            eng.conn.closed = False
            eng.live.update({'origin': workspace.origin, 'route': '/start',
                             'url': workspace.origin + '/start', 'title': 'T',
                             'layer': '', 'layer_open': False, 'layer_stack': [],
                             'errors': [], 'notices': [], 'fields': []})
            eng.ev = AsyncMock(return_value=workspace.origin)
            eng.live_sync = AsyncMock(side_effect=lambda: eng.live.state)
            eng.wait_idle = AsyncMock(return_value=True)
            eng.state = AsyncMock(side_effect=lambda: dict(eng.live.state))
            eng.dump = AsyncMock(return_value={})

            async def click(text, **kwargs):
                eng.live.update({'route': '/' + text.lower()})
                return {}

            eng.click = AsyncMock(side_effect=click)
            server = Server(AsyncMock(return_value=eng), workspace=workspace)
            server.engine = eng
            cases = [
                {'id': 'ok', 'stages': [{'name': 'A', 'actions': [
                    {'click': 'One', 'wait_for': {'route': '/one'}}]}],
                 'cleanup': [{'click': 'Clean', 'wait_for': {'route': '/clean'}}]},
                {'id': 'bad', 'stages': [{'name': 'B', 'actions': [
                    {'click': 'Bad', 'wait_for': {'route': '/two'}, 'timeout': 0.05}]}],
                 'cleanup': [{'click': 'Clean2', 'wait_for': {'route': '/clean2'}}]},
            ]
            result = json.loads(await server.call('run_suite', {'cases': cases}))
            self.assertEqual((result['status'], result['cases_completed']), ('paused', 1))
            self.assertEqual(result['cases'][0]['cleanup']['status'], 'completed')
            self.assertEqual(result['cases'][1]['cleanup']['status'], 'completed')
            self.assertEqual(result['cases'][1]['reason'], 'wait_for')
            self.assertEqual(eng.click.await_count, 4)

    async def test_run_suite_auto_readback_asserts_get_fields_and_verifies_write(self):
        with tempfile.TemporaryDirectory() as folder:
            root = init_workspace(Path(folder) / 'box', 'https://example.test')
            workspace = Workspace(root)
            eng = Engine('', {})
            eng.conn = AsyncMock(closed=False)
            eng.conn.closed = False
            eng.live.update({'origin': workspace.origin, 'route': '/start',
                             'url': workspace.origin + '/start', 'title': 'T',
                             'layer': '', 'layer_open': False, 'layer_stack': [],
                             'errors': [], 'notices': [], 'fields': []})
            eng.ev = AsyncMock(return_value=workspace.origin)
            eng.live_sync = AsyncMock(side_effect=lambda: eng.live.state)
            eng.wait_idle = AsyncMock(return_value=True)
            eng.state = AsyncMock(side_effect=lambda: dict(eng.live.state))
            eng.dump = AsyncMock(return_value={})

            async def click(text, **kwargs):
                if text in ('Save', 'SaveBad'):
                    url = workspace.origin + '/api/units'
                    suffix = '' if text == 'Save' else 'bad'
                    eng.requests.extend([
                        {'id': 'w1' + suffix, 'method': 'POST', 'url': url, 'status': 200, 'finished': True},
                        {'id': 'g1' + suffix, 'method': 'GET', 'url': url, 'status': 200, 'finished': True,
                         'resp': json.dumps({'data': {'name': '公斤' if text == 'Save' else '克', 'id': 11}})},
                    ])
                eng.live.update({'route': '/' + text.lower()})
                return {}

            eng.click = AsyncMock(side_effect=click)
            server = Server(AsyncMock(return_value=eng), workspace=workspace)
            server.engine = eng
            result = json.loads(await server.call('run_suite', {'cases': [
                {'id': 'readback', 'stages': [{'name': '保存', 'actions': [
                    {'click': 'Save', 'wait_for': {'route': '/save'}}]}],
                 'readback': {'method': 'GET', 'path_exact': '/api/units', 'status': 200,
                              'json': {'data.name': {'equals': '公斤'}, 'data.id': {'equals': 11}}}},
                {'id': 'next', 'stages': [{'name': '下一步', 'actions': [
                    {'click': 'Other', 'wait_for': {'route': '/other'}}]}]},
            ]}))
            self.assertEqual((result['status'], result['cases_completed']), ('completed', 2))
            assertion = result['cases'][0]['assertions'][-1]
            self.assertEqual((assertion['status'], assertion['automatic']), ('passed', True))
            self.assertEqual(assertion['actual']['request_id'], 'g1')
            self.assertEqual(result['cases'][0]['readback']['status'], 'verified')
            self.assertEqual(server.report()['write_audit']['readbacks']['verified'], 1)
            rejected = json.loads(await server.call('run_suite', {'cases': [
                {'id': 'bad-readback', 'stages': [{'name': '保存', 'actions': [
                    {'click': 'SaveBad', 'wait_for': {'route': '/savebad'}}]}],
                 'readback': {'method': 'GET', 'path_exact': '/api/units', 'status': 200,
                              'json': {'data.name': {'equals': '公斤'}}}},
                {'id': 'not-run', 'stages': [{'name': '不执行', 'actions': [
                    {'click': 'Other', 'wait_for': {'route': '/other'}}]}]},
            ]}))
            self.assertEqual((rejected['status'], rejected['cases_completed'],
                              rejected['cases'][0]['reason']), ('paused', 0, 'readback_failed'))
            self.assertEqual(rejected['cases'][0]['assertions'][-1]['status'], 'failed')

    async def test_field_validation_batch_aggregates_fields_and_records_each_group(self):
        with tempfile.TemporaryDirectory() as folder:
            root = init_workspace(Path(folder) / 'box', 'https://example.test')
            workspace = Workspace(root)
            eng = SimpleNamespace(conn=SimpleNamespace(closed=False),
                                  ev=AsyncMock(return_value=workspace.origin))
            server = Server(AsyncMock(return_value=eng), workspace=workspace)
            server.engine = eng
            results = [{'status': 'passed', 'total': 2, 'passed': 2, 'restore': 'verified',
                        'cases': [{'index': 1, 'expect': 'valid', 'classification': 'accepted', 'ok': True},
                                  {'index': 2, 'expect': 'valid', 'classification': 'accepted', 'ok': True}]},
                       {'status': 'review', 'total': 1, 'passed': 0, 'restore': 'verified',
                        'cases': [{'index': 1, 'expect': 'invalid', 'classification': 'unchanged', 'ok': False}]}]
            with patch('aitestlib.field_cases.field_validation', AsyncMock(side_effect=results)):
                data = json.loads(await server.call('field_validation_batch', {
                    'case_id': 'fields', 'fields': [
                        {'id': 'name', 'field': '名称', 'cases': [{'value': '', 'expect': 'required'}]},
                        {'id': 'code', 'field': '编码', 'cases': [{'value': 'x', 'expect': 'invalid'}]}]}))
            self.assertEqual((data['status'], data['fields_total'], data['fields_passed'],
                              data['cases_total'], data['cases_passed']), ('review', 2, 1, 3, 2))
            self.assertEqual([row['id'] for row in data['fields']], ['fields:name', 'fields:code'])
            self.assertEqual(server.report()['acceptance']['exploration']['runs'], 2)


class InventoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_page_inventory_collects_tabs_and_restores_original(self):
        current = {'name': 'A'}
        eng = SimpleNamespace(live=SimpleNamespace(state={'url': 'https://example.test/', 'route': '/',
                                                          'title': 'Example'}))
        eng.wait_idle = AsyncMock(return_value=True)
        eng.live_sync = AsyncMock()
        eng.table = AsyncMock(return_value={'count': 1, 'columns': ['名称'], 'rowCount': 2,
                                            'rows': [['a'], ['b']], 'pager': ''})

        async def query(*args, **kwargs):
            return {'tabs': [{'name': name, 'selected': name == current['name']} for name in ('A', 'B', 'C')],
                    'fields': [], 'buttons': [], 'validation': [], 'dialogs': [], 'loading': False}

        async def click(engine, action, arg):
            current['name'] = arg['text']

        with patch('aitestlib.query_ui.query_ui', AsyncMock(side_effect=query)), \
                patch('aitestlib.actions.execute_action', AsyncMock(side_effect=click)):
            result = await page_inventory(eng, all_tabs=True)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['tabs_collected'], 3)
        self.assertEqual([page['active_tab'] for page in result['pages']], ['A', 'B', 'C'])
        self.assertTrue(result['restored'])
        self.assertEqual(current['name'], 'A')
        self.assertEqual(result['pages'][0]['table']['rowCount'], 2)


class WorkspaceResolutionTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name)
        self.home = self.base / 'home'
        self.dsh = self.base / 'dsh-home'
        self.profile = self.dsh / 'profiles/desktop'
        self.sessions = self.dsh / 'storages/session_projcache/sessions'
        self.profile.mkdir(parents=True)
        self.sessions.mkdir(parents=True)
        self.home.mkdir()
        self.one = self.base / 'one'
        self.two = self.base / 'two'
        self.one.mkdir()
        self.two.mkdir()

    def resolve(self, *, cwd, session=None, override=None):
        env = {'HOME': str(self.home), 'DSH_HOME': str(self.dsh),
               'AITEST_HOME': str(self.base / 'aitest-home'), 'AITEST_PROJECT': override or ''}
        with patch.dict(os.environ, env, clear=False), \
                patch('aitestlib.blackbox.os.getcwd', return_value=str(cwd)):
            if session is None:
                os.environ.pop('DSH_SESSION_ID', None)
            else:
                os.environ['DSH_SESSION_ID'] = session
            return Workspace.default()

    def write_session(self, name, cwd, mtime=None):
        file = self.sessions / (name + '.json')
        file.write_text(json.dumps({'record': {'identity': {'cwd': str(cwd)}}}), encoding='utf-8')
        if mtime is not None:
            os.utime(file, (mtime, mtime))
        return file

    def test_override_and_plain_cwd_precedence(self):
        session = self.write_session('session-current', self.one)
        workspace = self.resolve(cwd=self.profile, session='session-current', override=str(self.two))
        self.assertEqual(workspace.root, self.two.resolve() / '.aitest/blackbox')
        self.assertEqual(workspace.source, 'project_override')
        workspace = self.resolve(cwd=self.one, session='session-current')
        self.assertEqual(workspace.root, self.one.resolve() / '.aitest/blackbox')
        self.assertEqual(workspace.source, 'cwd')
        self.assertIsNone(workspace.session_file)

    def test_exact_dsh_session_uses_configured_dsh_home(self):
        exact = self.write_session('session-exact', self.one, mtime=1_700_000_000)
        self.write_session('session-newer', self.two, mtime=1_700_000_100)
        workspace = self.resolve(cwd=self.profile, session='session-exact')
        self.assertEqual(workspace.root, self.one.resolve() / '.aitest/blackbox')
        self.assertEqual(workspace.source, 'dsh_session_cache')
        self.assertEqual(workspace.session_file, str(exact.resolve()))
        self.assertFalse(workspace.ambiguous)

    def test_recent_multiple_projects_are_ambiguous_and_fall_back_safely(self):
        self.write_session('session-a', self.one, mtime=1_700_000_000)
        self.write_session('session-b', self.two, mtime=1_700_000_000.5)
        workspace = self.resolve(cwd=self.profile)
        self.assertEqual(workspace.root, self.profile.resolve() / '.aitest/blackbox')
        self.assertEqual(workspace.source, 'profile_cwd_fallback')
        self.assertTrue(workspace.ambiguous)
        self.assertIn('AITEST_PROJECT', workspace.warning)

    def test_latest_within_a_minute_wins_with_advisory_warning(self):
        self.write_session('session-a', self.one, mtime=1_700_000_000)
        self.write_session('session-b', self.two, mtime=1_700_000_010)
        workspace = self.resolve(cwd=self.profile)
        self.assertEqual(workspace.root, self.two.resolve() / '.aitest/blackbox')
        self.assertFalse(workspace.ambiguous)
        self.assertIn('60 秒', workspace.warning)

    def test_prewarmed_workspace_refreshes_at_first_interaction(self):
        self.write_session('session-old', self.one, mtime=1_700_000_000)
        workspace = self.resolve(cwd=self.profile)
        session = DynamicSession(workspace)
        self.assertEqual(session.workspace.root, self.one.resolve() / '.aitest/blackbox')
        self.write_session('session-current', self.two, mtime=1_700_000_100)
        env = {'HOME': str(self.home), 'DSH_HOME': str(self.dsh),
               'AITEST_HOME': str(self.base / 'aitest-home'), 'AITEST_PROJECT': ''}
        with patch.dict(os.environ, env, clear=False), \
                patch('aitestlib.blackbox.os.getcwd', return_value=str(self.profile)):
            os.environ.pop('DSH_SESSION_ID', None)
            asyncio.run(session.call('browser_status', {}))
        self.assertEqual(session.workspace.root, self.two.resolve() / '.aitest/blackbox')
        self.assertEqual(session.idle.workspace.root, session.workspace.root)
        self.assertFalse(session.workspace.auto_resolve)

    def test_old_unique_candidate_is_legacy_fallback_and_outside_profile_ignores_cache(self):
        self.write_session('session-a', self.one, mtime=1_700_000_000)
        self.write_session('session-b', self.two, mtime=1_700_000_100)
        workspace = self.resolve(cwd=self.profile)
        self.assertEqual(workspace.root, self.two.resolve() / '.aitest/blackbox')
        self.assertEqual(workspace.source, 'dsh_session_cache_latest')
        plain = self.base / 'plain'
        plain.mkdir()
        workspace = self.resolve(cwd=plain)
        self.assertEqual(workspace.root, plain.resolve() / '.aitest/blackbox')
        self.assertEqual(workspace.source, 'cwd')
        self.assertIsNone(workspace.session_file)

    def test_invalid_candidates_and_missing_cache_are_explicit_fallbacks(self):
        cases = [
            ('broken', None),
            ('missing-cwd', self.base / 'does-not-exist'),
            ('cwd-is-file', self.base / 'regular.txt'),
        ]
        (self.base / 'regular.txt').write_text('x', encoding='utf-8')
        for name, cwd in cases:
            with self.subTest(name=name):
                file = self.sessions / (name + '.json')
                if cwd is None:
                    file.write_text('{broken', encoding='utf-8')
                else:
                    file.write_text(json.dumps({'record': {'identity': {'cwd': str(cwd)}}}), encoding='utf-8')
                workspace = self.resolve(cwd=self.profile, session=name)
                self.assertEqual(workspace.root, self.profile.resolve() / '.aitest/blackbox')
                self.assertEqual(workspace.source, 'cwd')
                self.assertTrue(workspace.warning)
            (self.sessions / (name + '.json')).unlink()
        workspace = self.resolve(cwd=self.profile, session='session-absent')
        self.assertEqual(workspace.root, self.profile.resolve() / '.aitest/blackbox')
        self.assertIn('缓存不存在', workspace.warning)

    def test_missing_explicit_project_is_rejected(self):
        with self.assertRaisesRegex(ValueError, '项目目录不存在'):
            self.resolve(cwd=self.one, override=str(self.base / 'missing'))


if __name__ == '__main__':
    unittest.main()
