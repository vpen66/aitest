import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock

import yaml

from aitestlib.acceptance import Acceptance
from aitestlib.blackbox import Workspace, desktop_overlay, init_workspace
from aitestlib.engine import Engine
from aitestlib.executor import execute_until, prepare
from aitestlib.mcp_policy import PolicyError
from aitestlib.observations import check


def change(label):
    return {'writes':[{'method':'PUT', 'url':'https://example.test/item'}],
            'stages':[{'name':label,'actions':[{'click':label, 'expect':{'text':'已完成'}}]}]}


class AcceptanceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = init_workspace(Path(tmp.name)/'test', 'https://example.test')
        self.workspace = Workspace(self.root)
        self.source = 'requirements/spec.md'
        (self.root/self.source).write_text('需求内容', encoding='utf-8')
        self.case = {'source':self.source,'authorized':True,'expected':'更新成功',
                     'test':change('提交'),'cleanup':change('恢复')}

    def load(self):
        text = yaml.safe_dump({'origin':self.workspace.origin,'cases':{'one':self.case}})
        (self.root/'acceptance.yaml').write_text(text,encoding='utf-8')
        return Acceptance(self.workspace)

    async def test_unexpected_request_is_audited_without_running_unrelated_cleanup(self):
        gate = self.load()
        gate.note_read(self.source,0,self.workspace.files('read',self.source))
        eng = Engine('',{})
        eng.ev = AsyncMock(return_value=gate.origin)
        eng.live_sync = AsyncMock(return_value={})
        eng.wait_idle = AsyncMock(return_value=True)
        eng.dump = AsyncMock(return_value={'text':'已完成'})
        eng.click = AsyncMock(side_effect=lambda *a,**kw:eng.requests.append(
            {'method':'PUT','url':gate.origin+'/other','finished':True,'status':200}))
        row = await gate.run(eng,'one',None)
        self.assertEqual(row['test']['reason'],'write_mismatch')
        self.assertEqual(row['unverified_requests'],1)
        self.assertTrue(row['residual'])
        self.assertNotIn('cleanup',row)
        eng.click.assert_awaited_once()

    async def test_authorization_recovery_and_retain_preflight(self):
        self.case['authorized'] = False
        with self.assertRaises(ValueError):
            self.load()
        del self.case['authorized'], self.case['cleanup']
        self.assertIn('one',self.load().plan)
        self.case['retain'] = True
        with self.assertRaises(ValueError):
            self.load()
        self.case['retain_reason']='已批准留存'
        self.assertEqual(self.load().summary()['executed'],0)

    async def test_plan_without_write_declarations_does_not_infer_residual_from_post(self):
        del self.case['authorized'], self.case['cleanup'], self.case['test']['writes']
        gate = self.load()
        gate.note_read(self.source,0,self.workspace.files('read',self.source))
        eng = Engine('',{})
        eng.ev = AsyncMock(return_value=gate.origin)
        eng.live_sync = AsyncMock(return_value={})
        eng.wait_idle = AsyncMock(return_value=True)
        eng.dump = AsyncMock(return_value={'text':'已完成'})
        eng.click = AsyncMock(side_effect=lambda *a,**kw:eng.requests.append(
            {'method':'POST','url':gate.origin+'/gateway','finished':True,'status':200}))
        row = await gate.run(eng,'one',None)
        self.assertEqual(row['status'],'passed')
        self.assertEqual(row['writes'],1)
        self.assertIsNone(row['residual'])

    async def test_requirement_pages_and_pinned_content(self):
        (self.root/self.source).write_text('a'*13000)
        gate = self.load()
        gate.note_read(self.source,0,self.workspace.files('read',self.source))
        with self.assertRaisesRegex(PolicyError,'12000'):
            await gate.run(None,'one',None)
        gate.note_read(self.source,12000,self.workspace.files('read',self.source,offset=12000))
        (self.root/self.source).write_text('changed')
        with self.assertRaisesRegex(PolicyError,'需求已改变'):
            await gate.run(None,'one',None)

    async def test_cleanup_on_failure_and_no_repeat(self):
        gate = self.load()
        gate.note_read(self.source,0,self.workspace.files('read',self.source))
        async def execute(eng,phase,record):
            gate.sent += 1
            return {'ok':phase is gate.plan['one']['cleanup']}
        gate.phase = AsyncMock(side_effect=execute)
        row = await gate.run(None,'one',None)
        self.assertEqual(row['status'],'review')
        self.assertFalse(row['residual'])
        self.assertTrue(row['cleanup']['ok'])
        with self.assertRaises(PolicyError):
            await gate.run(None,'one',None)
        self.assertEqual(gate.phase.await_count,2)
        saved = json.loads((self.root/'reports'/gate.save()).read_text())
        self.assertEqual(saved['coverage_pct'],100)
        self.assertEqual(saved['passed'],0)

    async def test_cancel_attempts_cleanup(self):
        gate = self.load()
        gate.note_read(self.source,0,self.workspace.files('read',self.source))
        async def execute(eng,phase,record):
            if phase is gate.plan['one']['test']:
                gate.sent+=1
                raise asyncio.CancelledError()
            return {'ok':False}
        gate.phase = execute
        with self.assertRaises(asyncio.CancelledError):
            await gate.run(None,'one',None)
        self.assertTrue(gate.rows['one']['residual'])
        self.assertFalse(gate.rows['one']['cleanup']['ok'])

    async def test_timeout_during_cleanup_preserves_residual(self):
        gate = self.load()
        gate.note_read(self.source,0,self.workspace.files('read',self.source))
        async def execute(eng,phase,record):
            if phase is gate.plan['one']['test']:
                gate.sent += 1
                return {'ok':True}
            raise asyncio.TimeoutError()
        gate.phase = execute
        result = await gate.run(None,'one',None)
        self.assertEqual(result['status'],'review')
        self.assertEqual(result['cleanup']['reason'],'timeout')
        self.assertTrue(result['residual'])

    async def test_desktop_overlay_omits_secrets(self):
        file = self.root/'user.yml'
        file.write_text('- insert:\n  - {id: mcp-aitest, name: "@deepseek-ai/dsh-mcp-client"}\n  - {id: other, name: "@deepseek-ai/dsh-mcp-client", config: {secret: test-marker}}')
        overlay = desktop_overlay(file, {'serverName':'aitest'})
        disabled = {row['id'] for row in overlay if row.get('disabled')}
        self.assertTrue({'tool-fs','tool-bash','ui-cua','other'} <= disabled)
        self.assertEqual(overlay[-1]['id'],'mcp-aitest')
        self.assertNotIn('test-marker',str(overlay))


class ExecutionTest(unittest.IsolatedAsyncioTestCase):
    async def test_matrix_stops_on_ambiguous_cell(self):
        eng = Engine('', {})
        eng.live_sync = AsyncMock(return_value={})
        eng.checkbox = AsyncMock(return_value={'count':2})
        cell = {'row':'字段','column':'必填','checked':True}
        result = await execute_until(eng,[{'checkbox':[cell,cell]}])
        self.assertEqual(result['status'],'paused')
        self.assertEqual(result['planned'],2)
        eng.checkbox.assert_awaited_once()
        with self.assertRaises(ValueError):
            prepare([{'click':'确认'}, {'checkbox':[cell,{'checked':True}]}],False)

    async def test_rejection_stops_before_baseline_mismatch(self):
        eng = Engine('', {})
        eng.live_sync = AsyncMock(return_value={})
        eng.dump = AsyncMock(return_value={'table':{'rowCount':2}})
        eng.click = AsyncMock()
        step = {'expect_rejection':{'action':'提交','response':{'method':'POST','path_exact':'/test','status':409},
                                    'error':'重复','unchanged':{'rows':1}}}
        result = await execute_until(eng,[step],True)
        self.assertEqual(result['reason'],'baseline_mismatch')
        eng.click.assert_not_called()
        with self.assertRaises(ValueError):
            prepare([step],False)

    async def test_busy(self):
        self.assertEqual(check(None,{'busy':False},{'busy':False},0),[])
        self.assertTrue(check(None,{'busy':False},{},0))
