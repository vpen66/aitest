import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock

from aitestlib import quality
from aitestlib.cli import build_parser
from aitestlib.engine import Engine
from aitestlib.executor import prepare, execute_until
from aitestlib.field_cases import expand, field_validation
from aitestlib.history import regression_check
from aitestlib.observations import check
from aitestlib.unattended import ManagedChrome


class CompatibilityTest(unittest.TestCase):
    def test_standalone_wait_preserves_action_guard(self):
        plan = prepare([{'click': '打开'}, {'wait_for': {'layer': '详情'}, 'timeout': 4}], False)
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0][2]['wait_for'], {'layer': '详情'})
        self.assertEqual(plan[0][3], 4)
        self.assertEqual(prepare([{'wait_for': {'route_not': '/login'}}], False)[0][0], 'check')
        self.assertTrue(check(None, {'route_not': '/login'}, {}, 0))
        self.assertTrue(check(None, {'route_not': '/login'}, {'route': '#/login'}, 0))
        self.assertEqual(check(None, {'route_not': '/login'}, {'route': '#/home'}, 0), [])

    def test_managed_url_and_headless_opt_in(self):
        for url in ('file:///tmp/thing', 'https://user:pass@example.test', 'data:text/plain,hello'):
            with self.assertRaises(ValueError):
                ManagedChrome(url)
        self.assertTrue(build_parser().parse_args(['chrome','--headless']).headless)
        self.assertFalse(build_parser().parse_args(['chrome']).headless)

    def test_preflight_all_cases(self):
        for bad in [{'length':-1,'expect':'valid'}, {'value':'a','expect':'required'},
                    {'length':31,'value':'x','expect':'invalid'}, {'value':'','expect':'invalid','error':''}]:
            with self.assertRaises(ValueError):
                expand([{'value':'','expect':'required'}, bad])


class MatrixTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.eng = Engine('', {})
        self.state = {'identity':['home'], 'value':'original','invalid':False,'error':''}
        self.eng.ensure = AsyncMock()
        self.eng.ev = AsyncMock(side_effect=lambda _:dict(self.state))
        self.eng.live_sync = AsyncMock(return_value={})
        self.eng.wait_idle = AsyncMock(return_value=True)
        self.eng.wait_change = asyncio.sleep
        self.eng.fill = AsyncMock(side_effect=lambda field,value,**kwargs:self.state.update(value=value))

    async def test_validation_failure_preserves_case_and_restores(self):
        result = await field_validation(self.eng, '名称', [{'length':1,'expect':'invalid'},
                                        {'length':2,'expect':'valid'}], settle_ms=50)
        self.assertEqual((result['passed'],result['status'],result['restore']), (1,'review','verified'))
        self.assertEqual(self.state['value'], 'original')
        self.assertNotIn('original', json.dumps(result))

    async def test_auto_save_stops_before_restore(self):
        self.eng.fill.side_effect = lambda *a, **kw:self.eng.requests.append({'url':'https://x.test/save','method':'PUT'})
        result = await field_validation(self.eng, '名称', [{'value':'a','expect':'valid'}]*2, settle_ms=50)
        self.assertEqual((result['reason'], result['restore']), ('unexpected_write','blocked'))
        self.eng.fill.assert_awaited_once()

    async def test_changed_page_blocks_restore(self):
        self.eng.fill.side_effect = lambda *a, **kw:self.state.update(identity=['elsewhere'])
        result = await field_validation(self.eng, '名称', [{'value':'x','expect':'valid'}], settle_ms=50)
        self.assertEqual(result['reason'], 'field_changed')
        self.eng.fill.assert_awaited_once()

    async def test_stalled_animation_diagnosis(self):
        self.eng.fill.side_effect = RuntimeError('animating')
        result = await execute_until(self.eng,[{'fill':{'名称':'x'}}])
        self.assertEqual(result['reason'],'render_blocked')


class RegressionTest(unittest.IsolatedAsyncioTestCase):
    async def test_history_review_cannot_pass_with_missing_cases(self):
        with tempfile.TemporaryDirectory() as folder:
            eng = Engine('', {})
            eng.state = AsyncMock(return_value={'route':'home'})
            eng.shot = AsyncMock()
            def plan(key, route):
                return {'site':'alpha','feature':'orders','scenarios':{key:{'source':'spec',
                    'steps':[{'expect':{'route':route}, 'timeout':.01}]}}}
            await quality.execute(plan('old','missing'), eng, folder)
            self.assertEqual(regression_check(folder,'beta','orders')['missing'], [])
            gap = await quality.execute(plan('new','home'), eng, folder)
            self.assertEqual(gap['regression_missing'], ['old'])
            self.assertEqual(gap['status'], 'review')
            self.assertEqual(gap['total']['pending'], 1)
            fixed = await quality.execute(plan('old','home'), eng, folder)
            self.assertEqual(fixed['status'],'passed')
            self.assertFalse(regression_check(folder,'alpha','orders')['unresolved'])

    async def test_manual_reports_are_scoped_and_deduplicated(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder,'a.md').write_text('| D1 | 中 | 摘要 |\n### D1 名称边界\n', encoding='utf-8')
            Path(folder,'b.md').write_text('| D1 | 高 | 菜单顺序 |', encoding='utf-8')
            result = regression_check(folder,'alpha','orders',reports=['a.md','b.md','gone.md'])
            self.assertEqual([x['title'] for x in result['manual_review']], ['名称边界','菜单顺序'])
            self.assertEqual(result['unreadable'], ['gone.md'])
            with self.assertRaises(ValueError):
                regression_check(folder,'alpha','orders',reports=['../outside.md'])
