import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aitestlib.cdp import CDPUnavailable
from aitestlib.data_ledger import DataLedger
from aitestlib.engine import Engine
from aitestlib.executor import prepare
from aitestlib.field_cases import classify
from aitestlib.history import startup_review
from aitestlib.mcp_policy import Policy, PolicyError
from aitestlib.mcpsrv import Server, ToolFailure
from aitestlib.paths import Site, save_config


class PolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_rejects_whole_script_before_browser(self):
        opener = AsyncMock()
        server = Server(opener)
        with self.assertRaisesRegex(PolicyError,'network.fields'):
            await server.call('batch', {'script':'click 提交\n js 1', 'allow_js':True})
        opener.assert_not_awaited()
        stats = json.loads(await server.call('metrics', {}))
        self.assertEqual(stats['policy']['blocked'], 1)
        self.assertFalse(stats['policy']['raw_js'])

    async def test_modes(self):
        with self.assertRaises(ValueError):
            Policy('strict', True)
        for policy in [Policy('standard', True), Policy('debug')]:
            policy.guard('batch', {'script':'js 1'})
        strict = Policy('strict')
        strict.guard('batch', {'script':'click 查询\nexpect text 订单'})
        for cmd in ('files case.yaml','js 1','wait 1','requests full','api PUT /orders'):
            with self.assertRaises(PolicyError):
                strict.guard('batch', {'script':cmd})
        with self.assertRaises(PolicyError):
            strict.guard('api', {'method':'POST'})

    async def test_scenario_and_files_preflight(self):
        browser = Engine('', {})
        browser.conn = AsyncMock(closed=False)
        browser.click = AsyncMock()
        server = Server(AsyncMock(return_value=browser))
        for data in [{'steps':[{'click':'保存'},{'js':'1'}]},
                     {'steps':[{'click':'保存','rollback':[{'js':'1'}]}]},
                     {'steps':[{'click':'保存'}],'cleanup':[{'js':'1'}]}]:
            with self.assertRaises(PolicyError):
                await server.call('run_scenario', {'scenario':data})
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder,'case.yaml')
            file.write_text('steps:\n  - js: 1\n')
            with self.assertRaises(PolicyError):
                await server.call('batch', {'script':f'click 保存\nfiles {file}'})
        browser.click.assert_not_awaited()

    async def test_cooldown_after_endpoint_failure(self):
        opener = AsyncMock(side_effect=CDPUnavailable('no endpoint'))
        server = Server(opener)
        with patch('aitestlib.mcpsrv.ATTACH_DELAYS',(0,)):
            with self.assertRaises(CDPUnavailable):
                await server.call('live_state', {})
            with self.assertRaisesRegex(ToolFailure,'冷却'):
                await server.call('live_state', {})
        opener.assert_awaited_once()

    async def test_normalize_response_error_and_hash_navigation(self):
        spec = {'method':'PUT','status':400,'error':'金额错误'}
        step = prepare([{'click':'校验','wait_for':{'response':spec}}], False)[0][2]
        self.assertEqual(step['wait_for']['error'], '金额错误')
        self.assertNotIn('error',step['wait_for']['response'])
        self.assertIn('error',spec)
        with self.assertRaises(ValueError):
            prepare([{'goto':'https://example.test','wait_for':{'route':'/'}}], False)
        self.assertEqual(prepare([{'goto':'#/home','wait_for':{'route':'home'}}], False)[0][0], 'goto')


class ReadbackTests(unittest.TestCase):
    def setUp(self):
        self.eng = Engine('', {})
        self.eng.requests.append({'id':'r1','resource_type':'Fetch','url':'https://example.test/data?private=value',
                                  'method':'GET','status':200,'finished':True,
                                  'resp':json.dumps({'rows':[{'id':1,'private_key':'sample','phone':'sensitive'}],
                                                     'authorization':{'value':'sensitive'},'null':None})})

    def test_scalar_only_and_redaction(self):
        result = self.eng.network(path='/data', fields=['rows.0.id','rows','rows.0.private_key','rows.0.phone',
                                                        'authorization.value','null','absent'])
        self.assertEqual(result['fields']['rows.0.id'], {'value':1})
        self.assertEqual(result['fields']['rows'], {'type':'array','length':1})
        self.assertEqual(result['fields']['null'], {'value':None})
        self.assertEqual(result['fields']['absent'], {'missing':True})
        self.assertNotIn('sensitive', str(result))
        self.assertNotIn('sample', str(result))
        self.assertNotIn('?private', str(result))

    def test_origin_ambiguity_and_unavailable(self):
        self.eng.requests.append({**self.eng.requests[0],'id':'r2','url':'https://other.test/data','resp_truncated':True})
        with self.assertRaises(ValueError):
            self.eng.network(path='/data', fields=['x'])
        self.assertEqual(self.eng.network(path='/data', request_id='r2', fields=['x'])['state'],'truncated')
        self.assertEqual(self.eng.network(path='/data', request_id='missing', fields=['x'])['state'],'not_captured')
        self.assertEqual(self.eng.network(path='/data', origin='https://example.test',fields=['x'])['state'],'ready')

    def test_classification(self):
        for entered, previous, actual, expected in [('abcd','','abc','truncated'), ('a','x','x','unchanged'),
                (' a ','','a','formatted'),('a','b','','rejected'),('12','','xy','transformed')]:
            self.assertEqual(classify(entered,previous,{'value':actual,'invalid':False}),expected)

    def test_bound_history(self):
        with tempfile.TemporaryDirectory() as folder:
            save_config(folder, {'sites':{'demo':{'origin':'https://example.test'}}})
            base = Path(folder,'.aitest/sites/demo/reports/one')
            base.mkdir(parents=True)
            (base/'quality.json').write_text(json.dumps({'site':'demo','feature':'orders','run_id':'1',
                'cases':[{'id':'amount','status':'failed'}]}))
            (base/'report.md').write_text('### D1 金额错误')
            review = startup_review('https://example.test', project=folder)
            self.assertEqual(review['unresolved'][0]['id'],'amount')
            self.assertEqual(review['manual_review'][0]['ref'],'D1')
            self.assertEqual(startup_review('https://other.test',project=folder), {})

    def test_ledger(self):
        with tempfile.TemporaryDirectory() as folder, patch('aitestlib.data_ledger.resolve',return_value=Site(None,Path(folder),'')):
            ledger = DataLedger()
            spec = {'alias':'sample','authorized':True,'recovery':'disable'}
            scenario = {'mutates':True, 'cleanup':[{'click':'停用'}], 'verify_cleanup':{'expect_json':{'enabled':False}}}
            with self.assertRaises(ValueError):
                ledger.begin({**spec,'authorized':False},scenario,{},None)
            handle = ledger.begin(spec,scenario,{},None)
            self.assertTrue(json.loads(handle[0].read_text())['residual'])
            entry = ledger.finish(handle,[{'action':'cleanup','ok':True,'cleanup_verified':True}])
            self.assertEqual(entry['status'],'verified')
            self.assertTrue(entry['residual'])
            handle = ledger.begin({**spec,'recovery':'restore'},scenario,{},None)
            self.assertEqual(ledger.finish(handle,[{'action':'cleanup','ok':False}])['status'],'pending_review')
