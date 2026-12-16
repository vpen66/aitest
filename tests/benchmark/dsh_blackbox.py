"""可选 DSH 验证。模型端点与测试页均在本机，不读取桌面 profile 或使用真实 API 密钥。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import yaml


STEPS = [
    ('blackbox_files', {'action':'read', 'path':'requirements/check.md'}, 'local-contract'),
    ('run_flow', {'stages':[{'name':'smoke', 'actions':[{'click':'Check'}, {'check':{'text':'verified'}}]}]}, 'completed'),
    ('blackbox_files', {'action':'write', 'path':'reports/result.md', 'content':'verified'}, 'saved'),
]


class LocalModel(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type','text/html')
        self.end_headers()
        self.wfile.write(b'''<button onclick="this.textContent='verified'">Check</button>''')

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
        assert 'mcp__aitest__batch' not in exposed
        index = self.server.round
        if index:
            last = body['messages'][-1]['content']
            assert STEPS[index-1][2] in str(last), str(last)[:300]
        self.server.round += 1
        self.send_response(200)
        self.send_header('Content-Type','text/event-stream')
        self.end_headers()
        self.emit('message_start',message={'id':f'msg_{index}','type':'message','role':'assistant',
                  'model':'deepseek-flash','content':[],'usage':{'input_tokens':5,'output_tokens':0}})
        if index < len(STEPS):
            name, args, _ = STEPS[index]
            name = 'mcp__aitest__'+name
            assert name in exposed
            self.emit('content_block_start',index=0,content_block={'type':'tool_use','id':f'call_{index}','name':name,'input':{}})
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
        Thread(target=srv.serve_forever,daemon=True).start()
        base, box = Path(folder), Path(folder)/'box'
        url = f'http://127.0.0.1:{srv.server_port}'
        subprocess.run([cli,'blackbox-init',box,'--url',url],check=True)
        (box/'requirements/check.md').write_text('local-contract')
        config = [{'id':'llm-deepseek','config':{'baseURL':url}}, {'id':'session-log-deepseek','disabled':True},
                  {'id':'session-title-llm','disabled':True}]
        (base/'mock.yml').write_text(yaml.safe_dump(config))
        env = {'HOME':folder,'DSH_HOME':folder,'PATH':os.environ['PATH'],'DEEPSEEK_API_KEY':'local-only-test',
               'NO_PROXY':'localhost,127.0.0.1','HTTP_PROXY':'http://127.0.0.1:1','HTTPS_PROXY':'http://127.0.0.1:1'}
        try:
            subprocess.run([dsh,'--profile','headless','--patch',str(box/'dsh-blackbox.yml'),'--patch',str(base/'mock.yml'),
                            '--permission-mode','read-only','Run local smoke test'],cwd=box,env=env,timeout=35,check=True)
            assert srv.round==4 and (box/'reports/result.md').read_text()=='verified'
            print('PASS DSH tool allowlist, read contract, Chrome interaction and report')
        finally:
            srv.shutdown()


if __name__ == '__main__':
    run()
