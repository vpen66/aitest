import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import yaml

from aitestlib.acceptance import Acceptance, plan_catalog
from aitestlib.blackbox import Workspace, init_workspace, target_origin
from aitestlib.dynamic_session import DynamicSession
from aitestlib.mcp_policy import PolicyError
from aitestlib.mcpsrv import Server, ToolFailure


class DynamicTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = init_workspace(Path(folder.name)/'box')
        self.workspace = Workspace(self.root)

    async def test_no_address_does_not_touch_chrome(self):
        session = DynamicSession(self.workspace)
        config = yaml.safe_load((self.root/'dsh-blackbox.yml').read_text())[-1]['insert'][0]['config']
        self.assertEqual(config['args'],['mcp-serve','--blackbox-root',str(self.root)])
        self.assertIn('browser_open',json.loads(await session.call('tool_help',{})))
        with patch('aitestlib.dynamic_session.ManagedChrome') as chrome:
            for name in ['quality_report','browser_status','metrics']:
                result = json.loads(await session.call(name,{}))
                self.assertEqual(result['write_guard'],'off')
                self.assertEqual(result['next'],'browser_open')
            for name in ['live_state','browser_attach','browser_reconnect','batch','acceptance_run']:
                with self.assertRaises(PolicyError):
                    await session.call(name,{})
            with self.assertRaises(ValueError):
                await session.call('browser_open',{'url':'https://example.test','allow_writes':True})
            chrome.assert_not_called()
        self.assertFalse(list((self.root/'reports').iterdir()))

    def test_default_workspace_follows_project_directory(self):
        with tempfile.TemporaryDirectory() as project:
            with patch('aitestlib.blackbox.os.getcwd',return_value=project):
                workspace = Workspace.default()
            self.assertEqual(workspace.root,Path(project).resolve()/'.aitest/blackbox')
            self.assertTrue(workspace.dynamic)

    def test_project_override_is_explicit_and_local(self):
        with tempfile.TemporaryDirectory() as project, tempfile.TemporaryDirectory() as other:
            with patch.dict('os.environ',{'AITEST_PROJECT':project},clear=False), \
                    patch('aitestlib.blackbox.os.getcwd',return_value=other):
                workspace = Workspace.default()
            self.assertEqual(workspace.root,Path(project).resolve()/'.aitest/blackbox')
            self.assertFalse((Path(other)/'.aitest').exists())

    def test_dsh_session_project_is_used_when_stdio_cwd_is_profile(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as project:
            dsh_home = Path(home)/'.dsh'
            profile = dsh_home/'profiles'/'desktop'
            sessions = dsh_home/'storages'/'session_projcache'/'sessions'
            profile.mkdir(parents=True)
            sessions.mkdir(parents=True)
            session = sessions/'session-current.json'
            session.write_text(json.dumps({'record': {'identity': {'cwd': project}}}), encoding='utf-8')
            with patch.dict('os.environ',{'HOME':home,'DSH_HOME':str(dsh_home)},clear=False), \
                    patch('aitestlib.blackbox.Path.home',return_value=Path(home)), \
                    patch('aitestlib.blackbox.os.getcwd',return_value=str(profile)):
                workspace = Workspace.default()
            self.assertEqual(workspace.root,Path(project).resolve()/'.aitest/blackbox')

    def test_dsh_cache_is_ignored_outside_profile_cwd(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as project, \
                tempfile.TemporaryDirectory() as current:
            dsh_home = Path(home)/'.dsh'
            sessions = dsh_home/'storages'/'session_projcache'/'sessions'
            sessions.mkdir(parents=True)
            (sessions/'session-other.json').write_text(
                json.dumps({'record': {'identity': {'cwd': project}}}), encoding='utf-8')
            with patch('aitestlib.blackbox.Path.home',return_value=Path(home)), \
                    patch('aitestlib.blackbox.os.getcwd',return_value=current):
                workspace = Workspace.default()
            self.assertEqual(workspace.root,Path(current).resolve()/'.aitest/blackbox')

    def test_ambiguous_dsh_sessions_fall_back_to_profile_cwd(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as first, \
                tempfile.TemporaryDirectory() as second:
            dsh_home = Path(home)/'.dsh'
            profile = dsh_home/'profiles'/'desktop'
            sessions = dsh_home/'storages'/'session_projcache'/'sessions'
            profile.mkdir(parents=True)
            sessions.mkdir(parents=True)
            (sessions/'session-first.json').write_text(
                json.dumps({'record': {'identity': {'cwd': first}}}), encoding='utf-8')
            (sessions/'session-second.json').write_text(
                json.dumps({'record': {'identity': {'cwd': second}}}), encoding='utf-8')
            timestamp = 1_700_000_000
            os.utime(sessions/'session-first.json',(timestamp,timestamp))
            os.utime(sessions/'session-second.json',(timestamp,timestamp))
            with patch.dict('os.environ',{'HOME':home,'DSH_HOME':str(dsh_home)},clear=False), \
                    patch('aitestlib.blackbox.Path.home',return_value=Path(home)), \
                    patch('aitestlib.blackbox.os.getcwd',return_value=str(profile)):
                workspace = Workspace.default()
            self.assertEqual(workspace.root,profile.resolve()/'.aitest/blackbox')

    def test_reject_non_web_or_ambiguous_urls(self):
        for url in [None,'','//example.test','file:///tmp/a','javascript:alert(1)',
                    'https://a:b@example.test','http://bad:99999','https://foo\\@bar','http://a\nb','https://%65xample.test']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                target_origin(url)
        self.assertEqual(target_origin('https://Example.test:443/x?y=2#/a'),'https://example.test')

    async def test_locked_workspace_cannot_switch(self):
        fixed = Workspace(init_workspace(self.root.parent/'locked','https://one.test/path'))
        server = Server(AsyncMock(),workspace=fixed)
        self.assertNotIn('browser_open',json.loads(await server.call('tool_help',{})))
        with self.assertRaises(PolicyError):
            await server.call('browser_open',{'url':'https://two.test'})
        with self.assertRaises(ValueError):
            fixed.bind('https://two.test')

    async def test_plans_isolated_and_pinned(self):
        (self.root/'requirements/a.md').write_text('test')
        case = {'source':'requirements/a.md','expected':'ok','test':{'stages':[
            {'name':'read','actions':[{'check':{'text':'ok'}}]}]}}
        plan = {'origin':'https://one.test','cases':{'first':case}}
        first = self.root/'plans/one.yaml'
        first.write_text(yaml.safe_dump(plan))
        session = DynamicSession(self.workspace)
        self.assertEqual(list(session.plans),['https://one.test'])
        self.assertFalse(Acceptance(self.workspace.bind('https://two.test')).plan)
        first.write_text(yaml.safe_dump(plan)+'\n')
        with self.assertRaises(PolicyError):
            await session.call('browser_open',{'url':'https://one.test'})
        (self.root/'acceptance.yaml').write_text(yaml.safe_dump(plan))
        with self.assertRaisesRegex(ValueError,'只能有一份'):
            plan_catalog(self.workspace)

    async def test_switch_exclusive_and_failure_closes_browser(self):
        session = DynamicSession(self.workspace)
        session.active = 1
        with self.assertRaises(ToolFailure):
            await session.call('browser_open',{'url':'https://one.test'})
        session.active = 0
        with patch('aitestlib.dynamic_session.ManagedChrome') as chrome:
            chrome.return_value.open = AsyncMock(side_effect=RuntimeError('offline'))
            chrome.return_value.close = AsyncMock()
            with self.assertRaisesRegex(RuntimeError,'offline'):
                await session.call('browser_open',{'url':'https://one.test'})
            chrome.return_value.close.assert_awaited_once()
            self.assertIs(session.current,session.idle)
