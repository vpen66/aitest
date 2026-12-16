import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import yaml

from aitestlib.blackbox import check_profile, headless_overlay
from aitestlib.dsh_audit import audit
from aitestlib.engine import Engine
from aitestlib.executor import execute_until
from aitestlib.flow import run_flow
from aitestlib.history import regression_check
from aitestlib.mcpsrv import Server
from aitestlib.unattended import ManagedChrome


class Retest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.eng = eng = Engine('local', {'id':'test'})
        eng.conn = Mock(closed=False)
        eng.live.update({'origin':'https://example.test','errors':[]})
        eng.live_sync = AsyncMock(side_effect=lambda:eng.live.state)
        eng.wait_idle = AsyncMock(return_value=True)
        eng.click = AsyncMock(return_value={})
        eng.state = AsyncMock(return_value={})
        eng.close = AsyncMock()
        self.server = Server(AsyncMock(return_value=eng))
        self.server.engine = eng

    async def test_write_windows_include_error_late_response_and_redirect(self):
        eng = self.eng
        async def dispatch(name, args):
            eng.requests.append(dict(id='same', method='PUT',url='https://example.test/secret?token=abc',
                                     post='secret',status=None,finished=False))
            if name=='act':
                raise RuntimeError('lost response')
            return 'ok'
        with patch.object(self.server,'_dispatch',side_effect=dispatch):
            with self.assertRaises(RuntimeError):
                await self.server.call('act',{})
            for name in ['batch','execute_until','run_flow']:
                await self.server.call(name,{})
        self.assertEqual(self.server.report()['write_audit']['outcomes'],{'unknown':4})
        for req,status in zip(eng.requests,[200,409,302,200]):
            req.update(status=status,finished=True)
        eng.requests.append(dict(id='later',method='POST',blocked=True,finished=True))
        eng.requests.append(dict(id='read',method='GET'))
        report = self.server.report()['write_audit']
        self.assertEqual(report['outcomes'],{'http_success':2,'http_other':2,'blocked':1})
        self.assertNotIn('secret',json.dumps(report))
        self.assertEqual([r['window'] for r in report['recent']],['act','batch','execute_until','run_flow','background'])
        self.assertEqual(json.loads(await self.server.call('metrics',{}))['write_audit'],report)
        self.assertEqual(self.server.protection()['write_guard'],'off')

    async def test_legacy_checkbox_uses_plan_and_preflights(self):
        self.eng.checkbox = AsyncMock(return_value={'count':1,'checked':True})
        line = 'checkbox {"row":"a","column":"b","checked":true}'
        with self.assertRaises(ValueError):
            await self.server.call('batch',{'script':line+'\ncheckbox {}'})
        self.eng.checkbox.assert_not_awaited()
        text = await self.server.call('batch',{'script':line})
        self.assertIn('✓ checkbox',text)
        self.assertEqual(self.server.report()['metrics']['plans']['completed'],1)

    async def test_preflight_all_stages(self):
        edit = {'dialog':{'action':'edit','title':'form'},'cells':[{'row':'a','column':'b','checked':True}],
                'save':'save','close':'close','response':{'path_exact':'/value','method':'PUT','status':200}}
        stages = [{'name':'first','actions':[{'click':'first'}]},{'name':'change','matrix_edit':edit}]
        with self.assertRaises(ValueError):
            await run_flow(self.eng,stages)
        edit['cells'] *= 2
        with self.assertRaises(ValueError):
            await run_flow(self.eng,stages,True)
        self.eng.click.assert_not_awaited()

    async def test_correction_does_not_hide_new_error(self):
        live = self.eng.live
        live.update({'errors':['required']})
        def correct(*args,**kwargs):
            live.emit('validation_error',text='required')
            asyncio.get_running_loop().call_later(.03,live.update,{'errors':[]})
            return {'matched':True}
        self.eng.fill = AsyncMock(side_effect=correct)
        result = await execute_until(self.eng,[{'fill':{'field':'x'}},{'click':'continue'}])
        self.assertEqual(result['status'],'completed',result)
        live.update({'errors':['required']})
        self.eng.fill.side_effect=lambda *a,**kw:live.emit('validation_error',text='invalid')
        result = await execute_until(self.eng,[{'fill':{'field':'x'}},{'click':'continue'}])
        self.assertEqual(result['reason'],'validation_error')
        self.eng.click.assert_awaited_once()

    async def test_nested_escape_only_known_parent(self):
        for parent,reason in [(1,None),(3,'unexpected_dialog')]:
            live = self.eng.live
            live.update({'layer':'child','layer_stack':[1,2]})
            self.eng.press = AsyncMock(side_effect=lambda key:live.update({'layer':'parent','layer_stack':[parent]}))
            result = await execute_until(self.eng,[{'press':'Escape'}])
            self.assertEqual(result['reason'],reason)

    async def test_explicit_managed_restart_never_replays(self):
        managed = ManagedChrome('https://example.test')
        managed.process = Mock()
        managed.process.poll.return_value = 1
        srv = Server(managed.open)
        srv.engine = self.eng
        with patch.object(srv,'eng',new=AsyncMock(return_value=self.eng)):
            info = json.loads(await srv.call('browser_reconnect',{}))
        self.assertTrue(info['session_reset'])
        self.assertIsNone(managed.process)
        self.eng.click.assert_not_awaited()

    def test_dsh_preflight_and_foreign_clients(self):
        overlay, config = headless_overlay('/work','https://example.test')
        entries = overlay[-1]['insert']
        check_profile(yaml.safe_dump(entries),config)
        for extra in [{'id':'tool-bash'},{'name':'@deepseek-ai/dsh-cua'},entries[0]]:
            with self.assertRaises(ValueError):
                check_profile(yaml.safe_dump([*entries,extra]),config)

    def test_manual_reports_and_turn(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t)/'report.md'
            f.write_text('| BUG-01 | 中 | 缺陷一 | 证据 |\n| BUG-02 缺陷二 | 仍然存在 |',encoding='utf-8')
            report = regression_check(t,'site','test',['BUG-01'],[f.name])
            self.assertEqual(report['manual_missing'],['BUG-02'])
            self.assertEqual([m['title'] for m in report['manual_review']],['缺陷一','缺陷二'])
            entries = [{'turn':n,'callId':str(n),'name':'bash','arguments':{}} for n in (1,2,2)]
            f.write_text(json.dumps(entries))
            report = audit(f,2)
            self.assertEqual(report['total'],1)
            self.assertEqual(report['findings'][0]['index'],2)
