"""验证共享 profile、进程复用、跨站计划隔离及跨 MCP 进程的持久化。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread

import yaml


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.visits.append((self.path, self.headers.get('Cookie')))
        if self.path=='/redirect':
            self.send_response(302)
            self.send_header('Location',self.server.other+'/unexpected')
        else:
            self.send_response(200)
            self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Set-Cookie','site='+self.server.label+'; Path=/; Max-Age=300')
        self.end_headers()
        self.wfile.write(b'''<button onclick="fetch('/save',{method:'POST'}).catch(()=>{})">Save</button>''')

    def do_POST(self):
        self.server.posts += 1
        self.send_response(200)
        self.end_headers()


def run():
    cli = Path(__file__).resolve().parents[2]/'aitest'
    with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(('127.0.0.1',0),Page) as first, \
            ThreadingHTTPServer(('127.0.0.1',0),Page) as second:
        for srv,label in [(first,'one'),(second,'two')]:
            srv.label, srv.visits, srv.posts = label, [], 0
            srv.origin = f'http://127.0.0.1:{srv.server_port}'
            Thread(target=srv.serve_forever,daemon=True).start()
        first.other = second.origin
        box = Path(folder)/'box'
        subprocess.run([cli,'blackbox-init',box],check=True)
        (box/'requirements/a.md').write_text('A only')
        case = {'source':'requirements/a.md','expected':'Save visible','test':{'stages':[
            {'name':'read','actions':[{'check':{'text':'Save'}}]}]}}
        (box/'acceptance.yaml').write_text(yaml.safe_dump({'origin':first.origin,'cases':{'A':case}}))
        (box/'plans/b.yaml').write_text(yaml.safe_dump({'origin':second.origin,'cases':{'B':case}}))
        config = yaml.safe_load((box/'dsh-blackbox.yml').read_text())[-1]['insert'][0]['config']
        assert '--auto-start-url' not in config['args']
        def start():
            env = {**os.environ,'AITEST_ENDPOINT':'','AITEST_HOME':folder,'AITEST_PROFILE':'','AITEST_HEADLESS_PROFILE':''}
            return subprocess.Popen([cli,*config['args']],env=env,cwd=box,
                                    stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        proc = start()
        marker = Path(folder)/'chrome-profile-headless/DevToolsActivePort'
        idx = 0
        def call(tool, error=False, **args):
            nonlocal idx
            idx += 1
            req = {'id':idx,'jsonrpc':'2.0','method':'tools/call','params':{'name':tool,'arguments':args}}
            proc.stdin.write(json.dumps(req)+'\n');proc.stdin.flush()
            r = json.loads(proc.stdout.readline())['result']
            assert bool(r.get('isError'))==error,r
            if not error:
                return json.loads(r['content'][0]['text'])
        try:
            assert call('browser_status')['next']=='browser_open'
            call('live_state',error=True)
            assert not first.visits and not second.visits
            a = call('browser_open',url=first.origin+'/one',headless=True)
            assert a['headless'] and a['profile_kind']=='persistent'
            original = marker.read_text()
            assert a['case_ids']==['A'] and a['write_guard']=='off'
            call('blackbox_files',action='read',path='requirements/a.md')
            assert call('acceptance_run',case_id='A')['status']=='passed'
            a2 = call('browser_open',url=first.origin+'/two#/orders')
            assert a2['state']['route']=='/two#/orders' and a2['run_id']==a['run_id']
            assert ('/two','site=one') in first.visits
            b = call('browser_open',url=second.origin+'/different')
            assert b['session_reset'] and b['case_ids']==['B'] and b['origin']==second.origin
            assert ('/different','site=one') in second.visits
            assert b['reused_browser'] and marker.read_text()==original
            call('acceptance_run',error=True,case_id='A')
            call('acceptance_run',error=True,case_id='B')  # 跨站后重新读依据
            saved = call('execute_until',actions=[{'click':'Save'}])
            assert saved['status']=='completed' and second.posts==1,saved
            a3 = call('browser_open',url=first.origin+'/again')
            assert a3['run_id']!=a['run_id'] and ('/again','site=two') in first.visits
            assert marker.read_text()==original
            call('blackbox_files',action='read',path='requirements/a.md')
            call('acceptance_run',error=True,case_id='A')
            assert call('quality_report')['acceptance']['cases']['A']['status']=='previous_run'
            call('browser_open',error=True,url=first.origin+'/redirect')
            assert any(path=='/unexpected' for path,_ in second.visits)
            assert not call('browser_status')['connected']
            reports = [json.loads(p.read_text()) for p in (box/'reports').glob('acceptance-*.json')]
            assert len(reports)==3 and {r['origin'] for r in reports}=={first.origin,second.origin}
            print('PASS same Chrome across sites, shared cookies, separate plans, replay guard, navigation observed')
            visible = call('browser_open',url=first.origin+'/visible')
            assert visible['headless'] is False and visible['profile_kind']=='persistent',visible
            assert ('/visible',None) in first.visits
            assert (Path(folder)/'chrome-profile').is_dir()
            call('browser_open',url=first.origin+'/persist')
            assert ('/persist','site=one') in first.visits
            hidden = call('browser_open',headless=True)
            assert hidden['session_reset'] and hidden['headless'] and hidden['profile_kind']=='persistent'
            assert ('/persist','site=two') in first.visits  # 无头浏览器在 302 后收到了第二站的 Cookie
            assert call('browser_status')['headless'] is True
            assert call('browser_open',url=first.origin+'/still-hidden')['headless'] is True
            shown = call('browser_open',headless=False)
            assert shown['headless'] is False and shown['write_guard']=='off'
            assert ('/still-hidden','site=one') in first.visits
            assert call('quality_report')['acceptance']['cases']['A']['status']=='previous_run'
            print('PASS headed / headless / headed, cookie isolation, profile restored, no replay')
            proc.stdin.close()
            assert proc.wait(timeout=10)==0
            proc = start()
            resumed = call('browser_open',url=second.origin+'/resumed',headless=True)
            assert marker.read_text()!=original and resumed['write_guard']=='off'
            assert ('/resumed','site=one') in second.visits
            print('PASS persistent headless cookie after restarting MCP and Chrome')
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)
            first.shutdown();second.shutdown()


if __name__=='__main__':
    run()
