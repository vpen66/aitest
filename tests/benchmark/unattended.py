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
<dialog><h2>修改名称</h2><label for="name">名称</label><input type="text" id="name" value="初始名称" required>
<span class="el-form-item__error"></span><button onclick="this.parentNode.close()">关闭</button></dialog>
<script>document.querySelector('input').oninput = e => {
 const v = e.target.value;
 document.querySelector('span').textContent = v.length<2 || v.length>30 || v.includes('<') ? '名称格式错误' : '';
 e.target.setAttribute('aria-invalid', document.querySelector('span').textContent ? 'true':'false');
};</script>'''


def run():
    cli = Path(__file__).resolve().parents[2] / 'aitest'
    with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(
            ('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=folder)) as web:
        Path(folder, 'index.html').write_text(HTML, encoding='utf-8')
        Thread(target=web.serve_forever, daemon=True).start()
        origin = f'http://127.0.0.1:{web.server_port}'
        env = {**os.environ, 'AITEST_HOME':folder, 'TMPDIR':folder, 'AITEST_ENDPOINT':''}
        p = subprocess.Popen([cli, 'mcp-serve', '--auto-start-url', origin], env=env, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        seq = 0

        def call(name, **args):
            nonlocal seq
            seq += 1
            request = {'jsonrpc':'2.0','id':seq,'method':'tools/call','params':{'name':name,'arguments':args}}
            p.stdin.write(json.dumps(request)+'\n')
            p.stdin.flush()
            r = json.loads(p.stdout.readline())['result']
            assert not r.get('isError'), r
            return json.loads(r['content'][-1]['text'])

        try:
            assert call('live_state', vision='stream')['state']['origin'] == origin
            print('first frame', call('live_frame'))
            opened = call('execute_until', actions=[{'click':'编辑'}, {'wait_for':{'layer':'修改名称'}, 'timeout':2}])
            assert opened['status'] == 'completed', opened
            view = call('live_frame')
            print('active region',view)
            assert view['source'] == 'layer', view
            checks = call('field_validation', field='名称', cases=[
                {'value':'','expect':'required','error':'名称格式错误'}, {'value':'A','expect':'invalid'},
                {'length':30,'expect':'valid'}, {'length':31,'expect':'invalid'},
                {'value':'<b>测试</b>', 'expect':'invalid'}])
            print('field matrix',checks)
            assert checks['passed']==5 and checks['restore']=='verified' and checks['writes']==0
            assert call('query_ui', include=['values'])['fields'][0]['value']=='初始名称'
            closed = call('execute_until',actions=[{'click':'关闭'},{'wait_for':{'layer':False,'route_not':'/login'}}])
            assert closed['status']=='completed', closed
            print('vision',call('metrics')['vision'])
        finally:
            p.stdin.close()
            p.wait(timeout=10)
            web.shutdown()
        assert p.returncode==0 and not list(Path(folder).glob('aitest-headless-*'))
        assert not Path(folder,'session.json').exists()
        print('isolated browser cleaned up')


if __name__=='__main__':
    run()
