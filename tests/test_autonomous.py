import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock

from aitestlib.blackbox import Workspace, init_workspace
from aitestlib.engine import Engine
from aitestlib.executor import execute_until, prepare
from aitestlib.exploration import Exploration, readback, table_diff
from aitestlib.observations import observe
from aitestlib.query_ui import query_options
from aitestlib.vision import Vision


class AutonomousTests(unittest.IsolatedAsyncioTestCase):
    def test_preflight_bad_actions_before_click(self):
        for action in [{'tree_check':{'path':[],'checked':True}},
                       {'tree_check':{'path':['all'],'checked':'mixed'}},
                       {'drag':{'from':'A','to':'B'}},
                       {'click':'edit','wait_for':{'layer':None}},
                       {'check':{'table':{'order':['A','A']}}}]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                prepare([{'click':'once'},action],True)
        self.assertEqual(prepare([{'click':'edit','wait_for':{'layer_open':True}}],False)[0][2]['wait_for'],{'layer':True})
        self.assertEqual(prepare([{'goto':'#/roles'}],False)[0][2]['wait_for'],{'route':'#/roles'})
        self.assertEqual(query_options(include='tree',limit=80)['limit'],50)

    async def test_drag_release_on_failure(self):
        eng = Engine('',{})
        eng.ensure = AsyncMock()
        eng._mouse = AsyncMock()
        eng.locate = AsyncMock(side_effect=[{'x':x,'y':4} for x in (1,10,1,10)])
        eng.conn = Mock()
        eng.conn.call = AsyncMock(side_effect=[{},RuntimeError('failure'),{}])
        with self.assertRaises(RuntimeError):
            await eng.drag({'text':'a'},{'text':'b'})
        self.assertEqual([c.args[1]['type'] for c in eng.conn.call.await_args_list],
                         ['mousePressed','mouseMoved','mouseReleased'])

    async def test_ambiguous_tree_does_not_click(self):
        eng = Engine('',{})
        eng.ensure = AsyncMock()
        eng.live_sync = AsyncMock(return_value={})
        eng.ev = AsyncMock(return_value={'count':2,'candidates':[['A','All'],['B','All']]})
        eng._mouse = AsyncMock()
        result = await execute_until(eng,[{'tree_check':{'path':['All'],'checked':True}}])
        self.assertEqual(result['reason'],'tree_mismatch')
        self.assertEqual(len(result['detail']['candidates']),2)
        eng._mouse.assert_not_awaited()

    async def test_order_requires_a_unique_match_per_row(self):
        eng = Engine('',{})
        spec = {'table':{'order':['A','B']}}
        for rows,ok in [([['A'],['B']],True),([['B'],['A']],False),([['A','B']],False),([['A'],['A'],['B']],False)]:
            eng.table = AsyncMock(return_value={'count':1,'matched':len(rows),'rows':rows,'rowCount':len(rows)})
            _,errors = await observe(eng,spec,0)
            self.assertEqual(not errors,ok)

    def test_free_evidence_does_not_upgrade_observations(self):
        archive = Exploration()
        for data in [{'status':'completed'}, {'status':'paused','reason':'expect'},
                     {'status':'completed','completed':1,'checks':[{'ok':True,'step':1}]}]:
            archive.record('execute_until','case-a',data)
        archive.record('field_validation',None,{'status':'review','cases':[{'index':1,'expect':'truncated',
            'classification':'unchanged','ok':False,'error':'private text'}]})
        result = archive.summary()
        self.assertEqual(result['outcomes'],dict(observed=1,paused=1,verified=1,review=1))
        self.assertIn('case-a',result['needs_review'])
        self.assertNotIn('private text',json.dumps(result))

    def test_early_assertion_cannot_prove_a_later_submit(self):
        archive = Exploration()
        data = {'status':'completed','completed':2,'writes':1,'checks':[{'ok':True,'step':1}]}
        archive.record('execute_until','submit',data)
        self.assertEqual(data['verification'],'observed')

    def test_only_read_own_unmodified_reports(self):
        with tempfile.TemporaryDirectory() as t:
            box = Workspace(init_workspace(Path(t)/'box'))
            path = 'reports/own.md'
            box.files('write',path,'from session')
            self.assertEqual(box.files('read',path)['content'],'from session')
            with self.assertRaises(ValueError):
                Workspace(box.root).files('read',path)
            (box.root/path).write_text('external')
            with self.assertRaises(ValueError):
                box.files('read',path)

    async def test_submit_recovery_read_only_no_data_in_archive(self):
        eng = Engine('',{})
        eng.requests.append({'method':'PUT','url':'https://example.test/update?secret=value',
                             'id':'a','status':409,'finished':True,'resource_type':'Fetch'})
        eng.click = AsyncMock()
        result = await readback(eng,0,None,{'status':'paused','completed':1,'reason':'network_error'})
        self.assertEqual(result['requests'][0]['status'],409)
        self.assertIn('first',result['recovery'])
        self.assertNotIn('secret',str(result))
        eng.click.assert_not_called()
        changes = table_diff({'rowCount':1,'rows':[['name','private']]},{'rowCount':2,'rows':[['name','updated'],['name2']]})
        self.assertEqual(changes['changed_positions'],[{'row':1,'columns':[2]}])
        self.assertNotIn('private',str(changes))

    async def test_focus_waits_for_visible_target_only(self):
        eng = Engine('',{})
        eng.ev = AsyncMock(side_effect=[None,{'x':1,'y':2,'width':60,'height':20}])
        eng.wait_change = AsyncMock()
        eng.conn = Mock(call=AsyncMock(return_value={'data':'image'}))
        self.assertEqual(await Vision(eng.live).focus(eng,'img',wait_ms=1000),'image')
        eng.wait_change.assert_awaited_once()
        eng.conn.call.assert_awaited_once()

    def test_read_response_by_request_id_and_array_path(self):
        eng = Engine('',{})
        eng.requests.append({'method':'POST','url':'https://example.test/gateway','id':'post','status':201,
                             'finished':True,'resource_type':'Fetch','resp':'{"rows":[{"id":7}]}'} )
        result = eng.network(request_id='post',fields=['rows[0].id'])
        self.assertEqual(result['fields']['rows.0.id']['value'],7)
        self.assertEqual(eng.network(request_id='other',view='schema')['state'],'not_captured')
        self.assertEqual(eng.network(request_id='post',view='fields')['state'],'ready')
