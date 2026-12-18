"""将多段预先授权的页面操作、检查和网络回读合并到一次调用。"""
import asyncio
from .executor import attach_expectations, execute_until, prepare
from .observations import checkbox_specs
from .result_summary import network_delta, pause_summary


def expand_stages(stages):
    """把明确的矩阵变更展开为同一执行器的动作，整段预检后才接触页面。"""
    if not isinstance(stages, list):
        raise ValueError('stages 需要数组')
    expanded = []
    for stage in stages:
        if not isinstance(stage, dict) or 'matrix_edit' not in stage:
            expanded.append(stage)
            continue
        spec = stage['matrix_edit']
        if ('actions' in stage or not isinstance(spec, dict) or
                spec.keys() - {'dialog','cells','fill','save','response','close'} or
                not {'dialog','cells','save','response','close'} <= spec.keys()):
            raise ValueError('matrix_edit 需要 dialog、cells、save、response、close，可附 fill')
        response = spec['response']
        if (not isinstance(response, dict) or response.get('method') not in ('PUT','PATCH','POST')
                or not response.get('path_exact') or type(response.get('status')) is not int
                or not 200 <= response['status'] < 300):
            raise ValueError('matrix_edit 需要明确的写请求方法、path_exact 与 2xx status')
        cells = checkbox_specs(spec['cells'])
        keys = set()
        for cell in cells:
            key = (cell.get('group'),cell.get('row'),cell.get('column'))
            if 'selector' in cell or cell.get('scope','layer') != 'layer' or key in keys or cell['row']=='全选':
                raise ValueError('matrix_edit 仅支持弹层内明确且不重复的数据单元格')
            keys.add(key)
        baseline = [{**cell,'checked':not cell['checked']} for cell in cells]
        opening = {'open_dialog':spec['dialog']}
        actions = [opening, {'check':{'checkbox':baseline}}, {'checkbox':cells,'expect':{'checkbox':cells}}]
        if 'fill' in spec:
            actions.append({'fill':spec['fill']})
        actions.extend([{'click':spec['save'],'wait_for':{'response':response,'layer':False}},
                        opening, {'check':{'checkbox':cells}},
                        {'click':spec['close'],'wait_for':{'layer':False},'expect':{'layer':False}}])
        expanded.append({**{k:v for k,v in stage.items() if k!='matrix_edit'},'actions':actions})
    return expanded


def prepare_flow(stages, allow_writes=False):
    if not isinstance(stages, list) or not 1 <= len(stages) <= 12:
        raise ValueError('stages 需要 1–12 段')
    if not allow_writes and any(isinstance(s,dict) and 'matrix_edit' in s for s in stages):
        raise ValueError('matrix_edit 需要写入授权 allow_writes=true')
    total = 0
    conditioned = False
    stages = expand_stages(stages)
    for index, stage in enumerate(stages, 1):
        if (not isinstance(stage, dict) or stage.keys() - {'name', 'actions', 'evidence'}
                or not isinstance(stage.get('name'), str) or not stage['name'].strip()):
            raise ValueError(f'第 {index} 段需要 name 和 actions，可附 evidence')
        try:
            steps = prepare(stage.get('actions'), allow_writes)
        except ValueError as exc:
            raise ValueError(f'第 {index} 段「{stage["name"]}」：{exc}') from None
        total += len(steps)
        conditioned = conditioned or any(
            'wait_for' in item or 'expect' in item or name == 'tree_check'
            for name, arg, item, timeout in steps)
        if 'evidence' in stage:
            from .network_fields import response_fields
            spec = stage['evidence']
            if not isinstance(spec, dict) or spec.keys() - {'path','method','status','fields','origin','view'}:
                raise ValueError('evidence 需要 path 和 fields，或 view=schema')
            response_fields([], **spec)
    if total > 100:
        raise ValueError('流程展开后最多 100 步')
    if not conditioned:
        raise ValueError('用例至少需要一个 expect、check、wait_for、open_dialog 或 tree_check 验证条件；'
                         'query_ui 只收集信息，不算验证，请补 check 或 expect')
    return total


def _apply_final_expect(stages, expect=None, expect_dialog=None):
    if expect is None and expect_dialog is None:
        return stages
    if not isinstance(stages, list) or not stages or 'actions' not in stages[-1]:
        raise ValueError('顶层 expect/expect_dialog 需要最后一段包含 actions')
    stages = [dict(stage) for stage in stages]
    stages[-1]['actions'] = attach_expectations(stages[-1]['actions'], expect, expect_dialog)
    return stages


def prepare_suite(cases, allow_writes=False):
    """预检整份业务套件；套件至少两个用例，避免把单动作调用换个名字继续跑。"""
    if not isinstance(cases, list) or not 2 <= len(cases) <= 24:
        raise ValueError('run_suite 需要 2–24 个 cases；一个业务目标批量提交多个独立用例')
    prepared = []
    seen = set()
    total = 0
    for index, case in enumerate(cases, 1):
        if (not isinstance(case, dict) or case.keys() - {'id', 'name', 'stages', 'expect', 'expect_dialog', 'cleanup', 'readback', 'probe', 'no_readback_reason'}
                or not isinstance(case.get('stages'), list) or not case['stages']):
            raise ValueError(f'第 {index} 个用例需要 stages，可附 id、name、expect、expect_dialog、cleanup、readback、probe、no_readback_reason')
        if 'probe' in case and type(case['probe']) is not bool:
            raise ValueError(f'第 {index} 个用例 probe 需要布尔值')
        no_readback_reason = case.get('no_readback_reason')
        if no_readback_reason is not None and (
                not isinstance(no_readback_reason, str) or not no_readback_reason.strip()
                or len(no_readback_reason) > 300):
            raise ValueError(f'第 {index} 个用例 no_readback_reason 需要不超过 300 字符的非空说明')
        name = case.get('name') or f'case-{index}'
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise ValueError(f'第 {index} 个用例 name 需要不超过 120 字符')
        ident = case.get('id') or f'case-{index}'
        if not isinstance(ident, str) or not ident.strip() or len(ident) > 80 or not ident.isprintable():
            raise ValueError(f'第 {index} 个用例 id 需要 1–80 个可打印字符')
        if ident in seen:
            raise ValueError(f'用例 id 重复：{ident}')
        seen.add(ident)
        stages = _apply_final_expect(case['stages'], case.get('expect'), case.get('expect_dialog'))
        try:
            steps = prepare_flow(stages, allow_writes)
        except ValueError as exc:
            raise ValueError(f'用例「{ident}」{name.strip()}：{exc}') from None
        total += steps
        cleanup = case.get('cleanup')
        if cleanup is not None:
            if not isinstance(cleanup, list) or not 1 <= len(cleanup) <= 50:
                raise ValueError(f'第 {index} 个用例 cleanup 需要 1–50 个动作')
            prepare(cleanup, allow_writes)
        readback = case.get('readback')
        if readback is not None:
            if isinstance(readback, dict):
                readback = [readback]
            if not isinstance(readback, list) or not 1 <= len(readback) <= 8:
                raise ValueError(f'第 {index} 个用例 readback 需要对象或 1–8 个对象')
            from .contracts import validate_network
            normalize = []
            for spec in readback:
                if not isinstance(spec, dict):
                    raise ValueError('readback 每项需要 response 条件')
                spec = dict(spec)
                spec['method'] = spec.get('method', 'GET').upper()
                if spec['method'] not in ('GET', 'HEAD'):
                    raise ValueError('readback 只允许 GET 或 HEAD')
                if not any(key in spec for key in ('json', 'schema', 'response_contains')):
                    raise ValueError('readback 需要 json、schema 或 response_contains 字段断言；'
                                     '例如 {"method":"GET","path_exact":"/api/x","status":200,"response_contains":"成功"}')
                validate_network('response', spec)
                normalize.append(spec)
            readback = normalize
        prepared.append({'id': ident, 'name': name.strip(), 'stages': stages, 'steps': steps,
                         'cleanup': cleanup, 'readback': readback, 'probe': bool(case.get('probe')),
                         'no_readback_reason': no_readback_reason})
    if total > 300:
        raise ValueError('套件展开后最多 300 步')
    return prepared


async def run_flow(eng, stages, allow_writes=False, *, record=None, expect=None, expect_dialog=None):
    stages = _apply_final_expect(stages, expect, expect_dialog)
    total = prepare_flow(stages, allow_writes)
    stages = expand_stages(stages)
    rows = []
    assertions = []
    expected_interactions = 0
    messages, errors, dialogs, fields, controls = [], [], [], [], []
    completed = 0
    flow_mark = eng.mark()
    for stage_index, stage in enumerate(stages, 1):
        mark = eng.mark()
        result = await execute_until(eng, stage['actions'], allow_writes)
        completed += result['completed']
        expected_interactions += result.get('expected_interactions', 0)
        for assertion in result.get('assertions', []):
            assertion['id'] = f's{stage_index}-{assertion["id"]}'
            assertion['stage'] = stage_index
            assertions.append(assertion)
        delta = result.get('ui_delta', {})
        for target, key in ((messages, 'messages'), (errors, 'errors'), (dialogs, 'dialogs'),
                            (fields, 'changed_fields'), (controls, 'changed_controls')):
            for item in delta.get(key, []):
                if item not in target:
                    target.append(item)
        row = {'name':stage['name'], **{k: result[k] for k in ('status','completed','writes','ms','observations','checks')}}
        row.update({k: result[k] for k in ('page', 'ui_delta', 'network_delta', 'pause', 'assertions', 'cursor') if k in result})
        rows.append(row)
        if result['reason']:
            row.update(reason=result['reason'], detail=result['detail'], events=result['events'])
            if record:
                record(result)
            break
        if 'evidence' in stage:
            evidence = eng.network(mark, **stage['evidence'])
            if evidence.get('state')=='pending':
                for _ in range(10):
                    await asyncio.sleep(.05)
                    evidence = eng.network(mark, **stage['evidence'],request_id=evidence['request_id'])
                    if evidence.get('state')!='pending':
                        break
            row['evidence'] = evidence
            if evidence.get('state') != 'ready' or any(f.get('missing') or f.get('redacted') or f.get('truncated')
                                                      for f in evidence['fields'].values()):
                row.update(status='paused', reason='incomplete_evidence')
                if record:
                    record({**result,'status':'paused','reason':'incomplete_evidence'})
                break
        if record:
            record(result)
    pause = rows[-1].get('pause')
    if pause is None and rows[-1].get('reason'):
        pause = pause_summary(rows[-1]['reason'], rows[-1].get('detail'), completed, total)
    page = rows[-1].get('page') or {}
    page['changed'] = any(row.get('page', {}).get('changed') for row in rows)
    return {'status':rows[-1]['status'], 'planned':total, 'completed':completed,
            'actions_completed':completed, 'actions_total':total, 'stages':rows,
            'reason':rows[-1].get('reason'), 'detail':rows[-1].get('detail'),
            'writes':sum(row.get('writes',0) for row in rows),
            'assertions':assertions, 'expected_interactions':expected_interactions, 'page':page,
            'ui_delta':{'messages':messages, 'errors':errors, 'dialogs':dialogs,
                        'changed_fields':fields, 'changed_controls':controls},
            'network_delta':network_delta(eng, flow_mark), 'pause':pause,
            'remaining_stages':len(stages)-len(rows), 'state':eng.live.state, 'cursor':eng.live.cursor}
