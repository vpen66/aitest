"""将多段预先授权的页面操作、检查和网络回读合并到一次调用。"""
import asyncio
from .executor import execute_until, prepare
from .observations import checkbox_specs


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
    stages = expand_stages(stages)
    for index, stage in enumerate(stages, 1):
        if (not isinstance(stage, dict) or stage.keys() - {'name', 'actions', 'evidence'}
                or not isinstance(stage.get('name'), str) or not stage['name'].strip()):
            raise ValueError(f'第 {index} 段需要 name 和 actions，可附 evidence')
        total += len(prepare(stage.get('actions'), allow_writes))
        if 'evidence' in stage:
            from .network_fields import response_fields
            spec = stage['evidence']
            if not isinstance(spec, dict) or spec.keys() - {'path','method','status','fields','origin','view'}:
                raise ValueError('evidence 需要 path 和 fields，或 view=schema')
            response_fields([], **spec)
    if total > 100:
        raise ValueError('流程展开后最多 100 步')
    return total


async def run_flow(eng, stages, allow_writes=False, *, record=None):
    total = prepare_flow(stages, allow_writes)
    stages = expand_stages(stages)
    rows = []
    completed = 0
    for stage in stages:
        mark = eng.mark()
        result = await execute_until(eng, stage['actions'], allow_writes)
        completed += result['completed']
        row = {'name':stage['name'], **{k: result[k] for k in ('status','completed','writes','ms','observations','checks')}}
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
    return {'status':rows[-1]['status'], 'planned':total, 'completed':completed, 'stages':rows,
            'remaining_stages':len(stages)-len(rows), 'state':eng.live.state, 'cursor':eng.live.cursor}
