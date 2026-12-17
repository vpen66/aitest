import asyncio
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aitestlib.blackbox import Workspace
from aitestlib.mcp_policy import PolicyError
from aitestlib.mcpsrv import TOOLS, ToolFailure
from aitestlib.session_modes import SessionModes


class ModeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        home = patch('aitestlib.cli_session.HOME',str(self.home))
        home.start()
        self.addCleanup(home.stop)
        project = patch.dict('os.environ',{'AITEST_PROJECT':str(self.home)},clear=False)
        project.start()
        self.addCleanup(project.stop)
        self.workspace = Workspace.default()
        self.opener = AsyncMock()
        self.sessions = SessionModes(self.workspace,self.opener)
        self.addAsyncCleanup(self.sessions.close)

    async def ordinary(self):
        data = json.loads(await self.sessions.call('test_mode',{'mode':'standard'}))
        self.assertEqual(data['write_guard'],'off')
        return {'standard_session':data['standard_session']}

    async def test_default_and_explicit_sessions_do_not_leak(self):
        names = {t['name'] for t in self.sessions.tools}
        self.assertTrue({'browser_open','test_mode','standard_call'} <= names)
        self.assertFalse({'act','batch','api'} & names)
        self.assertTrue(all('standard_session' not in str(t) for t in TOOLS))
        a,b = await self.ordinary(),await self.ordinary()
        self.assertNotEqual(a,b)
        for params,mode in [({},'blackbox'),(a,'standard'),(b,'standard')]:
            status = json.loads(await self.sessions.call('browser_status',params))
            self.assertEqual(status['mode'],mode)
            self.assertNotIn(a['standard_session'],str(status))
        await self.sessions.call('test_mode',{'mode':'blackbox',**a})
        with self.assertRaises(PolicyError):
            await self.sessions.call('live_state',a)
        self.assertEqual(json.loads(await self.sessions.call('test_mode',b))['mode'],'standard')
        self.opener.assert_not_awaited()

    async def test_no_escalation_via_invalid_arguments(self):
        for tool,args in [('test_mode',{'mode':'debug'}),('test_mode',{'mode':'standard','allow_js':True}),
                          ('standard_call',{'tool':'batch','arguments':{'script':'js 1'}}),
                          ('browser_open',{'url':'https://example.test','mode':'standard'}),
                          ('browser_status',{'standard_session':None})]:
            with self.assertRaises(ValueError):
                await self.sessions.call(tool,args)
        self.assertFalse(self.sessions.standard)
        key = await self.ordinary()
        for tool in ['test_mode','acceptance_run','blackbox_files','standard_call','browser_open']:
            with self.assertRaises(ValueError):
                await self.sessions.call('standard_call',{**key,'tool':tool,'arguments':{}})
        with self.assertRaises(PolicyError):
            await self.sessions.call('standard_call',{**key,'tool':'batch','arguments':{'script':'js 1'}})
        self.opener.assert_not_awaited()

    async def test_busy_switch_and_revocation(self):
        key = await self.ordinary()
        busy = asyncio.Event()
        async def wait(*args):
            busy.set()
            await asyncio.Event().wait()
        with patch.object(self.sessions.lookup(key['standard_session']).server,'call',side_effect=wait):
            task = asyncio.create_task(self.sessions.call('live_state',key))
            await asyncio.wait_for(busy.wait(),1)
            with self.assertRaises(ToolFailure):
                await self.sessions.call('test_mode',{'mode':'blackbox',**key})
            self.sessions.cancel(task)
            with self.assertRaises(asyncio.CancelledError):
                await task
        await self.sessions.call('test_mode',{'mode':'blackbox',**key})
        self.assertFalse(self.sessions.standard)

    def test_default_workspace_preserves_documents(self):
        path = self.home/'.aitest/blackbox/requirements/check.md'
        path.write_text('spec')
        self.assertEqual(Workspace.default().root,self.workspace.root)
        self.assertEqual(path.read_text(),'spec')
        (self.workspace.root/'.aitest-blackbox.json').write_text('{"origin":"https://example.test"}')
        with self.assertRaises(ValueError):
            Workspace.default()

    def test_fresh_process_and_mode_locks(self):
        cli = Path(__file__).resolve().parents[1]/'aitest'
        def rpc(flags, name='browser_status', **args):
            env = {k:v for k,v in os.environ.items() if not k.startswith('AITEST_')}
            env['AITEST_HOME'] = str(self.home)
            if not flags:
                env.update(AITEST_ENDPOINT='http://127.0.0.1:1',AITEST_MCP_POLICY='debug',
                           AITEST_AUTO_START_URL='http://127.0.0.1:2')
            requests = [{'method':'tools/list','id':1},{'method':'tools/call','id':2,
                         'params':{'name':name,'arguments':args}}]
            proc = subprocess.run([cli,'mcp-serve',*flags],text=True,env=env,cwd=self.home,
                input=''.join(json.dumps({'jsonrpc':'2.0',**r})+'\n' for r in requests),
                capture_output=True,check=True,timeout=10)
            replies = {r['id']:r['result'] for r in map(json.loads,proc.stdout.splitlines())}
            return {t['name'] for t in replies[1]['tools']},replies[2]
        tools,selected = rpc([],'test_mode',mode='standard')
        self.assertIn('test_mode',tools)
        key = json.loads(selected['content'][0]['text'])['standard_session']
        self.assertTrue(rpc([],standard_session=key)[1]['isError'])
        self.assertEqual(json.loads(rpc([])[1]['content'][0]['text'])['mode'],'blackbox')
        for flags in [['--mode','blackbox'],['--blackbox-root',str(self.workspace.root)]]:
            tools, result = rpc(flags,'test_mode',mode='standard')
            self.assertFalse({'standard_call','test_mode','batch'} & tools)
            self.assertTrue(result['isError'])
        tools,status = rpc(['--mode','standard'])
        self.assertIn('batch',tools)
        self.assertFalse(json.loads(status['content'][0]['text'])['blackbox'])
