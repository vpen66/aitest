"""同一小页面上的确定性 MCP 往返 A/B 基准（不调用真实模型）。

对比“每步调用一次并补观察”的旧编排和“一个 run_flow 携带预期与回读断言”的新编排。
模型等待不在这里伪造：同时给出按真实 DSH 基线平均每轮等待估算的值。
"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
import time


BASELINE = {
    'source': '2026-12-17 DSH order-review baseline',
    'total_ms': 223641, 'tool_ms': 18765, 'model_gap_ms': 204876, 'mcp_calls': 117,
    'execute_until': 21, 'run_flow': 17, 'live_state': 18, 'query_ui': 13,
    'live_frame': 12, 'network': 14, 'js_batches': 0,
    'plans': 36, 'plan_steps': 50, 'average_plan_length': 1.39,
    'single_step_pct': 66.67, 'paused': 14, 'observed': 22, 'verified': 3,
    'vision_full': 2, 'vision_cropped': 7, 'vision_semantic': 0, 'vision_return_pct': 71,
}


PAGE = '''<!doctype html><meta charset="utf-8"><title>Roundtrip</title>
<div class="ant-form-item"><div class="ant-form-item-label"><label for="amount">金额</label></div>
<input id="amount" aria-label="金额" aria-describedby="err">
<div id="err" class="ant-form-item-explain-error" role="alert"></div></div>
<button id="save" onclick="save()">保存</button>
<button id="refresh" onclick="refresh()">刷新</button>
<p id="result">未保存</p><span id="notice" role="status"></span>
<script>
const input=document.getElementById('amount'), err=document.getElementById('err'), result=document.getElementById('result');
function invalid(){const v=input.value, n=Number(v); return !v || !(n>0) || !/^\\d+(\\.\\d{1,2})?$/.test(v)}
function check(){const bad=invalid(); err.textContent=bad?'请输入大于 0 且最多两位小数的金额':''}
input.addEventListener('input',check);
async function save(){check();if(invalid())return;
  const r=await fetch('/value',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({value:input.value})});
  const d=await r.json();result.textContent='已保存：'+d.value;document.getElementById('notice').textContent='保存成功';}
async function refresh(){const r=await fetch('/value');const d=await r.json();result.textContent='已保存：'+d.value;input.value=d.value;}
</script>'''


class Site(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == '/value':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'value': self.server.value}).encode())
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(PAGE.encode())

    def do_PUT(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        self.server.value = str(body.get('value', ''))
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps({'value': self.server.value}).encode())


def start_mcp(cli, folder):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith('AITEST_') and key not in ('DSH_HOME', 'DSH_SESSION_ID')}
    env.update(AITEST_HOME=str(folder / 'home'), AITEST_PROJECT=str(folder / 'project'),
               DSH_HOME=str(folder / 'dsh'))
    (folder / 'project').mkdir()
    proc = subprocess.Popen([str(cli), 'mcp-serve'], cwd=folder, env=env, text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    counter = {'id': 0}

    def call(name, **args):
        counter['id'] += 1
        request = {'jsonrpc': '2.0', 'id': counter['id'], 'method': 'tools/call',
                   'params': {'name': name, 'arguments': args}}
        proc.stdin.write(json.dumps(request, ensure_ascii=False) + '\n')
        proc.stdin.flush()
        reply = json.loads(proc.stdout.readline())
        result = reply.get('result') or {}
        if result.get('isError'):
            raise AssertionError(result.get('content'))
        return result

    def close():
        proc.stdin.close()
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        if proc.returncode:
            raise AssertionError(proc.stderr.read()[-1000:])

    return call, close


def run_pattern(cli, url, pattern):
    with tempfile.TemporaryDirectory() as folder_name:
        folder = Path(folder_name)
        call, close = start_mcp(cli, folder)
        calls, tools = 0, []
        started = time.monotonic()
        try:
            call('browser_open', url=url, headless=True)
            calls += 1
            tools.append('browser_open')

            def invoke(name, **args):
                nonlocal calls
                calls += 1
                tools.append(name)
                return call(name, **args)

            if pattern == 'legacy':
                invoke('query_ui', include=['fields', 'values'])
                invoke('execute_until', actions=[{'fill': {'金额': '0'}}])
                invoke('live_state', delta=True)
                invoke('query_ui', include=['validation'])
                invoke('execute_until', actions=[{'fill': {'金额': '12.5'}}])
                invoke('live_state', delta=True)
                invoke('execute_until', actions=[{'click': '保存'}])
                invoke('network', method='PUT', path='/value', limit=10)
                invoke('query_ui', include=['text'])
                invoke('execute_until', actions=[{'click': '刷新'}])
                invoke('network', method='GET', path='/value', limit=10)
                invoke('save_evidence', case_id='roundtrip')
                report = json.loads(invoke('quality_report')['content'][0]['text'])
            else:
                result = json.loads(invoke('run_suite', case_id='roundtrip', cases=[
                    {'id': 'validation-save', 'no_readback_reason': '回读由下一 case 的显式刷新与 GET 断言完成',
                     'stages': [{
                        'name': '校验、保存',
                        'actions': [
                            {'fill': {'金额': '0'}, 'expect': {'validation': {
                                'field': '金额', 'state': 'invalid',
                                'message': '请输入大于 0 且最多两位小数的金额'}}},
                            {'fill': {'金额': '12.5'}},
                            {'click': '保存', 'expect': {
                                'response': {'method': 'PUT', 'path_exact': '/value', 'status': 200},
                                'text': '已保存：12.5'}},
                        ]}]},
                    {'id': 'readback', 'stages': [{
                        'name': '刷新并回读',
                        'actions': [
                            {'click': '刷新', 'expect': {
                                'response': {'method': 'GET', 'path_exact': '/value', 'status': 200},
                                'text': '已保存：12.5'}},
                            {'check': {'text': '已保存：12.5'}}]}]},
                ] + [{'id': f'confirm-{i}', 'stages': [{'name': '再次确认', 'actions': [
                    {'check': {'text': '已保存：12.5'}}, {'check': {'text': '已保存：12.5'}}]}]}
                    for i in range(1, 7)])['content'][0]['text'])
                assert result['status'] == 'completed' and result['cases_completed'] == 8, result
                report = json.loads(invoke('quality_report')['content'][0]['text'])
            elapsed = time.monotonic() - started
            return {'pattern': pattern, 'mcp_calls': calls, 'tool_counts': tools,
                    'tool_ms': report['metrics']['timing']['tool_sum_ms'],
                    'action_ms': report['metrics']['timing']['action_ms'],
                    'check_ms': report['metrics']['timing']['check_ms'],
                    'wall_ms_without_model': round(elapsed * 1000),
                    'js_batches': report['metrics']['js']['batches'],
                    'calls': report['metrics']['calls'],
                    'paused': report['metrics']['plans']['pause_reasons'],
                    'pause_classes': report['metrics']['plans'].get('pause_classes', {}),
                    'plan_count': report['metrics']['plans']['count'],
                    'average_plan_length': report['metrics']['plans']['average_length'],
                    'run_flows': report['metrics'].get('run_flows', {}),
                    'suites': report['metrics'].get('suites', {}),
                    'assertions': report['metrics'].get('assertions', {}),
                    'exploration': report['acceptance']['exploration']['outcomes'],
                    'write_audit': report['write_audit'],
                    'evidence': len(report.get('evidence', [])),
                    'optimized_result': (result if pattern != 'legacy' else None)}
        finally:
            close()


def measurable(result):
    result = dict(result)
    if result.get('optimized_result') is not None:
        value = result['optimized_result']
        result['optimized_result'] = {key: value.get(key) for key in
                                      ('status', 'actions_completed', 'actions_total', 'readback',
                                       'evidence', 'pause', 'verification', 'assertions',
                                       'cases_total', 'cases_completed', 'assertions_total',
                                       'assertions_passed', 'saved_suite')}
    return result


def run(emit=True):
    cli = Path(__file__).resolve().parents[2] / 'aitest'
    with ThreadingHTTPServer(('127.0.0.1', 0), Site) as server:
        server.value = 'ALL'
        Thread(target=server.serve_forever, daemon=True).start()
        url = f'http://127.0.0.1:{server.server_port}/'
        try:
            legacy = run_pattern(cli, url, 'legacy')
            server.value = 'ALL'
            optimized = run_pattern(cli, url, 'optimized')
        finally:
            server.shutdown()
    baseline_gap = BASELINE['model_gap_ms'] / BASELINE['mcp_calls']
    for row in (legacy, optimized):
        row['estimated_model_wait_ms'] = round(row['mcp_calls'] * baseline_gap)
        row['estimated_total_ms'] = row['estimated_model_wait_ms'] + row['tool_ms']
    report = {'baseline_reference': BASELINE, 'runs': [measurable(legacy), measurable(optimized)],
              'limitations': ['no real LLM call in this script; model wait is estimated from baseline average',
                              'synthetic page is a deterministic round-trip proxy, not the order-review business scenario']}
    if emit:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--json')
    args = parser.parse_args()
    data = run(emit=args.json is None)
    if args.json:
        Path(args.json).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
