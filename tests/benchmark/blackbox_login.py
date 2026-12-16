"""两个本机端口，同一个 POST 地址完成登录、查询、新增、修改和删除。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type','text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(('''<!doctype html><meta charset="utf-8">
            <button onclick="post('login')">Login</button>
            <button onclick="post('query')">Search</button>
            <button onclick="post('create')">Create</button>
            <button onclick="post('update')">Edit</button>
            <button onclick="post('delete')">Delete</button>
            <div id="result"></div><script>
            async function post(op){
                const r=await fetch('''+json.dumps(self.server.api+'/gateway?version=2')+''',{
                  method:'POST',body:op});
                result.textContent=(await r.json()).message;
            }
            if(location.pathname==='/external') post('login');
            </script>''').encode())

    def do_POST(self):
        op = self.rfile.read(int(self.headers['Content-Length'])).decode()
        assert self.path=='/gateway?version=2'
        api = self.server
        api.received.append(op)
        if op=='create':
            api.rows.append('draft')
        elif op=='update':
            api.rows[0]='updated'
        elif op=='delete':
            api.rows.pop()
        message = 'signed in' if op=='login' else f'{op} {api.rows[0] if api.rows else "empty"}'
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin',self.headers['Origin'])
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(json.dumps({'message':message,'token':'secret-marker'}).encode())


def run():
    cli = Path(__file__).resolve().parents[2]/'aitest'
    with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(('127.0.0.1',0),Site) as page, \
            ThreadingHTTPServer(('127.0.0.1',0),Site) as api:
        page.api = f'http://localhost:{api.server_port}'
        for server in [page,api]:
            Thread(target=server.serve_forever,daemon=True).start()
        env = {k:v for k,v in os.environ.items() if not k.startswith('AITEST_')}
        env['AITEST_HOME'] = folder
        for locked in (False,True):
            api.received,api.rows = [],[]
            cmd = [cli,'mcp-serve',*(['--mode','blackbox'] if locked else [])]
            proc = subprocess.Popen(cmd,env=env,cwd=folder,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
            def call(name,**args):
                proc.stdin.write(json.dumps({'jsonrpc':'2.0','id':1,'method':'tools/call',
                                 'params':{'name':name,'arguments':args}})+'\n')
                proc.stdin.flush()
                r = json.loads(proc.stdout.readline())['result']
                assert not r.get('isError'),r
                return json.loads(r['content'][0]['text'])
            try:
                opened = call('browser_open',url=f'http://localhost:{page.server_port}/',headless=True)
                assert opened['write_guard']=='off' and opened['network_policy']=='audit'
                for button,message in [('Login','signed in'),('Create','create draft'),('Search','query draft'),
                                       ('Edit','update updated'),('Search','query updated'),
                                       ('Delete','delete empty'),('Search','query empty')]:
                    result = call('execute_until',actions=[{'click':button,'wait_for':{'text':message}}])
                    assert result['status']=='completed',result
                call('browser_open',url=f'http://localhost:{page.server_port}/external')
                check = call('execute_until',actions=[{'check':{'text':'signed in'}}])
                assert check['status']=='completed',check
                assert api.received==['login','create','query','update','query','delete','query','login'],api.received
                assert not api.rows
                report = call('quality_report')
                assert report['acceptance']['blocked_writes']==0
                assert report['write_audit']['outcomes']=={'http_success':8},report['write_audit']
                assert 'secret-marker' not in str(report)
                print('PASS shared gateway, login and CRUD, no remaining rows, locked =',locked)
            finally:
                proc.stdin.close()
                proc.wait(timeout=12)
        page.shutdown()
        api.shutdown()


if __name__=='__main__':
    run()
