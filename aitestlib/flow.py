"""将多段预先授权的页面操作、检查和网络回读合并到一次调用。"""
from .executor import execute_until, prepare


def prepare_flow(stages, allow_writes=False):
    if not isinstance(stages, list) or not 1 <= len(stages) <= 12:
        raise ValueError('stages 需要 1–12 段')
    total = 0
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
    rows = []
    completed = 0
    for stage in stages:
        mark = eng.mark()
        result = await execute_until(eng, stage['actions'], allow_writes)
        if record:
            record(result)
        completed += result['completed']
        row = {'name':stage['name'], **{k: result[k] for k in ('status','completed','writes','ms','observations')}}
        rows.append(row)
        if result['reason']:
            row.update(reason=result['reason'], detail=result['detail'], events=result['events'])
            break
        if 'evidence' in stage:
            evidence = eng.network(mark, **stage['evidence'])
            row['evidence'] = evidence
            if evidence.get('state') != 'ready' or any(f.get('missing') or f.get('redacted') or f.get('truncated')
                                                      for f in evidence['fields'].values()):
                row.update(status='paused', reason='incomplete_evidence')
                break
    return {'status':rows[-1]['status'], 'planned':total, 'completed':completed, 'stages':rows,
            'remaining_stages':len(stages)-len(rows), 'state':eng.live.state, 'cursor':eng.live.cursor}
