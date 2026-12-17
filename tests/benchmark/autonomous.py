"""用临时 Chrome 通过真实 stdio MCP 验证自由探索、权限树、拖拽与报告。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread


PAGE = '''<!doctype html><meta charset="utf-8"><style>td{width:160px;height:45px}label{display:inline-block;margin:5px}</style>
<section><h3>企业端</h3><label><input id=all type=checkbox>全选</label>
<ul><li><label><input id=parent type=checkbox>任务</label><ul>
<li><label><input class=child aria-label="全选" type=checkbox>查看</label></li>
<li><label><input class=child aria-label="全选" type=checkbox>下载</label></li></ul></li></ul></section>
<section><h3>小程序端</h3><label><input type=checkbox>全选</label></section>
<table><thead><tr><th>名称</th></tr></thead><tbody id=items><tr><td draggable=true>Alpha</td></tr><tr><td draggable=true>Beta</td></tr></tbody></table>
<button id=add>新增</button><button>刷新</button><label>说明<textarea id=desc></textarea></label>
<script>
const children=[...document.querySelectorAll('.child')], menu=document.querySelector('#parent');
all.onchange=()=>{menu.checked=all.checked;menu.indeterminate=false;children.forEach(c=>c.checked=all.checked)};
children.forEach(c=>c.onchange=()=>{menu.indeterminate=all.indeterminate=children[0].checked!==children[1].checked});
let moving;
items.ondragstart=e=>{moving=e.target.closest('tr');e.dataTransfer.setData('text/plain','row')};
items.ondragover=e=>e.preventDefault();
items.ondrop=e=>{e.preventDefault();items.appendChild(moving)};
add.onclick=async()=>{await fetch('/gateway',{method:'POST'});items.insertRow().insertCell().textContent='Gamma'};
desc.oninput=()=>{desc.value=desc.value.slice(0,500)};
</script>'''


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type','text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(PAGE.encode())

    def do_POST(self):
        self.server.posts += 1
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(b'{"count":3}')


def run():
    cli = Path(__file__).resolve().parents[2]/'aitest'
    with tempfile.TemporaryDirectory() as t, ThreadingHTTPServer(('127.0.0.1',0),Site) as server:
        server.posts = 0
        Thread(target=server.serve_forever,daemon=True).start()
        env = {k:v for k,v in os.environ.items() if not k.startswith('AITEST_')}
        env['AITEST_HOME'] = t
        p = subprocess.Popen([cli,'mcp-serve'],env=env,cwd=t,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        def call(name,**args):
            p.stdin.write(json.dumps({'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args}})+'\n')
            p.stdin.flush()
            result = json.loads(p.stdout.readline())['result']
            assert not result.get('isError'),result
            return json.loads(result['content'][-1]['text'])
        try:
            call('browser_open',url=f'http://127.0.0.1:{server.server_port}/',headless=True)
            tree = call('query_ui',include=['tree'])['tree']
            assert ['企业端','任务','查看'] in [n['path'] for n in tree],tree
            def node(*path, checked=True):
                return {'tree_check':{'path':list(path),'checked':checked}}
            steps = [dict(**node('企业端','全选'),expect=node('企业端','任务','查看')),
                     dict(**node('企业端','任务','下载',checked=False),expect=node('企业端','任务',checked='mixed')),
                     {'check':node('小程序端','全选',checked=False)}]
            result = call('run_flow',case_id='RT-tree',stages=[{'name':'权限','actions':steps},
                {'name':'拖拽','actions':[{'drag':{'from':'Alpha','to':'Beta'},'wait_for':{'table':{'order':['Beta','Alpha']}}}]},
                {'name':'新增','actions':[{'click':'新增','wait_for':{'rows':3},'expect':{'table':{'matches':1,'query':'Gamma'}}}],
                 'evidence':{'method':'POST','path':'/gateway','fields':['count']}}])
            assert result['status']=='completed' and result['verification']=='verified',result
            assert result['readback']['table']['after']==3 and result['readback']['table']['before']==2,result
            assert result['readback']['requests'][0]['status']==200 and server.posts==1
            print('PASS tree + native drag + POST + readback in one run_flow')
            fields = call('field_validation',field='说明',case_id='RT-boundary',settle_ms=50,cases=[
                {'length':500,'expect':'valid'},{'length':501,'expect':'truncated'}])
            assert fields['passed']==2 and fields['restore']=='verified',fields
            frame = call('live_frame',selector='button',mode='region',wait_ms=100)
            assert frame['count']==2 and frame['reason']=='choose_element'
            assert call('live_frame',selector='button',index=0,scale=2,mode='region')['reason']=='focused'
            shot = call('save_evidence',case_id='RT-tree')
            assert (Path(t)/'.aitest/blackbox'/shot['saved']).is_file()
            call('blackbox_files',action='write',path='reports/self.md',content='本轮')
            assert call('blackbox_files',action='read',path='reports/self.md')['content']=='本轮'
            failed = call('execute_until',case_id='RT-check',actions=[{'check':{'rows':4},'timeout':.2}])
            assert failed['verification']=='paused'
            report = call('quality_report')
            data = report['acceptance']['exploration']
            assert data['needs_review']==['RT-check'] and data['outcomes']=={'verified':2,'paused':1},data
            assert shot['saved'] in data['evidence']['RT-tree']
            assert report['acceptance']['coverage_pct'] is None
            print('PASS field boundary, visual candidates, free evidence, read own report, failed assertion flagged')
        finally:
            p.stdin.close()
            p.wait(timeout=12)
            server.shutdown()


if __name__=='__main__':
    run()
