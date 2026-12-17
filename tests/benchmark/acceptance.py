"""用临时无头浏览器验证验收授权、请求核对、清理、矩阵及失焦校验。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread

import yaml


PAGE = '''<!doctype html><meta charset=utf-8><title>Acceptance</title>
<button id=edit onclick="cell.checked=result.textContent==='new';document.querySelector('dialog').showModal()">编辑</button>
<button onclick="writeValue('new')">保存</button><button onclick="writeValue('original')">恢复</button>
<button onclick="writeValue('duplicate')">重复</button><p id=result>original</p>
<dialog><h2>编辑设置</h2><div class="el-form-item"><label for=note>修改原因</label>
<input type=text id=note maxlength=200 value="测试前"><div class="el-form-item__error" id=err></div></div>
<table aria-label="采购"><thead><tr><th>项目</th><th>必填<input type=checkbox id=all></th></tr></thead>
<tbody><tr><td>交货方式</td><td><input type=checkbox id=cell></td></tr></tbody></table>
<button onclick="writeValue(cell.checked?'new':'original').then(()=>this.parentNode.close())">提交设置</button>
<button onclick="this.parentNode.close()">关闭</button></dialog>
<script>
all.onchange=()=>cell.checked=all.checked;
note.onblur=()=>err.textContent=note.value.trim()?'':'请输入修改原因';
async function writeValue(value){
  try {
    let response=await fetch('/value',{method:'PUT',body:value});
    const data=await response.json();
    if(response.status===409){const m=document.createElement('div');m.className='el-message--error';
      m.textContent='已有设置';document.body.append(m);setTimeout(()=>m.remove(),250);return;}
    result.textContent=data.value;
  } catch(e) {}
}</script>'''


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type','text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(PAGE.encode())

    def do_PUT(self):
        value = self.rfile.read(int(self.headers['content-length'])).decode()
        self.server.writes.append(value)
        if value != 'duplicate':
            self.server.value = value
        self.send_response(409 if value=='duplicate' else 200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(json.dumps({'value':self.server.value}).encode())


def run():
    cli = Path(__file__).resolve().parents[2]/'aitest'
    with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(('127.0.0.1',0),Site) as server:
        server.writes, server.value = [], 'original'
        Thread(target=server.serve_forever,daemon=True).start()
        origin = f'http://127.0.0.1:{server.server_port}'
        box = Path(folder)/'box'
        subprocess.run([cli,'blackbox-init',box,'--url',origin],check=True)
        (box/'requirements/prd.md').write_text('修改后应恢复。',encoding='utf-8')
        rule = {'method':'PUT','url':origin + '/value'}
        def change(button, value):
            return {'writes':[rule],'stages':[{'name':'操作','actions':[
                {'click':button,'wait_for':{'response':{'method':'PUT','path_exact':'/value','status':200}},
                 'expect':{'text':value}}]}]}
        case = {'source':'requirements/prd.md','expected':'更新并恢复','authorized':True,
                'test':change('保存','new'),'cleanup':change('恢复','original')}
        rejection = {'action':'重复','response':{'method':'PUT','path_exact':'/value','status':409},
                     'error':'已有设置','unchanged':{'text':'original'}}
        duplicate = {**case,'test':{'writes':[rule],'stages':[{'name':'拒绝','actions':[{'expect_rejection':rejection}]}]},
                     'cleanup':{'stages':[{'name':'回查','actions':[{'check':{'text':'original'}}]}]}}
        checked = {'group':'采购','row':'交货方式','column':'必填','checked':True}
        def matrix(value):
            edit = {'dialog':{'action':'编辑','title':'编辑设置'},'cells':[{**checked,'checked':value}],
                    'fill':{'修改原因':'修改' if value else '恢复'},'save':'提交设置','close':'关闭',
                    'response':{'method':'PUT','path_exact':'/value','status':200}}
            return {'writes':[rule],'stages':[{'name':'设置','matrix_edit':edit}]}
        config = {'origin':origin,'cases':{'update':case,'duplicate':duplicate,
                  'BUG-01':{**case,'test':matrix(True),'cleanup':matrix(False)}}}
        (box/'regression/previous.md').write_text('| BUG-01 | 高 | 交货方式 |',encoding='utf-8')
        (box/'acceptance.yaml').write_text(yaml.safe_dump(config,allow_unicode=True),encoding='utf-8')
        mcp = yaml.safe_load((box/'dsh-blackbox.yml').read_text())[-1]['insert'][0]['config']
        p = subprocess.Popen([cli,*mcp['args'],'--headless'],cwd=box,env={**os.environ,'AITEST_ENDPOINT':'','AITEST_HOME':folder,'AITEST_HEADLESS_PROFILE':''},
                             text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE)
        count=0
        def call(tool, error=False, **args):
            nonlocal count
            count+=1
            p.stdin.write(json.dumps({'jsonrpc':'2.0','id':count,'method':'tools/call',
                                      'params':{'name':tool,'arguments':args}})+'\n')
            p.stdin.flush()
            reply=json.loads(p.stdout.readline())['result']
            assert bool(reply.get('isError'))==error,reply
            if tool=='live_frame' and not error:
                return json.loads(reply['content'][-1]['text'])
            return None if error else json.loads(reply['content'][0]['text'])
        try:
            call('acceptance_run',error=True,case_id='update')
            assert call('browser_status')['write_guard']=='off' and not server.writes
            call('blackbox_files',action='read',path='requirements/prd.md')
            update = call('acceptance_run',case_id='update')
            assert update['status']=='passed' and not update['residual'],update
            assert server.writes == ['new','original'] and server.value=='original'
            call('acceptance_run',error=True,case_id='update')
            rejected = call('acceptance_run',case_id='duplicate')
            assert rejected['test']['ok'],rejected
            assert server.value=='original'
            assert server.writes == ['new','original','duplicate']
            for _ in range(8):
                if not call('live_state',full=True)['state']['errors']:
                    break
                call('live_state',full=True,wait_ms=100)
            assert call('live_frame',selector='#edit',scale=3)['scale']==3
            assert call('live_frame',selector='button')['reason']=='choose_element'
            edited = call('acceptance_run',case_id='BUG-01')
            assert edited['status']=='passed' and not edited['residual'],edited
            assert server.value=='original' and server.writes[3:]==['new','original']
            result = call('run_flow',stages=[{'name':'打开','actions':[{'open_dialog':{'action':'编辑','title':'编辑设置'}}]},
                          {'name':'矩阵','actions':[{'checkbox':{**checked,'row':'全选'},'expect':{'checkbox':checked}},
                             {'checkbox':{**checked,'checked':False}},{'query_ui':{'include':['matrix']}}]}])
            assert result['status']=='completed',result
            assert len(result['stages'][1]['observations'][0]['ui']['matrix'])==2
            fields=call('field_validation',field='修改原因',validation_trigger='blur',settle_ms=80,cases=[
                {'value':'','expect':'required'},{'length':200,'expect':'valid'},{'length':201,'expect':'truncated'},
                {'value':'合法原因','expect':'valid'}])
            assert fields['passed']==4 and fields['restore']=='verified',fields
            image=call('save_evidence',case_id='BUG-01')
            assert (box/image['saved']).is_file()
            report=call('quality_report')
            assert report['acceptance']['blocked_writes']==0 and report['acceptance']['passed']==3,report
            assert report['acceptance']['cases']['BUG-01']['evidence']==[image['saved']]
            assert report['acceptance']['regression']['manual_review'][0]['ref']=='BUG-01'
            assert report['write_audit']['outcomes']=={'http_success':4,'http_other':1},report['write_audit']
            print('PASS: passive audit, matched, restored, 409, matrix, blur, PNG, report',server.writes)
        finally:
            p.stdin.close()
            p.wait(timeout=10)
            server.shutdown()
        saved=json.loads((box/'reports'/report['file']).read_text())
        assert saved['metrics']['calls']['quality_report']==1


if __name__=='__main__':
    run()
