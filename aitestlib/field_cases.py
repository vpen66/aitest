"""在当前表单就地执行一组字段校验，结果不带输入值。"""
import asyncio
import json
import time

from .executor import ready


READ = r'''(label => {
  const a = window.__ait, f = a.field(label), c = f?.control;
  if (!c || !c.matches('textarea,input:is([type=text],[type=search],[type=url],[type=email],:not([type]))')
      || c.matches(':disabled,[readonly],[aria-disabled=true]')) return null;
  if (/password|secret|token|app.?key|api.?key|credential|验证码|密码|密钥|私钥/i.test([label,c.name,c.id,c.autocomplete].join(' '))) return null;
  const item = c.closest('.ant-form-item,.el-form-item,.form-group') || c.parentElement;
  const error = item.querySelector('.ant-form-item-explain-error,.el-form-item__error') || a.refs(c,'aria-errormessage')[0];
  const message = (error && a.rendered(error) ? a.txt(error) : '') || c.validationMessage || '';
  return {value:c.value, maxLength:c.maxLength, invalid:!!message || c.matches(':invalid,[aria-invalid=true]') || item.matches('.is-error,.ant-form-item-has-error'),
          error:message.slice(0,160), identity:[location.href,performance.timeOrigin,a.layerTitle(),c.id,c.name]};
})'''


def classify(value, previous, state):
    actual = state['value']
    if actual == value:
        return 'validation_error' if state['invalid'] else 'accepted'
    # 连续输入 30 个 A 和 31 个 A 时，原生长度限制可使两次结果相同。
    # HTML maxlength 以 UTF-16 码元计数。
    cap = state.get('maxLength', -1)
    if (isinstance(cap, int) and cap >= 0 and value.startswith(actual)
            and len(actual.encode('utf-16-le')) == 2 * cap < len(value.encode('utf-16-le'))):
        return 'truncated'
    if actual == previous:
        return 'unchanged'
    if not actual:
        return 'rejected'
    if value.startswith(actual) and len(actual) < len(value):
        return 'truncated'
    if actual == value.strip() or actual.casefold() == value.casefold() or (
            actual.replace(' ', '').replace(',', '') == value.replace(' ', '').replace(',', '')):
        return 'formatted'
    return 'transformed'


def expand(cases):
    if not isinstance(cases, list) or not 1 <= len(cases) <= 30:
        raise ValueError('cases 需要 1–30 个字段测试点')
    result = []
    for index, case in enumerate(cases, 1):
        if (not isinstance(case, dict) or case.keys() - {'value','length','expect','error'}
                or ('value' in case) == ('length' in case) or case.get('expect') not in
                ('required','invalid','valid','truncated','formatted','rejected','unchanged')):
            raise ValueError(f'第 {index} 项示例 {{"length":31,"expect":"invalid","error":"超长"}}')
        if 'length' in case:
            if type(case['length']) is not int or not 0 <= case['length'] <= 4096:
                raise ValueError('length 需要 0–4096 的整数')
            value = 'A' * case['length']
        else:
            value = case['value']
        if not isinstance(value, str) or len(value) > 4096:
            raise ValueError('value 需要不超过 4096 字的文本')
        if 'error' in case and (case['expect']=='valid' or not isinstance(case['error'],str) or not case['error'].strip()):
            raise ValueError('error 仅用于负向用例，需给出明确文案')
        if case['expect']=='required' and value.strip():
            raise ValueError('required 需要空值或纯空白输入')
        result.append((value, case['expect'], case.get('error')))
    return result


async def field_validation(eng, field, cases, restore=True, settle_ms=300, stop=None, validation_trigger='auto'):
    if validation_trigger not in ('auto','input','blur','change','submit'):
        raise ValueError('validation_trigger 支持 auto、input、blur、change、submit')
    if not isinstance(field, str) or not field.strip() or type(restore) is not bool:
        raise ValueError('field 需要字段名，restore 需要布尔值')
    if type(settle_ms) is not int or not 50 <= settle_ms <= 2000:
        raise ValueError('settle_ms 需要 50–2000 的整数')
    inputs = expand(cases)
    await eng.ensure()
    expr = f'{READ}({json.dumps(field)})'
    original = await eng.ev(expr)
    if not original:
        raise ValueError('请确认是唯一、可编辑、非敏感的文本字段')
    mark = eng.mark()
    start = eng.live.seq
    rows = []
    reason = None
    dirty = False
    recovery = 'not_needed'

    async def read():
        state = await eng.ev(expr)
        if not state or state['identity'] != original['identity']:
            raise RuntimeError('field_changed')
        if eng.writes_since(mark):
            raise RuntimeError('unexpected_write')
        if start < eng.live.seq - len(eng.live.history):
            raise RuntimeError('overflow')
        for event in eng.live.after(start):
            if event['kind'] in ('network_error','dialog','navigation','route','overflow'):
                raise RuntimeError(event['kind'])
        return state

    async def apply(value, restoring=False):
        await eng.fill(field, value, native_only=True)
        await read()
        trigger = 'blur' if validation_trigger == 'auto' else validation_trigger
        if trigger != 'input':
            # submit 只触发浏览器内建表单约束检查，不点击保存，不派发提交请求。
            if restoring and trigger == 'submit':
                trigger = 'blur'
            result = await eng.ev('''((label,trigger) => {
                const c = window.__ait.field(label)?.control;
                if (!c) return false;
                if (trigger === 'change') c.dispatchEvent(new Event('change',{bubbles:true}));
                if (trigger === 'blur' && c.getRootNode().activeElement === c) c.blur();
                if (trigger === 'submit') (c.form || c).reportValidity();
                return true;
            })(''' + json.dumps(field) + ',' + json.dumps(trigger) + ')')
            if not result:
                raise RuntimeError('field_changed')
        if not await ready(eng, 3):
            raise RuntimeError('not_ready')
        deadline = time.monotonic() + settle_ms / 1000
        while (left := deadline - time.monotonic()) > 0:
            await eng.wait_change(left)
        return await read()

    try:
        for index, (value, expect, error) in enumerate(inputs, 1):
            if stop and stop.is_set():
                reason = 'cancelled'
                break
            baseline = await read()
            previous = baseline['value']
            # 仅改变生成的占位字符，避免连续长度测试把组件截断与完全未写入混为一谈。
            if 'length' in cases[index-1] and previous and value.startswith(previous):
                value = 'B' * len(value)
            seq = eng.live.seq
            dirty = True
            state = await apply(value)
            matched = state['value'] == value
            outcome = classify(value, previous, state)
            if (state['invalid'] and state['error'] and state['error'] == baseline['error'] and previous != value
                    and not any(e['kind']=='validation_error' and e.get('text') == state['error']
                                for e in eng.live.after(seq)) and outcome == 'validation_error'):
                outcome = 'unconfirmed_error'
            wanted = {'valid':'accepted','invalid':'validation_error','required':'validation_error'}.get(expect, expect)
            ok = outcome == wanted and (not error or error in state['error'])
            rows.append({'index':index, 'length':len(value), 'expect':expect, 'invalid':state['invalid'],
                         'classification':outcome, 'actual_length':len(state['value']), 'maxlength':state.get('maxLength'),
                         'input_matched':matched, 'error':state['error'], 'ok':ok})
    except RuntimeError as exc:
        reason = str(exc)[:180]
    finally:
        if dirty:
            recovery = 'skipped'
            if restore:
                try:
                    current = await read()
                    if current['value'] != original['value']:
                        current = await apply(original['value'], restoring=True)
                    recovery = 'verified' if current['value'] == original['value'] else 'failed'
                except (RuntimeError, OSError, asyncio.TimeoutError):
                    recovery = 'blocked'
    passed = sum(1 for r in rows if r['ok'])
    return {'status':'paused' if reason else 'passed' if passed == len(inputs) and recovery not in ('blocked','failed') else 'review',
            'field':field, 'trigger':validation_trigger, 'reason':reason, 'passed':passed, 'total':len(inputs), 'cases':rows,
            'restore':recovery, 'writes':len(eng.writes_since(mark))}
