"""独立工作区、MCP 黑盒白名单、同源会话与阶段取证集成验证。"""
from functools import partial
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread

import yaml
from unattended import HTML, Probe


def run():
    cli = Path(__file__).resolve().parents[2] / 'aitest'
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        site = tmp / 'public'
        site.mkdir()
        (site / 'index.html').write_text(HTML, encoding='utf-8')
        box = tmp / 'box'
        env = {**os.environ, 'AITEST_HOME':folder,'AITEST_HEADLESS_PROFILE':'', 'TMPDIR':folder, 'AITEST_ENDPOINT':''}
        with ThreadingHTTPServer(('127.0.0.1',0),partial(Probe,directory=str(site))) as web:
            web.samples = 0
            Thread(target=web.serve_forever, daemon=True).start()
            origin = f'http://127.0.0.1:{web.server_port}'
            subprocess.run([cli,'blackbox-init',box,'--url',origin],env=env,check=True)
            config = yaml.safe_load((box/'dsh-blackbox.yml').read_text())[-1]['insert'][0]['config']
            p = subprocess.Popen([config['command'], *config['args'],'--headless'],env=env,cwd=box,text=True,
                                 stdin=subprocess.PIPE,stdout=subprocess.PIPE)
            counter = 0

            def call(tool_name, error=False, **args):
                nonlocal counter
                counter += 1
                request = {'id':counter,'jsonrpc':'2.0','method':'tools/call','params':{'name':tool_name,'arguments':args}}
                p.stdin.write(json.dumps(request)+'\n')
                p.stdin.flush()
                response = json.loads(p.stdout.readline())['result']
                assert bool(response.get('isError')) == error, response
                return None if error else json.loads(response['content'][0]['text'])

            try:
                assert not call('browser_status')['connected']
                call('batch',error=True,script='js 1')
                call('blackbox_files',error=True,action='read',path='../aitestlib/engine.py')
                assert call('tool_help',name='network')['examples'][0]['view']=='schema'
                assert call('browser_reconnect')['connected']
                tabs = call('browser_targets')['targets']
                assert len(tabs)==1 and tabs[0]['current']
                assert call('browser_attach',target_id=tabs[0]['target_id'])['connected']
                result = call('run_flow',stages=[
                    {'name':'读取','actions':[{'click':'读取记录','wait_for':{'response':{'path_exact':'/sample','status':200}}}],
                     'evidence':{'path':'/sample','view':'schema'}},
                    {'name':'查看','actions':[{'click':'编辑','wait_for':{'layer':'修改名称'}},
                                          {'query_ui':{'include':['fields']}},{'click':'关闭','wait_for':{'layer':False}}]}
                ])
                assert result['completed']==4 and result['status']=='completed', result
                evidence = result['stages'][0]['evidence']
                assert evidence['schema']['$.data.token']=='sensitive' and 'test-only-marker' not in str(result)
                cached = call('network',path='/sample',request_id=evidence['request_id'],fields=['$.data.name'])
                assert cached['fields']['$.data.name']['value']=='record' and web.samples==1
                call('blackbox_files',action='write',path='reports/result.md',content='通过')
                assert (box/'reports/result.md').read_text()=='通过'
                print('PASS: four steps, one HTTP response, two blocked operations and report saved')
            finally:
                p.stdin.close()
                p.wait(timeout=10)
                web.shutdown()
            assert p.returncode==0


if __name__=='__main__':
    run()
