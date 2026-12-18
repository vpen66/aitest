"""可选 DSH 验证。模型端点与测试页均在本机，不读取桌面 profile 或使用真实 API 密钥。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import yaml


_VALIDATION_CASES = [{'id':f'verify-{i}', 'stages':[{'name':'verify','actions':[
    {'check':{'text':'verified'}}, {'check':{'text':'verified'}}]}]} for i in range(1,7)]

STEPS = [
    ('quality_report', {}, 'browser_open'),
    ('browser_open', {}, '"inventory":'),
    ('live_state', {}, 'audit'),
    ('blackbox_files', {'action':'read', 'path':'requirements/check.md'}, 'local-contract'),
    ('run_suite', {'cases':[
        {'id':'smoke','stages':[{'name':'smoke','actions':[{'click':'Check'}, {'check':{'text':'verified'}}]}]},
        *_VALIDATION_CASES,
        {'id':'tree','stages':[{'name':'tree','actions':[{'tree_check':{'path':['All'],'checked':True}},
                                                            {'check':{'text':'verified'}}]}]}]},'tree_mismatch'),
    ('run_suite',{},'verified'),
    ('blackbox_files', {'action':'write', 'path':'reports/result.md', 'content':'verified'}, 'saved'),
]

MODE_STEPS = [
    ('browser_status', {}, 'browser_open'),
    ('browser_open', {}, 'audit'),
    ('test_mode', {'mode':'standard'}, 'standard_session'),
    ('browser_status', {'standard_session':True}, 'off'),
    ('browser_open', {'standard_session':True}, 'off'),
    ('standard_call', {'standard_session':True,'tool':'act','arguments':{'action':'click','text':'Check'}}, '✓'),
    ('browser_status', {}, 'audit'),
    ('test_mode', {'mode':'blackbox','standard_session':True}, 'audit'),
    ('browser_status', {}, 'audit'),
    ('quality_report', {}, 'blackbox'),
]


class LocalModel(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type','text/html')
        self.end_headers()
        self.wfile.write(b'''<button onclick="this.textContent='verified'">Check</button>
        <fieldset><legend>Web</legend><label><input type=checkbox>All</label></fieldset>
        <fieldset><legend>Mobile</legend><label><input type=checkbox>All</label></fieldset>''')

    def emit(self, event, **details):
        data = json.dumps({'type':event,**details})
        self.wfile.write(f'event: {event}\ndata: {data}\n\n'.encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        names = {t['name'] for t in body['tools']}
        allowed = {'create_goal','get_goal','update_goal','todo_write','list_mcp_resource_templates',
                   'list_mcp_resources','read_mcp_resource'}
        exposed = names - allowed
        assert exposed and all(t.startswith('mcp__aitest__') for t in exposed), exposed
        steps = self.server.steps
        index = self.server.round
        assert 'mcp__aitest__batch' not in exposed and 'mcp__aitest__act' not in exposed
        assert ('mcp__aitest__test_mode' in exposed) == (steps is MODE_STEPS)
        assert ('mcp__aitest__standard_call' in exposed) == (steps is MODE_STEPS)
        if index:
            last = next(item for m in reversed(body['messages']) for item in m['content']
                        if isinstance(item,dict) and item.get('tool_use_id')==f'call_{index-1}')
            assert not last.get('is_error') and steps[index-1][2] in str(last), (index,str(last)[:180])
            if steps[index-1][0]=='browser_open':
                opened = json.loads(last['content'][0]['text'])
                assert opened['headless'] is False and opened['profile_kind']=='persistent'
                if steps is MODE_STEPS and index==5:
                    assert opened['reused_browser']
            if steps is MODE_STEPS and index==3:
                self.server.key = json.loads(last['content'][0]['text'])['standard_session']
        self.server.round += 1
        self.send_response(200)
        self.send_header('Content-Type','text/event-stream')
        self.end_headers()
        self.emit('message_start',message={'id':f'msg_{index}','type':'message','role':'assistant',
                  'model':'deepseek-flash','content':[],'usage':{'input_tokens':5,'output_tokens':0}})
        if index < len(steps):
            name, args, _ = steps[index]
            name = 'mcp__aitest__'+name
            assert name in exposed
            self.emit('content_block_start',index=0,content_block={'type':'tool_use','id':f'call_{index}','name':name,'input':{}})
            if name=='mcp__aitest__browser_open':
                args = {**args,'url':self.server.url}
            if name=='mcp__aitest__run_suite' and not args:
                paused = json.loads(last['content'][0]['text'])
                nodes = paused['cases'][-1]['readback']['recovery']['ui']['tree']
                assert len(nodes)==2 and not any(n['checked'] for n in nodes)
                paths = {n['path'][0]:n['path'] for n in nodes}
                args = {'checkpoint': paused['checkpoint'], 'resume_actions':[
                    {'tree_check':{'path':paths['Web'],'checked':True}},
                    {'check':{'tree_check':{'path':paths['Mobile'],'checked':False}}},
                    {'check':{'tree_check':{'path':paths['Web'],'checked':True}}}]}
            if args.get('standard_session'):
                args = {**args,'standard_session':self.server.key}
            self.emit('content_block_delta',index=0,delta={'type':'input_json_delta','partial_json':json.dumps(args)})
            reason = 'tool_use'
        else:
            self.emit('content_block_start',index=0,content_block={'type':'text','text':''})
            self.emit('content_block_delta',index=0,delta={'type':'text_delta','text':'OK'})
            reason = 'end_turn'
        self.emit('content_block_stop',index=0)
        self.emit('message_delta',delta={'stop_reason':reason,'stop_sequence':None},usage={'output_tokens':1})
        self.emit('message_stop')


def run():
    cli = Path(__file__).resolve().parents[2]/'aitest'
    dsh = os.environ.get('DSH_BIN') or shutil.which('dsh') or '/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh'
    with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(('127.0.0.1',0), LocalModel) as srv:
        srv.round = 0
        srv.steps = STEPS
        Thread(target=srv.serve_forever,daemon=True).start()
        base, box = Path(folder), Path(folder)/'box'
        url = f'http://127.0.0.1:{srv.server_port}'
        srv.url = url
        subprocess.run([cli,'blackbox-init',box],check=True)
        (box/'requirements/check.md').write_text('local-contract')
        config = [{'id':'llm-deepseek','config':{'baseURL':url}}, {'id':'session-log-deepseek','disabled':True},
                  {'id':'session-title-llm','disabled':True}]
        profile = base/'isolated/profiles/headless'
        profile.mkdir(parents=True,exist_ok=True)
        (profile/'cordis.patch.yml').write_text(yaml.safe_dump(config))
        # macOS 上替换 HOME 可能让 Chrome 首次导航挂起。DSH 和 Chrome 仍各用临时配置目录。
        env = {'HOME':str(Path.home()) if sys.platform=='darwin' else folder, 'AITEST_HOME':str(base/'data'),
               'DSH_HOME':folder,'PATH':os.environ['PATH'],'DEEPSEEK_API_KEY':'local-only-test',
               'NO_PROXY':'localhost,127.0.0.1','HTTP_PROXY':'http://127.0.0.1:1','HTTPS_PROXY':'http://127.0.0.1:1'}
        try:
            env['DSH_BIN'] = dsh
            env['AITEST_ENDPOINT'] = 'http://127.0.0.1:1'
            cmd = [cli,'blackbox-run',box,'--dsh-home',base/'isolated']
            subprocess.run([*cmd,'--check'],cwd=box,env=env,timeout=15,check=True)
            assert srv.round==0
            subprocess.run([*cmd,'--task','检查 '+url],cwd=box,env=env,timeout=45,check=True)
            assert srv.round==len(STEPS)+1 and (box/'reports/result.md').read_text()=='verified'
            print('PASS DSH tool allowlist, read contract, Chrome interaction and report')
            srv.round, srv.steps = 0, MODE_STEPS
            patch = yaml.safe_load((box/'dsh-blackbox.yml').read_text())
            patch[-1]['insert'][0]['config']['args'] = ['mcp-serve']
            (base/'default.yml').write_text(yaml.safe_dump(patch))
            env.pop('AITEST_ENDPOINT')
            env.update(DSH_HOME=str(base/'isolated'),AITEST_HOME=str(base/'data'))
            subprocess.run([dsh,'--profile','headless','--patch',str(base/'default.yml'),
                            '--permission-mode','read-only','检查 '+url+'，再进行普通测试，完成后回到黑盒'],
                           cwd=base,env=env,timeout=55,check=True)
            assert srv.round==len(MODE_STEPS)+1
            assert list((base/'.aitest/blackbox/reports').glob('acceptance-*.json'))
            print('PASS plain mcp-serve, stable DSH tools, separate standard session, return to blackbox')
        finally:
            srv.shutdown()


if __name__ == '__main__':
    run()
