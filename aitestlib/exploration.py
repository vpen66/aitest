"""自由探索的结构化证据。只保存检查种类、结果和证据引用，不保存输入内容。"""
from collections import Counter
import asyncio
from itertools import zip_longest

from .query_ui import query_ui


class Exploration:
    def __init__(self):
        self.entries = []
        self.evidence = {}

    def record(self, name, case_id, result):
        key = case_id or f'auto-{len(self.entries)+1:04d}'
        stages = result.get('stages',[result])
        checks = [dict(c,stage=i) for i,stage in enumerate(stages,1) for c in stage.get('checks',[])]
        assertions = []
        for stage_index, stage in enumerate(stages,1):
            source = stage.get('assertions')
            if source is None:
                source = [check for check in stage.get('checks',[]) if 'ok' in check]
            for item in source:
                row = dict(item)
                row['stage'] = stage_index
                if row.get('id'):
                    if not row['id'].startswith(key + ':'):
                        row['id'] = f'{key}:{row["id"]}'
                else:
                    row['id'] = f'{key}:s{stage_index}-a{len(assertions)+1}'
                row.setdefault('status','passed' if row.get('ok') is True else
                               'failed' if row.get('ok') is False else 'not_evaluated')
                assertions.append(row)
        evidence_meta = [dict(item) for item in result.get('evidence',[]) if isinstance(item, dict)]
        evidence = [item.get('saved') if isinstance(item, dict) else item for item in result.get('evidence',[])]
        evidence = [item for item in evidence if item]
        for row in assertions:
            if evidence:
                row['evidence'] = list(dict.fromkeys([*row.get('evidence',[]), *evidence]))
        reason = stages[-1].get('reason')
        status = 'observed'
        if name=='field_validation':
            checks = [{k:c[k] for k in ('index','expect','classification','ok')} for c in result['cases']]
            status = 'verified' if result['status']=='passed' else 'review'
            assertions = [{'id': f'{key}:fv{c["index"]}', 'stage': 1, 'step': c['index'],
                           'expected': c.get('expect'), 'actual': c.get('classification'),
                           'status': 'passed' if c['ok'] else 'failed', 'ok': c['ok']}
                          for c in checks]
        elif result['status']!='completed':
            status = 'paused'
        elif (assertions and all(c.get('ok') for c in assertions) and assertions[-1]['stage']==len(stages)
              and assertions[-1].get('step') and assertions[-1]['step']==stages[-1].get('completed')):
            status = 'verified'
        row = {'id':key,'tool':name,'status':status,'checks':checks,'reason':reason,
               'assertions':assertions, 'pause':stages[-1].get('pause'),
               'expected_interactions':result.get('expected_interactions',0),
               'writes':result.get('readback',{}).get('writes',sum(s.get('writes',0) for s in stages)),
               'request_ids':[r['request_id'] for r in result.get('readback',{}).get('requests',[])],
               'table':result.get('readback',{}).get('table'), 'cursor':result.get('cursor')}
        if evidence:
            row['evidence'] = evidence
        if evidence_meta:
            row['evidence_details'] = evidence_meta
        self.entries.append(row)
        result.update(case_id=key,verification=status)

    def summary(self, *, full=False):
        counts = Counter(row['status'] for row in self.entries)
        assertions = [item for row in self.entries for item in row.get('assertions',[])]
        pauses = Counter((row.get('pause') or {}).get('classification')
                         for row in self.entries if row.get('pause'))
        rows = self.entries if full else self.entries[-10:]
        return {'runs':len(self.entries),'outcomes':dict(counts),
                'assertions':{'total':len(assertions),
                              'passed':sum(item.get('ok') is True for item in assertions),
                              'failed':sum(item.get('ok') is False for item in assertions),
                              'not_evaluated':sum(item.get('status') == 'not_evaluated' for item in assertions),
                              'blocked':sum(item.get('status') == 'blocked' for item in assertions)},
                'pause_classes':dict(pauses),
                'expected_interactions':sum(row.get('expected_interactions',0) for row in self.entries),
                'needs_review':list(dict.fromkeys(row['id'] for row in self.entries
                                                 if row['status'] in ('paused','review'))),
                'entries':rows,'truncated':len(rows)<len(self.entries), 'evidence':self.evidence}


async def table_snapshot(eng):
    """只读附加观察，采集失败不改变已执行的动作结果。"""
    if not getattr(eng,'conn',None):
        return None
    try:
        # 一次 CDP 取当前页面主表。只把比较后的行号与列号放入报告。
        data = await asyncio.wait_for(eng.ev('window.__ait?.tableRows({scope:"page",limit:50,query:""})'),.65)
        if (isinstance(data,dict) and data.get('count')==1 and type(data.get('rowCount')) is int
                and isinstance(data.get('rows'),list) and all(isinstance(row,list) for row in data['rows'])):
            return data
    except Exception:
        pass
    return None


def table_diff(before, after):
    if not before or not after:
        return None
    old,new = before['rows'],after['rows']
    cells = []
    for i,(left,right) in enumerate(zip(old,new),1):
        if left != right:
            cells.append({'row':i,'columns':[j for j,(a,b) in enumerate(zip_longest(left,right),1) if a!=b]})
    return {'before':before['rowCount'],'after':after['rowCount'],
            'changed':before['rowCount'] != after['rowCount'] or bool(cells),
            'rows':cells[:10], 'changed_positions':cells[:10],
            'truncated':len(cells)>10 or before['rowCount']>len(old) or after['rowCount']>len(new)}


async def readback(eng, mark, before, execution):
    after = await table_snapshot(eng)
    from .result_summary import network_delta
    delta = network_delta(eng, mark)
    requests = delta['requests'][:10]
    result = {'requests':requests, 'request_ids':[r['request_id'] for r in requests if r.get('request_id')],
              'request_count':len(eng.since(mark)), 'writes':len(eng.writes_since(mark)), 'fields':{}}
    if diff := table_diff(before,after):
        result['table'] = diff
    if execution['status'] == 'completed' and result['writes']:
        result['status'] = 'pending'
    elif execution['status'] == 'completed':
        result['status'] = 'observed'
    if execution['status']=='paused':
        stages = execution.get('stages',[execution])
        stage = stages[-1]
        reason = stage.get('reason')
        hints = {'validation_error':'检查错误与必填项，修正字段后仅发送剩余动作',
                 'unexpected_dialog':'核对当前弹层内容和按钮，已有弹层无需再次打开',
                 'unknown_state':'按候选项的完整路径、行或区域消除歧义',
                 'tree_mismatch':'用候选 path 和当前勾选状态重新定位',
                 'network_error':'核对响应状态和业务提示，预期拒绝按证据记录',
                 'incomplete_evidence':'按 request_id 查询已捕获的响应，不重复触发请求'}
        advice = {'stage':len(stages),'completed_in_stage':stage['completed'],
                  'next':hints.get(reason,'核对当前状态，使用 check 补验结果')}
        if result['writes']:
            advice['first'] = '已观察到非只读请求，先只读回查结果，不重复提交'
        if reason in ('validation_error','unexpected_dialog','unknown_state','tree_mismatch','render_blocked'):
            try:
                advice['ui'] = await asyncio.wait_for(query_ui(eng,include=['validation','dialogs','buttons','tree'],limit=12),1)
            except (asyncio.TimeoutError,RuntimeError,OSError):
                advice['ui_unavailable'] = True
        result['recovery'] = advice
    return result
