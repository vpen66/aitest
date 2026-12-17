"""执行结果的紧凑语义摘要。只保留脱敏后的页面信号和无请求内容的网络元数据。"""
from collections import OrderedDict
import re
from urllib.parse import urlsplit


SENSITIVE = re.compile(
    r'password|passcode|pwd|secret|token|api.?key|app.?key|access.?key|private.?key|'
    r'authorization|credential|one-time-code|cc-number|cc-csc|密码|口令|密钥|私钥|验证码|令牌|身份证',
    re.I,
)


def safe_value(value, depth=0):
    """限制断言/实际值的大小并脱敏敏感键；报告不保存请求体或凭据。"""
    if depth > 5:
        return '[truncated]'
    if isinstance(value, dict):
        out = {}
        for key, item in list(value.items())[:30]:
            name = str(key)
            out[name] = '[redacted]' if SENSITIVE.search(name) else safe_value(item, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [safe_value(item, depth + 1) for item in list(value)[:30]]
    if isinstance(value, str):
        return value[:300]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:300]


def request_outcome(record):
    status = record.get('status')
    if record.get('blocked'):
        return 'blocked'
    if not record.get('finished') or record.get('network_error') or status is None:
        return 'unknown'
    if 200 <= status < 300:
        return 'http_success'
    if 400 <= status < 500:
        return 'http_rejected'
    if status >= 500:
        return 'http_error'
    return 'http_other'


def request_summary(record):
    return {
        'request_id': record.get('id'),
        'method': record.get('method'),
        'path': urlsplit(record.get('url') or '').path[:240],
        'status': record.get('status'),
        'outcome': request_outcome(record),
        'finished': bool(record.get('finished')),
        'ms': record.get('ms'),
    }


def network_delta(eng, mark, limit=20):
    """返回观察窗口内的请求元数据；相同 request_id 只出现一次。"""
    try:
        records = eng.since(mark)
    except (AttributeError, TypeError):
        records = []
    unique = OrderedDict()
    for record in records:
        key = record.get('id') or (record.get('method'), record.get('url'), record.get('status'))
        if key not in unique:
            unique[key] = request_summary(record)
    requests = list(unique.values())
    writes = [row for row in requests if str(row.get('method', '')).upper() not in ('GET', 'HEAD', 'OPTIONS')]
    return {'requests': requests[:limit], 'writes': writes[:limit],
            'truncated': max(0, len(requests) - limit), 'total': len(requests)}


def page_delta(before, after, events):
    before = before or {}
    after = after or {}
    changed = any(before.get(key) != after.get(key) for key in ('url', 'title', 'route'))
    if any(event.get('kind') in ('navigation', 'route') for event in events or []):
        changed = True
    if any(event.get('kind') == 'state' and set(event.get('changes', {})) & {'url', 'title', 'route'}
           for event in events or []):
        changed = True
    url = after.get('url') or ((after.get('origin') or '') + (after.get('route') or ''))
    return {'url': url[:500], 'title': after.get('title', ''), 'changed': changed}


def ui_delta(before, after, events):
    before = before or {}
    after = after or {}
    events = events or []
    messages, errors, fields = [], [], []

    def add(pool, value, limit=8):
        text = str(value or '').strip()
        if text and text not in pool:
            pool.append(text[:240])
            del pool[limit:]

    for key in ('messages', 'notices'):
        for value in after.get(key) or []:
            add(messages, value)
    for event in events:
        if event.get('kind') == 'notice':
            add(messages, event.get('text'))
        elif event.get('kind') == 'validation_error':
            add(errors, event.get('text'))
        elif event.get('kind') == 'input':
            for label in event.get('fields') or []:
                add(fields, label)
        elif event.get('kind') == 'state':
            changes = event.get('changes') or {}
            for label in changes.get('fields') or []:
                if label not in (before.get('fields') or []):
                    add(fields, label)
    for value in after.get('errors') or []:
        add(errors, value)
    dialogs = []
    if after.get('layer_open', bool(after.get('layer'))):
        dialogs.append({'title': str(after.get('layer') or '')[:160], 'open': True})
    changed_controls = sorted({
        key for event in events if event.get('kind') == 'state'
        for key in (event.get('changes') or {})
        if key not in ('errors', 'notices', 'messages', 'fields')
    })
    return {'messages': messages, 'errors': errors, 'dialogs': dialogs,
            'changed_fields': [{'label': label} for label in fields[:16]],
            'changed_controls': changed_controls}


def pause_summary(reason, detail, completed, planned, writes=0):
    if not reason:
        return None
    if reason == 'validation_error' and not writes:
        category = 'recoverable_business_error'
    elif writes and reason in ('network_error', 'unknown_state', 'overflow', 'not_ready', 'render_blocked'):
        category = 'recoverable_business_error'
    elif reason in ('unexpected_dialog', 'expect', 'wait_for', 'tree_mismatch', 'state_changed',
                    'baseline_mismatch', 'write_mismatch', 'incomplete_evidence', 'readback_failed'):
        category = 'recoverable_business_error'
    else:
        category = 'unexpected_runtime_error'
    return {'reason': reason, 'classification': category,
            'completed': completed, 'planned': planned,
            'detail': safe_value(detail) if detail is not None else None}


def assertion_record(index, step, expected, actual, ok, cursor, request_ids, reason=None, status=None):
    if status is not None:
        ok = True if status == 'passed' else False if status == 'failed' else None
    return {
        'id': f'a{index}',
        'step': step,
        'expected': safe_value(expected),
        'actual': safe_value(actual),
        'status': status or ('passed' if ok else 'failed'),
        'ok': None if status in ('not_evaluated', 'blocked') else bool(ok),
        'cursor': cursor,
        'request_ids': list(dict.fromkeys(request_ids)),
        'failure': str(reason)[:300] if reason else None,
    }


def select_actual(snapshot, expected):
    """只保留断言涉及的实际值，避免把整页 dump 放入报告。"""
    if not isinstance(snapshot, dict):
        return {}
    out = {}
    for key in expected or {}:
        if key in snapshot:
            out[key] = snapshot[key]
        if key == 'rows':
            table = snapshot.get('table')
            if isinstance(table, dict):
                out['rows'] = table.get('rowCount')
        elif key == 'columns':
            table = snapshot.get('table')
            if isinstance(table, dict):
                out['columns'] = table.get('columns')
        elif key == 'field':
            fields = ((snapshot.get('layer') or {}).get('fields')
                      or (snapshot.get('form') or {}).get('fields') or [])
            selected = {}
            for label, condition in (expected.get('field') or {}).items():
                hits = [field for field in fields if field.get('label') == label]
                wanted = list(condition) if isinstance(condition, dict) else ['value']
                selected[label] = ({k: hits[0].get(k) for k in wanted} if len(hits) == 1
                                   else {'matches': len(hits)})
            out['fields'] = selected
        elif key == 'error' and 'errors' in snapshot:
            out['errors'] = snapshot['errors']
    if 'errors' in snapshot and 'errors' not in out and any(
            key in expected for key in ('validation', 'error')):
        out['errors'] = snapshot['errors']
    return out


def network_actual(eng, mark, expected):
    """只保留命中请求的标识和状态，不把响应体或查询串带入断言记录。"""
    spec = expected.get('response') if isinstance(expected, dict) else None
    if not isinstance(spec, dict):
        spec = expected.get('request') if isinstance(expected, dict) else None
    if not isinstance(spec, dict):
        return {}
    try:
        records = list(reversed(eng.since(mark)))
    except (AttributeError, TypeError):
        records = []
    fallback = None
    for record in records:
        if spec.get('method') and record.get('method') != str(spec['method']).upper():
            continue
        path = urlsplit(record.get('url') or '').path
        if spec.get('path_exact') and path != spec['path_exact']:
            continue
        if spec.get('path') and path != spec['path']:
            continue
        if spec.get('origin') and record.get('url', '').split('/')[0:3] != spec['origin'].split('/')[0:3]:
            continue
        value = {'request_id': record.get('id'), 'method': record.get('method'), 'path': path,
                 'status': record.get('status'), 'outcome': request_outcome(record)}
        if spec.get('status') is None or record.get('status') == spec['status']:
            return value
        if fallback is None:
            fallback = value
    return fallback or {}


def merge_network(parts, limit=20):
    """合并各阶段网络摘要并按 request_id 去重。"""
    rows = OrderedDict()
    for part in parts:
        for row in (part or {}).get('requests', []):
            key = row.get('request_id') or (row.get('method'), row.get('path'), row.get('status'))
            if key not in rows:
                rows[key] = row
    requests = list(rows.values())
    writes = [row for row in requests if str(row.get('method', '')).upper() not in ('GET', 'HEAD', 'OPTIONS')]
    return {'requests': requests[:limit], 'writes': writes[:limit], 'total': len(requests),
            'truncated': max(0, len(requests) - limit)}


def merge_unique(values):
    out = []
    for value in values:
        if value not in out:
            out.append(value)
    return out


PLAN_ALWAYS = {'status', 'completed', 'planned', 'reason', 'detail', 'pause', 'name', 'ms'}
PLAN_PARTS = {
    'page': ('page',), 'ui': ('ui_delta',), 'network': ('network_delta',),
    'table': ('table_diff', 'table'), 'assertions': ('assertions', 'checks', 'expected_interactions'),
    'readback': ('readback',), 'evidence': ('evidence',), 'state': ('state', 'events', 'since', 'cursor'),
}


def project_plan(result, include):
    """include 只能裁剪扩展字段；紧凑核心摘要始终保留，避免验证信息被误裁掉。"""
    if not include:
        return result
    wanted = set(PLAN_ALWAYS) | {'page', 'ui_delta', 'network_delta', 'assertions', 'checks',
                                 'expected_interactions', 'readback', 'evidence'}
    for name in include:
        wanted.update(PLAN_PARTS.get(name, ()))
    visible = {key: value for key, value in result.items() if key in wanted or key.startswith('actions_') or
               key in ('case_id', 'verification', 'sequence')}
    if 'stages' in result:
        stages = []
        for stage in result['stages']:
            row = {key: value for key, value in stage.items() if key in wanted or
                   key in ('name', 'status', 'completed', 'planned', 'reason', 'detail', 'ms', 'writes')}
            stages.append(row)
        visible['stages'] = stages
    if 'assertions' in wanted:
        visible['assertions'] = result.get('assertions', [])
    return visible
