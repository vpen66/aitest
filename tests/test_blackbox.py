import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aitestlib.blackbox import Workspace, init_workspace
from aitestlib.dsh_audit import audit
from aitestlib.engine import Engine
from aitestlib.field_cases import classify
from aitestlib.flow import run_flow
from aitestlib.mcpsrv import Server, ToolFailure
from aitestlib.mcp_policy import PolicyError


def browser(tab='tab1'):
    eng = Engine('http://127.0.0.1:9222', {'id':tab, 'url':'https://example.test/'})
    eng.conn = AsyncMock(closed=False)
    eng.live.update({'origin':'https://example.test','route':'/'})
    eng.live_sync = AsyncMock(return_value=eng.live.state)
    eng.ev = AsyncMock(return_value='https://example.test')
    eng.wait_idle = AsyncMock(return_value=True)
    eng.close = AsyncMock()
    eng.click = AsyncMock(return_value={})
    return eng


class ControlsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = init_workspace(Path(folder.name)/'work', 'https://example.test')
        self.workspace = Workspace(self.root)

    def test_input_and_report_paths(self):
        (self.root/'contracts/demo.md').write_text('requirements')
        (self.root/'contracts/secret.py').write_text('private')
        self.assertEqual(self.workspace.files(), ['contracts/demo.md'])
        self.assertEqual(self.workspace.files('read','contracts/demo.md')['content'],'requirements')
        for path in ['../outside.md', 'contracts/secret.py', '/tmp/data.md', 'reports/a.md', 'contracts/../secret.md']:
            with self.assertRaises(ValueError):
                self.workspace.files('read',path)
        self.workspace.files('write','reports/new.md','done')
        with self.assertRaises(FileExistsError):
            self.workspace.files('write','reports/new.md','overwritten')
        with self.assertRaises(ValueError):
            init_workspace(self.root, 'https://example.test')

    def test_links(self):
        try:
            (self.root/'requirements/link.md').symlink_to(self.root/'AGENTS.md')
        except OSError:
            self.skipTest('symlinks unavailable')
        with self.assertRaises(ValueError):
            self.workspace.files('read','requirements/link.md')

    async def test_allowlist_enforced_before_connection(self):
        opener = AsyncMock()
        server = Server(opener,workspace=self.workspace)
        for name in ('shot','run_scenario','batch','api','plan_tests','execute_plan','regression_check'):
            with self.assertRaises(PolicyError):
                await server.call(name,{})
        help_data = json.loads(await server.call('tool_help',{'name':'network'}))
        self.assertEqual(help_data['examples'][0]['view'],'schema')
        self.assertNotIn('batch',json.loads(await server.call('tool_help',{})))
        self.assertFalse(json.loads(await server.call('browser_status',{}))['connected'])
        opener.assert_not_awaited()

    async def test_cross_origin_block(self):
        eng = browser()
        eng.ev.return_value = 'https://other.test'
        server = Server(AsyncMock(return_value=eng),workspace=self.workspace)
        with self.assertRaises(PolicyError):
            await server.call('execute_until',{'actions':[{'click':'next'}]})
        eng.click.assert_not_called()

    async def test_same_origin_switch_preserves_lock(self):
        old, new = browser(), browser('tab2')
        srv = Server(AsyncMock(return_value=old))
        srv.engine = old
        target = {'id':'tab2','type':'page','url':'https://example.test/a?auth=sensitive',
                  'webSocketDebuggerUrl':'ws://127.0.0.1:9222/devtools/page/tab2'}
        with patch('aitestlib.session_tools.list_targets', return_value=[target,{**target,'id':'tab3','url':'https://other.test'}]), \
             patch('aitestlib.session_tools._connect',AsyncMock(return_value=new)):
            listed = await srv.call('browser_targets',{})
            for token in ('sensitive','ws://','tab3'):
                self.assertNotIn(token,listed)
            with self.assertRaises(ValueError):
                await srv.call('browser_attach',{'target_id':'tab3'})
            async with srv.page_lock:
                with self.assertRaises(ValueError):
                    await srv.call('browser_attach',{'target_id':'tab2'})
            await srv.call('browser_attach',{'target_id':'tab2'})
            self.assertIs(srv.engine,new)
            old.close.assert_awaited_once()

    def test_schema_hides_values(self):
        eng = browser()
        eng.requests.append({'id':'one','resource_type':'Fetch','method':'GET','url':'https://example.test/data',
                             'finished':True,'status':200,'resp':'{"rows":[{"name":"example-value"}],"token":{"nested":"hidden"}}'})
        result = eng.network(path='/data',view='schema')
        self.assertEqual(result['schema']['$.rows.0.name'],'string')
        self.assertEqual(result['schema']['$.token'],'sensitive')
        self.assertNotIn('nested', str(result))
        self.assertNotIn('example-value', str(result))
        self.assertIn('schema',eng.network(path='/data',fields=['unknown'])['hint'])
        with self.assertRaises(ValueError):
            eng.network(path='/data',fields=['rows'],view='schema')

    def test_limit_takes_priority_if_proven(self):
        state = {'value':'A'*30, 'invalid':False, 'maxLength':30}
        self.assertEqual(classify('A'*31,'A'*30,state),'truncated')
        self.assertEqual(classify('A'*31,'A'*30,{**state,'maxLength':-1}),'unchanged')

    async def test_preflight_and_pause(self):
        eng = browser()
        eng.state = AsyncMock(return_value={'route':'/'})
        step = {'name':'open','actions':[{'click':'查看','expect':{'route':'/'}}]}
        with self.assertRaises(ValueError):
            await run_flow(eng,[step,{'name':'invalid','actions':[{'js':'1'}]}])
        eng.click.assert_not_awaited()
        result = await run_flow(eng,[{**step,'evidence':{'path':'/orders','view':'schema'}},step])
        self.assertEqual(result['remaining_stages'],1)
        self.assertEqual(result['status'],'paused')
        eng.click.assert_awaited_once()

    def test_offline_audit_deduplicates_and_omits_content(self):
        file = self.root/'audit.jsonl'
        cmd = {'callId':'a','name':'bash','arguments':json.dumps({'command':'node Runtime.evaluate private123'})}
        read = {'callId':'b','name':'read','arguments':{'file_path':'src/demo.java'}}
        file.write_text(json.dumps([cmd,cmd,read])+'\n')
        result = audit(file)
        self.assertEqual(result['total'],2)
        self.assertEqual(result['risks']['external_cdp'],1)
        self.assertEqual(result['risks']['source_path'],1)
        self.assertNotIn('private123',str(result))
        self.assertNotIn('demo.java',str(result))
