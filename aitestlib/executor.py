"""短计划只执行一次。遇到计划外状态，把控制权交还调用者。"""
import asyncio
import math
import re
import time

from .actions import execute_action
from .contracts import candidates
from .query_ui import query_options, query_ui
from .observations import _condition_keys, _choice_expected, checkbox_specs, observe, validate_tree
from .navigation import _KEY_CODES
from .result_summary import (assertion_record, network_actual, network_delta, page_delta,
                             pause_summary, select_actual, ui_delta)


ACTIONS = {'click', 'hover', 'fill', 'select', 'press', 'esc', 'submit', 'cancel', 'switch', 'radio', 'paginate',
           'query_ui', 'check', 'goto', 'reload', 'checkbox', 'open_dialog', 'expect_rejection','tree_check','drag'}
ROLES = ('button', 'link', 'tab', 'menuitem', 'option', 'combobox', 'textbox', 'checkbox', 'radio', 'row', 'switch')


def locator(target):
    allowed = {'text', 'role', 'scope', 'row', 'row_exact', 'context', 'selector', 'exact', 'candidate_id'}
    if target.keys() - allowed or not (target.get('text') or target.get('selector') or target.get('candidate_id')):
        raise ValueError('请提供 text、selector 或 candidate_id。同名目标可用 role、row、scope 或 context 限定，不支持 first')
    if 'candidate_id' in target and (not isinstance(target['candidate_id'], str) or not target['candidate_id'].strip()):
        raise ValueError('candidate_id 需要非空字符串，来自上一次 ambiguous 的候选列表')
    for key in target.keys() & {'text', 'row', 'selector'}:
        if not isinstance(target[key], str) or not target[key].strip():
            raise ValueError(f'{key} 需要非空文字')
    if 'role' in target and target['role'] not in ROLES:
        raise ValueError(f'role 支持 {ROLES}')
    if target.get('scope', 'auto') not in ('auto', 'page', 'layer'):
        raise ValueError('scope 支持 auto、page、layer')
    if any(type(target[k]) is not bool for k in target.keys() & {'exact', 'row_exact'}):
        raise ValueError('exact 和 row_exact 需要布尔值')
    if 'row_exact' in target and 'row' not in target:
        raise ValueError('row_exact 需要 row')
    if 'context' in target:
        path = target['context']
        if not isinstance(path, list) or not path or any(not isinstance(k, str) or not k.strip() for k in path):
            raise ValueError('context 需要非空 CSS 选择器数组')
    return {'scope': 'auto', **target, 'strict': True}


def error_texts(spec):
    if 'error' not in spec:
        return []
    value = spec['error']
    values = value if isinstance(value, list) else [value]
    if not values or any(not isinstance(s, str) or not s.strip() for s in values):
        raise ValueError('error 需要明确的报错文本或非空文本列表')
    return [s.strip() for s in values]


def _safe_recovery_action(name, arg):
    if name in ('fill', 'select', 'checkbox', 'radio', 'switch', 'tree_check',
                'cancel', 'esc', 'query_ui', 'check', 'goto', 'reload'):
        return True
    if name == 'press' and str(arg).strip().lower() == 'escape':
        return True
    if name == 'click' and isinstance(arg, dict):
        text = re.sub(r'\s+', '', str(arg.get('text') or ''))
        return text in {'取消', '放弃', '放弃修改', '确认放弃', '继续编辑', '关闭',
                        '关闭弹窗', '返回', '返回列表', '重置'}
    return False


def _normalize_validation(condition):
    if 'validation' not in condition:
        return False
    spec = condition.pop('validation')
    if (not isinstance(spec, dict) or spec.keys() - {'field', 'state', 'message', 'error'}
            or spec.get('state', 'invalid') not in ('invalid', 'valid')):
        raise ValueError('expect.validation 需要 state=invalid|valid，可附 field 和 message')
    state = spec.get('state', 'invalid')
    field = spec.get('field')
    message = spec.get('message', spec.get('error'))
    if field is not None and (not isinstance(field, str) or not field.strip()):
        raise ValueError('expect.validation.field 需要非空字段名')
    if message is not None and (not isinstance(message, str) or not message.strip()):
        raise ValueError('expect.validation.message 需要非空错误文本')
    if state == 'valid' and message:
        raise ValueError('expect.validation 的 valid 状态不接受错误文案')
    if state == 'invalid' and not field and not message:
        raise ValueError('expect.validation 需要 field 或 message')
    if field:
        fields = condition.setdefault('field', {})
        if not isinstance(fields, dict):
            raise ValueError('field 条件需要字段对象')
        current = fields.get(field, {})
        if not isinstance(current, dict):
            raise ValueError('field 条件冲突')
        current = dict(current)
        current['invalid'] = state == 'invalid'
        if message:
            current['error'] = message
        fields[field] = current
    if message:
        previous = error_texts(condition)
        condition['error'] = [*previous, message] if previous else message
    return True


def attach_expectations(actions, expect=None, expect_dialog=None):
    """把工具调用顶层的最终预期附到最后一步，保持逐动作 expect 完全兼容。"""
    if expect is None and expect_dialog is None:
        return actions
    if not isinstance(actions, list) or not actions or not isinstance(actions[-1], dict):
        raise ValueError('顶层 expect/expect_dialog 需要非空 actions 列表')
    updated = list(actions)
    last = dict(updated[-1])
    if expect is not None:
        if not isinstance(expect, dict) or not expect or last.get('expect'):
            raise ValueError('顶层 expect 需要非空对象，且最后一步尚未单独声明 expect')
        last['expect'] = expect
    if expect_dialog is not None:
        if last.get('expect_dialog'):
            raise ValueError('最后一步已声明 expect_dialog')
        last['expect_dialog'] = expect_dialog
    updated[-1] = last
    return updated


def prepare(actions, allow_writes):
    if type(allow_writes) is not bool or not isinstance(actions, list) or not 1 <= len(actions) <= 50:
        raise ValueError('需要 1–50 个动作，allow_writes 必须是布尔值')
    steps = []
    for i, item in enumerate(actions, 1):
        if isinstance(item,dict):
            item = item.copy()
            expected_interaction = False
            validation_declared = False
            for key in ('wait_for','check','expect'):
                if not isinstance(item.get(key),dict):
                    continue
                condition = item[key].copy()
                if _normalize_validation(condition):
                    expected_interaction = True
                    validation_declared = True
                if key in ('wait_for', 'expect') and (
                        condition.get('error') or
                        ('layer' in condition and condition['layer'] is not False)):
                    expected_interaction = True
                if 'layer_open' in condition:
                    if type(condition['layer_open']) is not bool or 'layer' in condition:
                        raise ValueError('layer_open 需要布尔值，不能与 layer 同传')
                    condition['layer'] = condition.pop('layer_open')
                if 'layer' in condition and condition['layer'] is None:
                    raise ValueError('layer 请传 true、false 或弹层标题，未执行动作')
                item[key] = condition
            if isinstance(item.get('goto'),str) and item['goto'].startswith('#/') and 'wait_for' not in item:
                item['wait_for'] = {'route':item['goto']}
        if isinstance(item, dict) and 'wait_for' in item and item.keys() <= {'wait_for', 'timeout'}:
            if steps and steps[-1][0] not in ('check', 'query_ui') and 'wait_for' not in steps[-1][2]:
                name, arg, previous, timeout = steps.pop()
                item = {**previous, name: arg, **item}
                if name in ('click', 'hover'):
                    item[name] = {k: v for k, v in arg.items() if k != 'strict'}
            else:
                item = {'check': item['wait_for'], 'timeout': item.get('timeout', 3)}
        if not isinstance(item, dict) or item.keys() - ACTIONS - {'wait_for', 'expect', 'expect_dialog', 'timeout'} or len(item.keys() & ACTIONS) != 1:
            actual = sorted(item) if isinstance(item, dict) else type(item).__name__
            hint = ('；wait_for 不能单独作为动作，只等待/核对请写 {"check":{"text":"..."}}'
                    if isinstance(item, dict) and 'wait_for' in item and not (item.keys() & ACTIONS) else '')
            raise ValueError(f'第 {i} 步需要一个受支持的动作，可附 wait_for、expect、expect_dialog 和 timeout；'
                             f'实际键 {actual}{hint}；每个动作恰一个动作键，例如 {{"click":"保存"}} 或 {{"check":{{"text":"新增成功"}}}}')
        name = next(iter(item.keys() & ACTIONS))
        arg = item[name]
        if expected_interaction:
            item['_expected_interaction'] = True
        if validation_declared:
            item['_allow_extra_errors'] = True
        if 'expect_dialog' in item:
            item['_expected_interaction'] = True
            dialog = item['expect_dialog']
            if (not isinstance(dialog, dict) or dialog.keys() - {'title', 'action'}
                    or not isinstance(dialog.get('title'), str) or not dialog['title'].strip()
                    or ('action' in dialog and (not isinstance(dialog['action'], str) or not dialog['action'].strip()))):
                raise ValueError('expect_dialog 需要 title，可附 action（预期弹层内的按钮）')
            wait = item.setdefault('wait_for', {})
            if not isinstance(wait, dict) or ('layer' in wait and wait['layer'] != dialog['title']):
                raise ValueError('expect_dialog.title 与 wait_for.layer 冲突')
            wait['layer'] = dialog['title']
            item['_dialog_action'] = dialog.get('action')
        if name=='tree_check':
            validate_tree(arg,action=True)
        if name=='drag':
            if not isinstance(arg,dict) or set(arg)!={'from','to'} or not (item.get('wait_for') or item.get('expect')):
                raise ValueError('drag 需要 from、to 和结果条件，如 wait_for.table.order')
            arg = [locator(v if isinstance(v,dict) else {'text':v}) for v in (arg['from'],arg['to'])]
        if name in ('open_dialog', 'expect_rejection'):
            if not isinstance(arg, dict) or 'wait_for' in item:
                raise ValueError(f'{name} 需要对象，等待条件由动作生成')
            if name == 'open_dialog':
                if arg.keys() - {'action','row','title','role','scope','context','selector'} or not isinstance(arg.get('title'),str) or not arg['title'].strip():
                    raise ValueError('open_dialog 需要 action 和 title，可附 row、role、scope、context')
                target = {k:v for k,v in arg.items() if k not in ('title','action')}
                target['text'] = arg.get('action')
                condition = {'layer':arg['title']}
            else:
                if not allow_writes or arg.keys() - {'action','response','error','unchanged'}:
                    raise ValueError('expect_rejection 需要 allow_writes 和具体的 action、response、error、unchanged')
                spec = arg.get('response')
                if not isinstance(spec,dict) or not spec.get('path_exact') or type(spec.get('status')) is not int or not 400 <= spec['status'] < 500:
                    raise ValueError('拒绝路径需要 response.method、path_exact、4xx status')
                if not isinstance(arg.get('unchanged'),dict) or not arg['unchanged']:
                    raise ValueError('unchanged 需要可在操作前后核对的条件，如 {"rows":1}')
                if _condition_keys(arg['unchanged']) - {'rows','layer_rows','table','field','checkbox','switch','radio','text'}:
                    raise ValueError('unchanged 仅支持可观察的页面业务条件')
                condition = {'response':spec,'error':arg.get('error')}
                target = arg.get('action')
            item = {**item, 'wait_for':condition}
            name, arg = 'click', target
        if name == 'goto' and (not isinstance(arg, str) or not arg.strip() or not arg.startswith('#/')
                               or not isinstance(item.get('wait_for'), dict) or not item['wait_for'].get('route')):
            hint = ''
            if isinstance(arg, str) and '#/' in arg and arg.startswith(('http://', 'https://', '/')):
                hint = f'；请去掉来源前缀，改传 "#/{arg.split("#/", 1)[1]}"'
            raise ValueError('短计划 goto 仅支持站内哈希路由，示例 {"goto":"#/orders","wait_for":{"route":"#/orders"}}。'
                             f'其他导航使用 act 的 text{hint}')
        if name == 'submit' and not allow_writes:
            raise ValueError('submit 需明确 allow_writes=true。需清理时请用 run_scenario')
        if name in ('click', 'hover'):
            arg = locator(arg if isinstance(arg, dict) else {'text': arg})
        if name == 'query_ui':
            if not isinstance(arg, dict):
                raise ValueError('query_ui 需要对象')
            arg = query_options(**arg)
        if name == 'check':
            if not isinstance(arg, dict) or not arg or 'wait_for' in item:
                raise ValueError('check 需要非空条件对象，不能再附 wait_for')
            item = {**item, 'wait_for': arg}
        if name == 'press' and (not isinstance(arg, str) or not arg.strip()):
            raise ValueError(f'第 {i} 步 {name} 需要非空文字')
        if name == 'press' and arg not in _KEY_CODES and arg != 'Shift+Tab':
            raise ValueError(f'第 {i} 步不支持该按键')
        if name in ('submit', 'cancel', 'esc') and arg is not None and not isinstance(arg, str):
            raise ValueError(f'第 {i} 步 {name} 需要文字或 null')
        if name in ('radio', 'switch'):
            _choice_expected(name, arg)
        if name == 'paginate' and arg not in ('next', 'prev') and (type(arg) is not int or arg < 1):
            raise ValueError('paginate 需要 next、prev 或正整数页码')
        if name in ('fill', 'select') and (not isinstance(arg, dict) or not arg or 'row' in arg
                                          or not all(isinstance(k, str) and k.strip() for k in arg)
                                          or not all(type(v) in (str, int, float) for v in arg.values())):
            raise ValueError(f'第 {i} 步 {name} 需要字段名到值的非空映射')
        for key in ('wait_for', 'expect'):
            if key in item:
                if not isinstance(item[key], dict) or not item[key]:
                    raise ValueError(f'第 {i} 步 {key} 需要非空条件对象')
                response = item[key].get('response')
                if isinstance(response, dict) and 'error' in response:
                    if 'error' in item[key] and item[key]['error'] != response['error']:
                        raise ValueError('response.error 和同级 error 文案冲突')
                    item = {**item, key:{**item[key], 'error':response['error'],
                                         'response':{k:v for k,v in response.items() if k != 'error'}}}
                _condition_keys(item[key])
                error_texts(item[key])
        timeout = item.get('timeout', 3)
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 30:
            raise ValueError('timeout 需大于 0 且不超过 30 秒')
        responses = [item[k]['response'] for k in ('expect', 'wait_for') if 'response' in item.get(k, {})]
        if any(400 <= r.get('status', 0) < 500 for r in responses):
            if (len(responses) != 1 or not responses[0].get('method', '').strip()
                    or not any(error_texts(item.get(k, {})) for k in ('wait_for', 'expect'))):
                raise ValueError('预期 4xx 需要唯一请求和页面提示，例如 {"wait_for":{"response":{"method":"PUT","path_exact":"/validate","status":400},"error":"金额无效"}}')
        if name == 'checkbox':
            cells = checkbox_specs(arg)
            for index, cell in enumerate(cells, 1):
                steps.append((name, cell, item if index == len(cells) else {}, timeout))
        elif name in ('fill', 'select'):
            # 按输入顺序逐字段执行，每个字段都受异常保护，组尾才检查整组条件。
            for index, (label, value) in enumerate(arg.items(), 1):
                steps.append((name, {label: value}, item if index == len(arg) else {}, timeout))
        else:
            steps.append((name, arg, item, timeout))
            dialog_action = item.get('_dialog_action')
            if dialog_action:
                steps.append(('click', locator({'text': dialog_action, 'scope': 'layer'}),
                              {'expect': {'layer': False}, 'timeout': timeout}, timeout))
        if len(steps) > 50:
            raise ValueError('按字段展开后最多 50 步')
    return steps


def expected_rejection(eng, event, expected, mark):
    spec = expected.get('response', {})
    status = spec.get('status', 0)
    if not (400 <= status < 500 and expected.get('error') and event.get('status') == status):
        return False
    hits = list(candidates(eng, spec, mark))
    return (len(hits) == 1 and hits[0].get('id') == event.get('id_ref') and hits[0].get('finished')
            and hits[0].get('status') == status and not hits[0].get('network_error') and not event.get('transport_error'))


def new_errors(event, previous):
    """状态快照中重复的旧文案不代表新校验。独立事件仍需核查。"""
    if event['kind'] == 'validation_error':
        return [event.get('text','')]
    return [s for s in event.get('changes',{}).get('errors',[]) if s not in previous]


def interrupted(eng, start, before, expected, allow_writes, mark):
    live = eng.live
    previous = before.get('errors', [])
    if start < live.seq - len(live.history):
        return 'overflow'
    for event in live.after(start):
        kind = event['kind']
        if kind == 'network_error' and expected_rejection(eng, event, expected, mark):
            continue
        if kind in ('network_error', 'overflow', 'dialog'):
            return kind
        if kind == 'request' and not allow_writes and event['method'] not in ('GET', 'HEAD', 'OPTIONS'):
            return 'unexpected_write'
        if kind == 'navigation' or kind == 'route' and not expected.keys() & {'route', 'route_not'}:
            return 'unexpected_navigation'
        delta = event.get('changes', {})
        errors = new_errors(event, previous)
        previous = delta.get('errors', previous)
        if expected.get('_correcting'):
            errors = [text for text in errors if text not in before.get('errors', [])]
        allowed_fields = set((expected.get('field') or {}).keys())
        unexpected = [text for text in errors
                      if not any(want in text for want in expected.get('error', []))
                      and text not in allowed_fields]
        if unexpected and not expected.get('_allow_extra_errors'):
            return 'validation_error'
        if 'origin' in delta and delta['origin'] != before.get('origin'):
            return 'unexpected_navigation'
        if 'route' in delta and not expected.keys() & {'route', 'route_not'}:
            return 'unexpected_navigation'
        if delta.get('layer_open') or delta.get('layer') or delta.get('layer_stack'):
            stack = before.get('layer_stack', [])
            if (expected.get('_closing') and len(stack)>1 and 'layer' not in expected
                    and delta.get('layer_stack') == stack[:-1]):
                continue
            want = expected.get('layer', False)
            title = delta.get('layer', live.state.get('layer', ''))
            if want is False or (isinstance(want, str) and title and want not in title):
                return 'unexpected_dialog'
    return None


async def execute_until(eng, actions, allow_writes=False, *, expect=None, expect_dialog=None):
    actions = attach_expectations(actions, expect, expect_dialog)
    steps = prepare(actions, allow_writes)
    live = eng.live
    before = await eng.live_sync()
    initial_state = dict(before)
    initial, cursor, mark = live.seq, live.cursor, eng.mark()
    completed = 0
    action_seconds = 0.0
    action_seconds_by_name = {}
    observations = []
    checks = []
    assertions = []
    assertion_index = 0
    expected_interactions = 0
    started = time.monotonic()

    def result(reason=None, detail=None):
        changes = live.after(initial)
        writes = eng.writes_since(mark)
        write_count = sum(not w.get('blocked') for w in writes)
        network = network_delta(eng, mark)
        elapsed = time.monotonic() - started
        return {'status': 'paused' if reason else 'completed', 'completed': completed, 'planned': len(steps),
                'actions_completed': completed, 'actions_total': len(steps),
                'reason': reason, 'detail': detail, 'observations': observations, 'checks':checks,
                'assertions': assertions, 'pause': pause_summary(reason, detail, completed, len(steps), write_count),
                'expected_interactions': expected_interactions,
                'ms': round(elapsed * 1000), 'action_ms': round(action_seconds * 1000),
                'action_ms_by_name': {name: round(value * 1000) for name, value in action_seconds_by_name.items()},
                'check_ms': round((elapsed - action_seconds) * 1000),
                'since': cursor, 'cursor': live.cursor, 'state': live.state, 'events': changes[-16:],
                'truncated': live.seq - initial > 16, 'writes': write_count,
                'blocked_writes':0, 'page': page_delta(initial_state, live.state, changes),
                'ui_delta': ui_delta(initial_state, live.state, changes), 'network_delta': network}

    for name, arg, item, timeout in steps:
        correcting = name in ('fill','select','checkbox','radio','switch','tree_check')
        if before.get('errors') and not _safe_recovery_action(name,arg):
            # 上一步纠错后，给正在退出的提示一个有限的消失窗口。未消失时不点击。
            wait_start, wait_mark = live.seq, eng.mark()
            deadline = time.monotonic() + min(.35, timeout)
            while live.state.get('errors') and time.monotonic() < deadline:
                try:
                    await asyncio.wait_for(live.changed.wait(), deadline-time.monotonic())
                except asyncio.TimeoutError:
                    break
                reason = interrupted(eng,wait_start,before,{},False,wait_mark)
                if reason:
                    return result(reason)
            if live.state.get('errors'):
                return result('validation_error', {'source':'existing','errors':live.state['errors']})
            before = live.state
        expected = {**item.get('expect', {}), **item.get('wait_for', {})}
        expected['error'] = error_texts(item.get('wait_for', {})) + error_texts(item.get('expect', {}))
        expected['_correcting'] = correcting
        expected['_closing'] = name in ('cancel','esc') or (name=='press' and arg=='Escape')
        expected['_allow_extra_errors'] = item.get('_allow_extra_errors', False)
        step_mark = eng.mark()
        start = live.seq
        try:
            if before.get('busy'):
                if not await ready(eng, timeout):
                    return result('not_ready')
                reason = interrupted(eng, start, before, {}, allow_writes, step_mark)
                if reason:
                    return result(reason)
            if 'expect_rejection' in item:
                unchanged = item['expect_rejection']['unchanged']
                _, fails = await observe(eng, unchanged, step_mark)
                if fails:
                    return result('baseline_mismatch', fails)
            action_start = time.monotonic()
            try:
                if name == 'query_ui':
                    observations.append({'step': completed + 1, 'ui': await query_ui(eng, **arg)})
                elif name=='tree_check':
                    tree = await eng.tree_check(**arg)
                    observations.append({'step':completed+1,'tree':tree})
                    if tree['count']!=1 or tree['checked']!=arg['checked']:
                        return result('tree_mismatch',tree)
                elif name=='drag':
                    await eng.drag(*arg)
                elif name != 'check':
                    await execute_action(eng, name, arg, conditioned=True)
            finally:
                spent = time.monotonic() - action_start
                action_seconds += spent
                action_seconds_by_name[name] = action_seconds_by_name.get(name, 0) + spent
            reason, detail, actual = await check_step(eng, item, timeout, step_mark, start, before, expected, allow_writes)
            assertion = {**(item.get('wait_for') or {}), **(item.get('expect') or {})}
            if not assertion:
                assertion = item.get('check')
            if 'expect_rejection' in item:
                rejection = item['expect_rejection']
                assertion = {'response': rejection['response'], 'unchanged': rejection['unchanged']}
                if rejection.get('error'):
                    assertion['error'] = rejection['error']
            if name == 'drag' and not assertion:
                assertion = item.get('wait_for')
            check_record = None
            if assertion:
                assertion_index += 1
                actual = select_actual(actual, assertion)
                observed_request = network_actual(eng, step_mark, assertion)
                if observed_request:
                    actual = {**actual, **observed_request}
                request_ids = [r.get('id') for r in eng.since(step_mark) if r.get('id')]
                evaluation = ('passed' if not reason else 'failed'
                              if reason in ('wait_for','expect') else
                              'blocked' if reason in ('network_error','overflow','render_blocked','unknown_state')
                              else 'not_evaluated')
                check_record = assertion_record(assertion_index, completed + 1, assertion, actual,
                                                not reason, live.cursor, request_ids, detail, evaluation)
                if evaluation in ('not_evaluated','blocked'):
                    check_record['failure'] = None
                    check_record['evaluation_reason'] = detail or reason
                check_record['conditions'] = sorted(assertion)
                checks.append({key: check_record.get(key) for key in
                               ('id', 'step', 'conditions', 'ok', 'status')})
                assertions.append(check_record)
                if not reason and item.get('_expected_interaction'):
                    check_record['interaction'] = 'expected_interaction'
                    expected_interactions += 1
            if reason:
                return result(reason, detail)
            if 'expect_rejection' in item:
                _, fails = await observe(eng, unchanged, step_mark)
                if fails:
                    if check_record:
                        check_record.update(status='failed', ok=False, failure='；'.join(fails))
                    return result('state_changed', fails)
                observations.append({'step':completed+1, 'rejection':expected['response']['status'], 'ui_unchanged':True})
            if 'open_dialog' in item:
                observations.append({'step':completed+1, 'dialog':live.state.get('layer'), 'fields':live.state.get('fields',[])})
            before = live.state
            completed += 1
        except Exception as exc:
            reason = interrupted(eng, start, before, expected, allow_writes, step_mark)
            if not reason and ('animating' in str(exc) or 'obscured' in str(exc)):
                return result('render_blocked', {'error': str(exc)[:240], 'hint': '检查遮挡、动画和窗口状态。无人值守可用 chrome --headless'})
            return result(reason or 'unknown_state', str(exc)[:240])
    return result()


async def check_step(eng, item, timeout, mark, start, before, expected, allow_writes):
    """仅取消只读等待，绝不重放或中途拆开输入动作。"""
    async def validation(wanted, deadline):
        # 仅在本步捕获的提示可以证明瞬时校验，不能把上一步残留的报错当成成功。
        while wanted:
            seen = []
            previous = before.get('errors', [])
            for event in eng.live.after(start):
                seen.extend(new_errors(event, previous))
                previous = event.get('changes',{}).get('errors',previous)
            missing = [s for s in wanted if not any(s in text for text in seen)]
            if not missing:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return [f'未观察到本步校验提示 {missing}']
            try:
                await asyncio.wait_for(eng.live.changed.wait(), remaining)
            except asyncio.TimeoutError:
                return [f'未观察到本步校验提示 {missing}']
        return []

    async def check(spec, budget):
        # 网络和页面条件使用完整等待窗口，期间发生的校验提示由事件记录保留。
        deadline = time.monotonic() + budget
        rest = {k: v for k, v in spec.items() if k != 'error'}
        snapshot = {}
        if rest:
            snapshot, fails = await observe(eng, rest, mark, budget)
            if fails:
                return fails, snapshot
        fails = await validation(error_texts(spec), deadline)
        if not fails and error_texts(spec):
            snapshot = {**snapshot, 'errors': error_texts(spec)}
        return fails, snapshot

    async def verify():
        if 'wait_for' in item:
            fails, actual = await check(item['wait_for'], timeout)
            if fails:
                return 'wait_for', fails, actual
        if not await ready(eng, timeout):
            return 'not_ready', None, {}
        if 'expect' in item:
            fails, actual = await check(item['expect'], 0)
            if fails:
                return 'expect', fails, actual
            return None, None, actual
        return None, None, {}

    async def watch():
        while True:
            reason = interrupted(eng, start, before, expected, allow_writes, mark)
            if reason:
                return reason, None, {}
            await eng.live.changed.wait()

    tasks = (asyncio.create_task(watch()), asyncio.create_task(verify()))
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        reason = interrupted(eng, start, before, expected, allow_writes, mark)
        return (reason, None, {}) if reason else tasks[1].result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def ready(eng, timeout):
    deadline = time.monotonic() + timeout
    while True:
        if not await eng.wait_idle(max(0, deadline - time.monotonic()), .06, dom=True):
            return False
        if not (await eng.live_sync()).get('busy'):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        await eng.wait_change(min(.25, remaining))
