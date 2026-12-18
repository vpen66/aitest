"""薄编译层：在接触页面前把声明式套件规范为可执行 IR 与用例边界。"""
import re

from .executor import ACTIONS
from .flow import prepare_suite


def actions_are_read_only(actions):
    for action in actions or []:
        if not isinstance(action, dict):
            return False
        if set(action) & ACTIONS - {'check', 'query_ui'}:
            return False
    return True


def _is_read_only_probe(case):
    for stage in case['stages']:
        if 'matrix_edit' in stage:
            return False
        if not actions_are_read_only(stage.get('actions', [])):
            return False
    return True


def _case_may_write(case):
    for stage in case['stages']:
        if 'matrix_edit' in stage:
            return True
        for action in stage.get('actions', []):
            if not isinstance(action, dict):
                continue
            if 'submit' in action:
                return True
            if 'expect_rejection' in action:
                continue
            condition = {}
            for key in ('wait_for', 'expect'):
                if isinstance(action.get(key), dict):
                    condition.update(action[key])
            if 'error' in condition:
                continue
            validation = condition.get('validation')
            if isinstance(validation, dict) and validation.get('state') == 'invalid':
                continue
            response = condition.get('response')
            if isinstance(response, dict) and str(response.get('method', '')).upper() in ('POST', 'PUT', 'PATCH', 'DELETE') \
                    and isinstance(response.get('status'), int) and 200 <= response['status'] < 300:
                return True
            click = action.get('click')
            text = click if isinstance(click, str) else click.get('text', '') if isinstance(click, dict) else ''
            text = re.sub(r'\s+', '', str(text or ''))
            if text and any(word in text for word in ('保存', '提交', '确认停用', '确认启用', '确认重置',
                                                      '确认重置密码')) and condition.get('layer') in (None, False):
                return True
    return False


def compile_suite(cases, allow_writes=False, *, strict=True, allow_small=False):
    """校验并归一化套件；拒绝把多个单动作换个入口继续逐动作试探。

    一个用例至少包含两个动作，并必须带流程条件；纯只读单动作检查可显式标记
    probe=true，且只允许 check/query_ui，不能作为写操作或界面交互的快捷入口。
    """
    prepared = prepare_suite(cases, allow_writes)
    if strict and not allow_small and len(prepared) < 8:
        raise ValueError(
            f'run_suite 默认需要至少 8 个 case（当前 {len(prepared)} 个）；请把同批独立用例一次提交，'
            '或继续补充完整 case；暂停续跑请使用 checkpoint，不能再传 partial 豁免')
    if strict:
        probes = sum(1 for case in prepared if case.get('probe'))
        if probes > 2:
            raise ValueError(f'每个 run_suite 最多 2 个 probe 只读单步 case（当前 {probes} 个）；'
                             '其余检查请并入完整业务 case')
        if not allow_small and len(prepared) - probes < 3:
            raise ValueError('每个 run_suite 至少需要 3 个非 probe 的完整业务 case')
        for case in prepared:
            if not case.get('readback') and not case.get('no_readback_reason') and _case_may_write(case):
                raise ValueError(
                    f"用例「{case['id']}」有成功写操作但未声明顶层 readback；请补 GET/HEAD 字段断言，"
                    '确实没有回读接口时传 no_readback_reason')
    for case in prepared:
        if strict:
            if case.get('probe'):
                if not _is_read_only_probe(case):
                    raise ValueError(f"用例「{case['id']}」标为 probe 时只允许 check/query_ui 的只读单步")
            elif case['steps'] < 2:
                raise ValueError(
                    f"用例「{case['id']}」只有 {case['steps']} 个动作；请合并为完整业务链（至少 2 个动作），"
                    '纯只读单步检查才可显式设 probe=true')
        case['state_ids'] = [f"{case['id']}:{index}"
                             for index in range(1, case['steps'] + 1)]
    return prepared
