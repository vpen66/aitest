"""本机临时页面验证 MCP 自管浏览器、字段矩阵与原值恢复。"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from functools import partial
from threading import Thread


HTML = '''<!doctype html><meta charset="utf-8"><title>Field cases</title>
<style>dialog{width:380px;height:240px} dialog::backdrop{background:#000b}input{font-size:20px}</style>
<button onclick="document.querySelector('dialog').showModal()">编辑</button>
<button onclick="fetch('/sample').then(r=>r.json()).then(v=>this.title=v.data.name)">读取记录</button>
<dialog><h2>修改名称</h2><label for="name">名称</label><input type="text" id="name" value="初始名称" required>
<span class="el-form-item__error"></span><button onclick="this.parentNode.close()">关闭</button></dialog>
<script>document.querySelector('input').oninput = e => {
 const v = e.target.value;
 document.querySelector('span').textContent = v.length<2 || v.length>30 || v.includes('<') ? '名称格式错误' : '';
 e.target.setAttribute('aria-invalid', document.querySelector('span').textContent ? 'true':'false');
};</script>'''


class Probe(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path != '/sample':
            return super().do_GET()
        self.server.samples += 1
        self.send_response(200 if self.server.samples == 1 else 401)
        self.send_header('Content-Type','application/json')
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(b'{"data":{"name":"record","token":"test-only-marker"}}')


def run():
    cli = Path(__file__).resolve().parents[2] / 'aitest'
    with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(
            ('127.0.0.1', 0), partial(Probe, directory=folder)) as web:
        web.samples = 0
        Path(folder, 'index.html').write_text(HTML, encoding='utf-8')
        Thread(target=web.serve_forever, daemon=True).start()
        origin = f'http://127.0.0.1:{web.server_port}'
        env = {**os.environ, 'AITEST_HOME':folder,'AITEST_HEADLESS_PROFILE':'', 'TMPDIR':folder, 'AITEST_ENDPOINT':''}
        p = subprocess.Popen([cli, 'mcp-serve', '--auto-start-url', origin, '--headless'], env=env, text=True, cwd=folder,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        seq = 0

        def call(name, *, error=False, **args):
            nonlocal seq
            seq += 1
            request = {'jsonrpc':'2.0','id':seq,'method':'tools/call','params':{'name':name,'arguments':args}}
            p.stdin.write(json.dumps(request)+'\n')
            p.stdin.flush()
            r = json.loads(p.stdout.readline())['result']
            assert bool(r.get('isError')) == error, r
            text = r['content'][-1]['text']
            return json.loads(text) if text.startswith(('{','[')) else text

        try:
            assert '禁用' in call('batch', error=True, script='click 编辑\njs 1')
            print('first frame', call('live_frame'))
            assert call('live_state')['state']['origin'] == origin
            opened = call('execute_until', actions=[{'click':'编辑'}, {'wait_for':{'layer':'修改名称'}, 'timeout':2}])
            assert opened['status'] == 'completed', opened
            view = call('live_frame')
            print('active region',view)
            assert view['source'] == 'layer', view
            detail = call('query_ui', selector='input', include=['bounds','attributes','styles'])['elements'][0]
            assert detail['bounds']['width'] > 0 and detail['styles']['fontSize'] == '20px'
            assert 'required' in detail['attributes'] and 'value' not in detail['attributes']
            checks = call('field_validation', field='名称', cases=[
                {'value':'','expect':'required','error':'名称格式错误'}, {'value':'A','expect':'invalid'},
                {'length':30,'expect':'valid'}, {'length':31,'expect':'invalid'},
                {'value':'<b>测试</b>', 'expect':'invalid'}])
            print('field matrix',checks)
            assert checks['passed']==5 and checks['restore']=='verified' and checks['writes']==0
            assert call('query_ui', include=['values'])['fields'][0]['value']=='初始名称'
            closed = call('execute_until',actions=[{'click':'关闭'},{'wait_for':{'layer':False,'route_not':'/login'}}])
            assert closed['status']=='completed', closed
            fetch = call('execute_until', actions=[{'click':'读取记录','wait_for':{'response':{
                'method':'GET','path_exact':'/sample','status':200}}}])
            assert fetch['status']=='completed', fetch
            assert '401' in call('api', method='GET', path='/sample')
            cached = call('network', path='/sample', fields=['data.name','data.token'])
            assert cached['fields']['data.name']=={'value':'record'} and cached['fields']['data.token']=={'redacted':True}
            assert 'test-only-marker' not in str(cached) and web.samples == 2
            print('network: 200 then 401, masked cache hit, server requests',web.samples)
            print('vision',call('metrics')['vision'])
        finally:
            p.stdin.close()
            p.wait(timeout=10)
            web.shutdown()
        assert p.returncode==0 and Path(folder,'chrome-profile-headless').is_dir()
        assert not Path(folder,'session.json').exists()
        print('headless browser closed, profile retained')


if __name__=='__main__':
    run()
