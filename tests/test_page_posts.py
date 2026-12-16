import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock

from aitestlib.acceptance import Acceptance
from aitestlib.blackbox import Workspace, init_workspace
from aitestlib.engine import Engine
from aitestlib.network_fields import sanitized_body
from aitestlib.session_modes import SessionModes


class PageRequests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Workspace(init_workspace(Path(temp.name)/'box'))
        self.eng = Engine('',{})
        self.eng.conn = AsyncMock()
        self.eng.acceptance = Acceptance(self.workspace.bind('https://example.test'))

    async def test_network_observer_never_stalls_for_a_fetch_decision(self):
        self.eng.conn.next_event.side_effect = [
            {'method':'Network.requestWillBeSent','params':{'requestId':'1','type':'XHR',
             'request':{'url':'https://api.example.test/shared','method':'POST','postData':'private-test-body'}}},
            {'method':'Network.responseReceived','params':{'requestId':'1','response':{'status':401}}},
            {'method':'Network.loadingFinished','params':{'requestId':'1'}}, OSError('closed')]
        self.eng.conn.call.return_value={'body':'{"access_token":"test-secret","ok":false}'}
        await self.eng._pump()
        if self.eng._body_tasks:
            import asyncio
            await asyncio.gather(*self.eng._body_tasks)
        self.assertNotIn('private-test-body',str(self.eng.requests))
        self.assertNotIn('test-secret',str(self.eng.requests))
        self.assertEqual(self.eng.network(method='POST')[0]['status'],401)
        self.assertEqual([call.args[0] for call in self.eng.conn.call.await_args_list],['Network.getResponseBody'])

    def test_sensitive_json_is_masked_without_url_assumptions(self):
        raw = {'data':[{'access_token':'secret','name':'demo','password':'private'}]}
        body = json.loads(sanitized_body(json.dumps(raw)))
        self.assertEqual(body['data'],[{'access_token':None,'name':'demo','password':None}])
        self.assertEqual(sanitized_body('not json'),'<unavailable>')

    async def test_default_blackbox_reports_audit(self):
        server = SessionModes(self.workspace,AsyncMock())
        status = json.loads(await server.call('browser_status',{}))
        self.assertTrue(status['blackbox'])
        self.assertEqual((status['network_policy'],status['write_guard']),('audit','off'))
        with self.assertRaises(ValueError):
            await server.call('browser_open',{'url':'https://example.test','network_policy':'off'})
        await server.close()
