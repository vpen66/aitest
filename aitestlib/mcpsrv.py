"""P4：MCP 薄壳（stdio，行分隔 JSON-RPC）。

只做转发，不复制语义：所有能力都落在 Engine / ops / scenario 上。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable
from uuid import uuid4

from . import __version__ as VERSION
from . import mcp_quality
from .mcp_policy import Policy, PolicyError, current
from .data_ledger import DataLedger, WriteAudit
from .history import startup_review
from .mcp_schema import BATCH_TIMEOUT, INSTRUCTIONS, TOOLS as BASE_TOOLS
from .mcp_schema import BLACKBOX_FILES, ACCEPTANCE_RUN, help_for
from . import blackbox, session_tools
from .exploration import readback, table_snapshot
from .result_summary import SENSITIVE, pause_summary, project_plan
from .acceptance import Acceptance
from .engine import Engine
from .cdp import CDPUnavailable
from .fixtures import fixture_image
from .report import format_dump, format_state
from .scenario import CONTROL_ACTIONS

PROTOCOL = "2024-11-05"
READ_TIMEOUT = 10
READBACK_WAIT = 4.0
ATTACH_DELAYS = (0, .2, .5, 1.0)


class ToolFailure(RuntimeError):
    """已执行的动作或断言失败，保留执行诊断。"""


def _contains_sensitive_input(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if SENSITIVE.search(str(key)):
                return True
            if _contains_sensitive_input(item):
                return True
    elif isinstance(value, list):
        return any(_contains_sensitive_input(item) for item in value)
    return False


def _save_replayable_suite(workspace, prepared, origin, page=None):
    """自动保存可安全回放的用例，不把含密码/验证码等字段的动作写入场景。"""
    if not workspace:
        return None
    safe = [{**{'id': case['id'], 'name': case['name'], 'stages': case['stages']},
             **({'cleanup': case['cleanup']} if case.get('cleanup') else {}),
             **({'readback': case['readback']} if case.get('readback') else {}),
             **({'no_readback_reason': case['no_readback_reason']} if case.get('no_readback_reason') else {}),
             **({'probe': True} if case.get('probe') else {})}
            for case in prepared if not _contains_sensitive_input(case['stages'])
            and not _contains_sensitive_input(case.get('cleanup'))
            and not _contains_sensitive_input(case.get('readback'))]
    if len(safe) < 2:
        return None
    folder = workspace.root / 'scenarios'
    if folder.is_symlink() or not folder.is_dir():
        return None
    page_meta = ({key: page.get(key) for key in ('url', 'route', 'title') if page.get(key)}
                 if isinstance(page, dict) else {})
    suite_key = hashlib.sha256((str(origin) + '|' + page_meta.get('url', '') + '|' +
                                ','.join(sorted(case['id'] for case in safe))).encode()).hexdigest()[:12]
    version = 1
    for old in sorted(folder.glob('suite-*.json'))[-50:]:
        if old.is_symlink() or not old.is_file() or old.stat().st_size > 1_000_000:
            continue
        try:
            data = json.loads(old.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(data, dict) and data.get('cases') == safe:
            return old.relative_to(workspace.root).as_posix()
        if isinstance(data, dict) and data.get('suite_key') == suite_key:
            version = max(version, int(data.get('suite_version', 1)) + 1)
    path = folder / f"suite-{time.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:6]}.json"
    data = {'version': 1, 'origin': origin, 'created_at': int(time.time()), 'cases': safe,
            'suite_key': suite_key, 'suite_version': version, 'page': page_meta}
    while True:
        try:
            with path.open('x', encoding='utf-8') as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
            break
        except FileExistsError:
            path = folder / f"suite-{time.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:6]}.json"
    return path.relative_to(workspace.root).as_posix()


def _write_resume_draft(workspace, saved, resume_actions, origin):
    if not workspace or _contains_sensitive_input(resume_actions):
        return None
    folder = workspace.root / 'scenarios'
    if folder.is_symlink() or not folder.is_dir():
        return None
    pause = saved.get('pause') if isinstance(saved.get('pause'), dict) else {}
    data = {'version':1, 'status':'draft', 'origin':origin, 'created_at':int(time.time()),
            'source_case_id':saved.get('paused_case', {}).get('id'),
            'pause':{'reason':pause.get('reason'), 'classification':pause.get('classification')},
            'resume_actions':resume_actions,
            'note':'模型续跑草稿，未自动应用到正式套件；请核对后再合并期望'}
    path = folder / f"draft-resume-{time.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:6]}.json"
    with path.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    return path.relative_to(workspace.root).as_posix()


async def _auto_readbacks(eng, mark, specs, stage, step, wait=READBACK_WAIT):
    from urllib.parse import urlsplit
    from .observations import observe, check
    from .contracts import select_request
    from .result_summary import assertion_record
    rows = []
    for index, spec in enumerate(specs, 1):
        try:
            await asyncio.wait_for(observe(eng, {'response':spec}, mark, wait), wait + .4)
        except asyncio.TimeoutError:
            pass
        fails = check(eng, {'response':spec}, {}, mark)
        hit, request_problems = select_request(eng, spec, mark)
        if hit:
            actual = {'request_id':hit.get('id'), 'method':hit.get('method'),
                      'path':urlsplit(hit.get('url', '')).path, 'status':hit.get('status')}
        else:
            actual = {'request_id':None, 'unmatched':request_problems[:2]}
        reason = '；'.join(fails) if fails else None
        row = assertion_record(index, step, {'response':spec}, actual, not fails,
                               eng.live.cursor, [hit.get('id')] if hit and hit.get('id') else [],
                               reason, 'passed' if not fails else 'failed')
        row.update({'id':f'rb{index}', 'stage':stage, 'conditions':['response'], 'automatic':True})
        rows.append(row)
    return rows


def _exception_pack(case_result, checkpoint):
    reason = case_result.get('reason') or (case_result.get('pause') or {}).get('reason')
    if not reason:
        return None
    pause = case_result.get('pause') or {}
    unknown_write = bool(case_result.get('writes') and reason in
                         ('network_error', 'unknown_state', 'render_blocked'))
    allowed = (['readback', 'abort', 'report_bug'] if unknown_write
               else ['resume', 'revise_case', 'report_bug', 'abort'])
    failures = [{'id':assertion.get('id'), 'status':assertion.get('status'),
                 'expected':assertion.get('expected'), 'actual':assertion.get('actual'),
                 'failure':assertion.get('failure')}
                for assertion in case_result.get('assertions', []) if assertion.get('status') != 'passed']
    evidence = [item.get('saved') if isinstance(item, dict) else item
                for item in case_result.get('evidence', [])]
    return {'type':'ExceptionPack', 'case_id':case_result.get('id'),
            'state':case_result.get('completed'), 'reason':reason,
            'classification':pause.get('classification'), 'unknown_write':unknown_write,
            'expected_vs_actual':failures[-5:],
            'request_ids':[item.get('request_id') for item in
                           (case_result.get('readback') or {}).get('requests', []) if item.get('request_id')][-8:],
            'evidence':[item for item in evidence if item][-5:],
            'checkpoint':checkpoint, 'allowed_actions':allowed}


def validate_tool_args(tools, name, args):
    """服务端校验顶层参数，不依赖客户端是否执行 additionalProperties。"""
    if not isinstance(args, dict):
        raise ValueError('工具 arguments 需要 JSON 对象')
    tool = next((item for item in tools if item.get('name') == name), None)
    schema = (tool or {}).get('inputSchema') or {}
    properties = schema.get('properties') or {}
    if schema.get('additionalProperties') is False and properties:
        unknown = [key for key in args if key not in properties]
        if unknown:
            available = '、'.join(properties)
            hint = ('；readback/no_readback_reason 属于 cases[i]，不是 run_suite 顶层参数'
                    if name == 'run_suite' and set(unknown) & {'readback', 'no_readback_reason'} else '')
            raise ValueError(f'{name} 不支持参数 {", ".join(unknown)}，可用参数为 {available}{hint}')
    missing = [key for key in schema.get('required', []) if key not in args]
    if missing:
        raise ValueError(f'{name} 缺少参数 {", ".join(missing)}')


@dataclass
class BatchProgress:
    output: list[str] = field(default_factory=list)
    current: str = "接管浏览器或等待页面操作"
    running_file: bool = False
    stop_requested: asyncio.Event = field(default_factory=asyncio.Event)

    def step(self, index: int, command: str):
        self.current = f"第 {index} 行 `{command}`"
        self.running_file = command == "files"


TOOLS = BASE_TOOLS + mcp_quality.TOOLS


class Server:
    def __init__(self, open_browser: Callable[[], Awaitable[Engine]], *, policy=None, site=None, workspace=None):
        self.workspace = workspace
        self.acceptance = (getattr(workspace, 'acceptance', None) or Acceptance(workspace)) if workspace and workspace.origin else None
        self.tools = ([t for t in TOOLS if t['name'] in blackbox.TOOLS and t['name'] not in blackbox.HIDDEN_TOOLS]
                      + [BLACKBOX_FILES, ACCEPTANCE_RUN]) if workspace else TOOLS
        self.flow_count = 0
        self.suite_count = self.suite_cases = self.suite_completed = 0
        self.suite_checkpoints = {}
        self.replaying_suite = False
        self.allow_small_suites = False
        self.policy = Policy('strict') if workspace else policy or Policy()
        self.ledger = DataLedger(site)
        self.audit = WriteAudit()
        self.evidence = []
        self.reviewed = set()
        self.retry_after = 0.0
        self.blocked = 0
        self.js_started = 0
        self.open_browser = open_browser
        self.engine: Engine | None = None
        self.quality = mcp_quality.QualitySession()
        self.live_cursor = None
        self.query_cache = {}
        self.page_lock = asyncio.Lock()
        self.active_scenario: tuple[asyncio.Task, asyncio.Event] | None = None
        self.finishing_files: set[asyncio.Task] = set()

    async def eng(self) -> Engine:
        if self.engine is not None and self.engine.conn is not None and not self.engine.conn.closed:
            return self.engine
        if self.retry_after > time.monotonic():
            raise ToolFailure('调试端点暂不可用，重试冷却 2 秒。请先启动 aitest chrome 或配置 --auto-start-url')
        started = time.monotonic()
        old = self.engine
        try:
            if old is not None and old.conn is not None:
                await old.close()
            for delay in ATTACH_DELAYS:
                if delay:
                    await asyncio.sleep(delay)
                    self.quality.attach_retries += 1
                self.quality.attach_attempts += 1
                try:
                    candidate = await self.open_browser()
                except CDPUnavailable:
                    if delay == ATTACH_DELAYS[-1]:
                        self.retry_after = time.monotonic() + 2
                        raise
                    continue
                if old is not None and getattr(old, 'target', {}).get('id'):
                    if (old.endpoint, old.target['id']) != (candidate.endpoint, candidate.target.get('id')):
                        await candidate.close()
                        raise ToolFailure('重连后目标标签页已变化，未执行动作。用 browser_targets 核对目标，明确授权后再 browser_attach')
                candidate.acceptance = self.acceptance
                self.engine = candidate
                if hasattr(candidate.conn, 'on_timing'):
                    candidate.conn.on_timing = self.quality.cdp_timing
                if old is not None or delay:
                    self.quality.recoveries += 1
                return candidate
        finally:
            self.quality.attach_seconds += time.monotonic() - started

    def protection(self):
        from .unattended import ManagedChrome
        managed = getattr(self.open_browser,'__self__',None)
        return {**(managed.display() if isinstance(managed,ManagedChrome) else {}),
                'mode':'blackbox' if self.workspace else 'standard',
                'network_policy':'audit',
                'blackbox':bool(self.workspace), 'policy':self.policy.mode,
                'write_guard':'off'}

    def workspace_status(self):
        if not self.workspace:
            return None
        return {'root':str(self.workspace.root), 'source':getattr(self.workspace, 'source', 'explicit'),
                'session_file':getattr(self.workspace, 'session_file', None),
                'ambiguous':bool(getattr(self.workspace, 'ambiguous', False)),
                'warning':getattr(self.workspace, 'warning', None)}

    def suite_status(self):
        return {'count':self.suite_count, 'cases':self.suite_cases, 'completed':self.suite_completed}

    def _known_suites(self, route='', url='', limit=5):
        if not self.workspace:
            return []
        folder = self.workspace.root / 'scenarios'
        if folder.is_symlink() or not folder.is_dir():
            return []
        rows = []
        for file in sorted(folder.glob('suite-*.json'))[-50:]:
            if file.is_symlink() or not file.is_file() or file.stat().st_size > 1_000_000:
                continue
            try:
                data = json.loads(file.read_text(encoding='utf-8'))
            except (OSError, ValueError, TypeError):
                continue
            if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('cases'), list):
                continue
            page = data.get('page') if isinstance(data.get('page'), dict) else {}
            rows.append({'path':file.relative_to(self.workspace.root).as_posix(),
                         'route':page.get('route', ''), 'url':page.get('url', ''),
                         'title':page.get('title', ''),
                         'suite_key':data.get('suite_key', ''), 'suite_version':data.get('suite_version', 1),
                         'cases':len(data['cases']), 'created_at':data.get('created_at', 0),
                         '_match':bool((route and page.get('route') == route)
                                       or (url and page.get('url') == url))})
        unique = {}
        for row in rows:
            key = row['suite_key'] or row['path']
            if key not in unique or (row['suite_version'], row['created_at']) > (
                    unique[key]['suite_version'], unique[key]['created_at']):
                unique[key] = row
        rows = list(unique.values())
        rows.sort(key=lambda row: (row['_match'], row['created_at']), reverse=True)
        for row in rows:
            row['matched'] = row['_match']
            row.pop('_match', None)
        return rows[:limit]

    def _metrics_snapshot(self):
        self.audit.collect(self.engine)
        return ({**self.quality.metrics(), 'flows':self.flow_count, 'suites':self.suite_status()},
                self.audit.summary())

    def _save_acceptance(self):
        if not self.acceptance:
            return None
        metrics, writes = self._metrics_snapshot()
        return self.acceptance.save(metrics, writes)

    def _query_key(self, eng, args):
        return (id(eng), eng.live.session, eng.live.epoch, eng.live.cursor, eng.live.revision,
                json.dumps(args, ensure_ascii=False, sort_keys=True))

    async def _maybe_auto_evidence(self, eng, result, case_id):
        """只在业务意义明确的计划末尾截一张图，并绑定到同一 cursor 的结果。"""
        assertions = result.get('assertions') or []
        writes = (result.get('network_delta') or {}).get('writes') or []
        paused = result.get('pause') or {}
        if any(item.get('status') == 'failed' for item in assertions):
            reason = 'assertion_failed'
        elif any(item.get('outcome') in ('http_rejected', 'http_error') for item in writes):
            reason = 'write_rejected'
        elif any(item.get('outcome') == 'http_success' for item in writes):
            reason = 'write_success'
        elif paused.get('classification') in ('recoverable_business_error', 'unexpected_runtime_error'):
            reason = 'business_error' if paused.get('classification') == 'recoverable_business_error' else 'paused'
        else:
            return
        if not self.workspace:
            return
        from pathlib import Path, PurePosixPath
        folder = self.workspace.root / 'evidence'
        if folder.is_symlink():
            return
        path = folder / f'{uuid4().hex}.png'
        cursor = eng.live.cursor
        try:
            await eng.shot(str(path))
            await eng.live_sync()
        except Exception:
            return
        if not Path(path).is_file():
            return
        linked = eng.live.cursor == cursor
        request_ids = [row.get('request_id') for row in result.get('readback', {}).get('requests', [])
                       if row.get('request_id')]
        assertion_ids = [item.get('id') for item in assertions if item.get('id')]
        item = {'saved': str(PurePosixPath(path.relative_to(self.workspace.root))),
                'reason': reason, 'case_id': case_id, 'cursor': cursor,
                'request_ids': request_ids[:10], 'url': (result.get('page') or {}).get('url'),
                'assertion_id': assertion_ids[0] if len(assertion_ids) == 1 else None,
                'assertion_ids': assertion_ids, 'linked': linked, 'at': int(time.time())}
        if not linked:
            item['saved'] = None
            item['note'] = '截图期间页面已变化，未绑定为事件证据'
            result.setdefault('evidence_notes', []).append(item)
            return
        result.setdefault('evidence', []).append(item)
        for assertion in assertions:
            assertion.setdefault('evidence', []).append(item['saved'])
        self.evidence.append(item)
        if self.acceptance:
            self.acceptance.record_evidence(item)
            if case_id:
                self.acceptance.exploration.evidence.setdefault(case_id, []).append(item['saved'])

    async def _finalize_plan(self, eng, name, args, case_id, mark, before, result):
        read = None
        if self.acceptance or self.workspace:
            try:
                read = await readback(eng, mark, before, result)
            except (AttributeError, OSError, RuntimeError, TypeError):
                read = None
        if read is not None:
            result['readback'] = read
            result['table_diff'] = read.get('table')
        assertions = result.get('assertions') or []
        if case_id:
            for assertion in assertions:
                if assertion.get('id') and not assertion['id'].startswith(case_id + ':'):
                    assertion['id'] = case_id + ':' + assertion['id']
        self.audit.collect(eng, name)
        self.audit.note_assertions(eng, assertions)
        if read is not None and result.get('writes'):
            records = {record.get('id'): record for record in getattr(eng, 'requests', [])}
            verified, failed_readbacks = [], []
            for assertion in assertions:
                request_id = (assertion.get('actual') or {}).get('request_id')
                record = records.get(request_id) or {}
                if assertion.get('status') == 'passed' and (record.get('method') in ('GET', 'HEAD')
                        and 200 <= (record.get('status') or 0) < 300 and record.get('finished')):
                    verified.append(request_id)
                elif assertion.get('status') == 'failed' and record.get('method') in ('GET', 'HEAD'):
                    failed_readbacks.append(request_id)
            gets = [row.get('request_id') for row in read.get('requests', [])
                    if row.get('method') in ('GET', 'HEAD') and row.get('status') == 200]
            read['verified_request_ids'] = list(dict.fromkeys(verified))
            read['failed_request_ids'] = list(dict.fromkeys(failed_readbacks))
            if verified:
                read['status'] = 'verified'
            elif failed_readbacks:
                read['status'] = 'failed'
            elif gets:
                read['status'] = 'observed'
            else:
                read['status'] = 'pending'
        elif read is not None:
            read['status'] = 'verified' if assertions and all(
                item.get('status') == 'passed' for item in assertions) else 'observed'
        if read is not None:
            fields = {}
            for assertion in assertions:
                if assertion.get('status') != 'passed' or not isinstance(assertion.get('actual'), dict):
                    continue
                for key, value in assertion['actual'].items():
                    if key not in ('request_id', 'method', 'path', 'status', 'outcome'):
                        fields[key] = value
            read['fields'] = fields
            suggestions = self.audit.readback_candidates(eng)
            if suggestions:
                read['suggestions'] = suggestions
        await self._maybe_auto_evidence(eng, result, case_id)
        if self.acceptance:
            self.acceptance.exploration.record(name, case_id, result)
        self.query_cache.clear()
        return result

    async def call(self, name: str, args: dict) -> str:
        started = time.monotonic()
        self.quality.begin(started)
        token = current.set(self.policy)
        text = ""
        # 并发查询不抢占执行中的工具窗口。窗口外的请求仍在报告中单列。
        owner = not self.page_lock.locked()
        if owner:
            self.audit.collect(self.engine)
        try:
            if self.workspace and name not in blackbox.TOOLS:
                raise PolicyError('黑盒会话未开放该工具，请用 tool_help 查看允许的操作')
            self.policy.guard(name, args)
            text = await self._dispatch(name, args)
            return text
        except Exception as exc:
            if isinstance(exc, PolicyError):
                self.blocked += 1
            text = str(exc)
            raise
        finally:
            current.reset(token)
            if owner:
                self.audit.collect(self.engine, name)
                if name not in ('live_state','query_ui','network','table','options','find','layout',
                                'inspect_feature','metrics','quality_report','browser_status',
                                'browser_targets','tool_help','blackbox_files','save_evidence'):
                    self.query_cache.clear()
            self.quality.record(name, started, text, args)

    async def _dispatch(self, name, args):
        validate_tool_args(self.tools, name, args)
        case_id = None
        if name in ('execute_until','run_flow','run_suite','replay_suite','field_validation',
                    'field_validation_batch','save_evidence') and 'case_id' in args:
            args = args.copy()
            case_id = args.pop('case_id')
            if not isinstance(case_id,str) or not case_id.strip() or len(case_id)>80 or not case_id.isprintable():
                raise ValueError('case_id 需要 1–80 个可打印字符')
        if name == 'tool_help':
            return json.dumps(help_for(self.tools, **args), ensure_ascii=False)
        if name == 'blackbox_files' and self.workspace:
            result = self.workspace.files(**args)
            if self.acceptance and args.get('action') == 'read':
                self.acceptance.note_read(args.get('path'), args.get('offset',0), result)
            return json.dumps(result, ensure_ascii=False)
        if name == 'quality_report':
            return json.dumps(self.report(), ensure_ascii=False)
        if name in ('browser_status','browser_targets','browser_attach','browser_reconnect'):
            info = await session_tools.manage(self, name, args)
            return json.dumps({**info, **self.protection()}, ensure_ascii=False)
        if self.workspace and name != 'metrics':
            eng = self.engine
            if not eng or not eng.conn or eng.conn.closed:
                async with self.page_lock:
                    eng = await asyncio.wait_for(self.eng(), 30)
            if await asyncio.wait_for(eng.ev('location.origin'), 3) != self.workspace.origin:
                raise PolicyError('页面已离开授权来源，暂停黑盒操作，请核对目标')
        if name == 'acceptance_run' and self.acceptance:
            if self.page_lock.locked():
                raise ToolFailure('页面忙，验收尚未开始')
            async with self.page_lock:
                row = await self.acceptance.run(self.engine, args['case_id'], self.quality.plan_result)
                return json.dumps(row, ensure_ascii=False)
        if name == 'save_evidence':
            from pathlib import Path
            if self.page_lock.locked():
                raise ToolFailure('请等待当前操作完成后再保存证据')
            async with self.page_lock:
                eng = await self.eng()
                folder = self.workspace.root/'evidence' if self.workspace else Path('.aitest/evidence').resolve()
                if folder.resolve() != folder:
                    raise PolicyError('证据目录不允许符号链接')
                path = folder / (uuid4().hex + '.png')
                await eng.shot(str(path))
                ref = str(path.relative_to(self.workspace.root)) if self.workspace else str(path)
                item = {'saved':ref, 'bytes':path.stat().st_size, 'case_id':case_id, 'cursor':eng.live.cursor,
                        'request_id':None, 'assertion_id':None, 'reason':'requested',
                        'url':(eng.live.state or {}).get('url')}
                self.evidence.append(item)
                if self.acceptance:
                    self.acceptance.record_evidence(item)
                    if case_id in self.acceptance.rows:
                        self.acceptance.rows[case_id].setdefault('evidence', []).append(ref)
                    elif case_id:
                        self.acceptance.exploration.evidence.setdefault(case_id,[]).append(ref)
                        for entry in reversed(self.acceptance.exploration.entries):
                            if entry.get('id') == case_id:
                                entry.setdefault('evidence', []).append(ref)
                                entry.setdefault('evidence_details', []).append(item)
                                break
                    self._save_acceptance()
                return json.dumps(item)
        if name == 'page_inventory':
            from .inspection import page_inventory
            if self.page_lock.locked():
                raise ToolFailure('页面正在执行其他动作，页面盘点尚未开始')
            async with self.page_lock:
                eng = await asyncio.wait_for(self.eng(), READ_TIMEOUT)
                result = await page_inventory(eng, **args)
                pages = result.get('pages') or []
                result['known_suites'] = self._known_suites(
                    pages[0].get('route', '') if pages else '', pages[0].get('url', '') if pages else '')
                self.query_cache.clear()
                return json.dumps(result, ensure_ascii=False)
        if name == 'live_state':
            return await self._live_state(**args)
        if name == 'live_frame':
            if 'selector' in args or 'index' in args:
                if ('selector' not in args or args.keys() - {'selector','scale','mode','wait_ms','index'}
                        or args.get('mode','auto') not in ('auto','region')):
                    raise ValueError('局部查看需要 selector，可附 scale、wait_ms 和 mode=region')
                focus_args = {k: v for k, v in args.items() if k not in ('mode', 'crop')}
                async with self.page_lock:
                    eng = await self.eng()
                    data = await asyncio.wait_for(eng.vision.focus(eng, **focus_args), 12)
                    if isinstance(data,dict):
                        return json.dumps(data,ensure_ascii=False)
                    self.quality.image(data, True, len(data))
                    self.quality.frame_reasons['focused'] += 1
                    return data
            if args.get('mode') == 'region':
                raise ValueError('mode=region 需要 selector；整页可用 mode=full，自动裁剪可用 mode=auto')
            if not self.engine or self.engine.conn.closed or not self.engine.vision.active:
                await self._live_state(vision='stream', preload=False)
            vision = self.engine.vision
            region = None
            if 'region' in args:
                raise ValueError('区域由浏览器自动判断，请使用 mode')
            if (vision.active and vision.last_seen is not None and args.get('mode', 'auto') == 'auto'
                    and 'crop' not in args and vision.last_seen != vision.count):
                from .vision import REGION
                try:
                    region = await asyncio.wait_for(self.engine.ev(REGION), .5)
                except (RuntimeError, asyncio.TimeoutError):
                    region = {'reason':'region_unavailable'}
            data, cropped, original = await vision.read(region=region, **args)
            if data is None:
                self.quality.images['unchanged'] += 1
                return json.dumps({'unchanged': True, **vision.last_region})
            self.quality.image(data, cropped, original)
            self.quality.frame_reasons[vision.last_region['reason']] += 1
            self.quality.region_reasons[vision.last_region['semantic_reason']] += 1
            if cropped and vision.last_region['source'] != 'pixels':
                self.quality.images['semantic'] += 1
            return data
        if name == 'run_suite':
            from .plan_compiler import actions_are_read_only, compile_suite
            from .flow import run_flow, prepare_flow
            from .executor import execute_until
            timeout = args.get('timeout_seconds', BATCH_TIMEOUT)
            if type(timeout) is not int or not 1 <= timeout <= 150:
                raise ValueError('timeout_seconds 需要 1–150 之间的整数')
            allow_writes = args.get('allow_writes', bool(self.workspace))
            if type(allow_writes) is not bool:
                raise ValueError('allow_writes 需要布尔值')
            on_pause = args.get('on_pause', 'stop')
            if on_pause not in ('stop', 'continue'):
                raise ValueError('on_pause 支持 stop 或 continue')
            resume_from = args.get('checkpoint')
            if resume_from:
                saved = self.suite_checkpoints.get(resume_from)
                if not saved:
                    raise ValueError('checkpoint 不存在或已使用；先核对已完成结果，勿重放写操作')
                prepared = saved['remaining']
                allow_writes = saved['allow_writes']
                case_id = case_id or saved.get('case_id')
                on_pause = args.get('on_pause', saved.get('on_pause', 'stop'))
                resume_actions = args.get('resume_actions')
                if resume_actions is not None:
                    if not isinstance(resume_actions, list) or not 1 <= len(resume_actions) <= 50:
                        raise ValueError('resume_actions 需要 1–50 个动作')
                    paused_case = saved.get('paused_case')
                    if not paused_case:
                        raise ValueError('checkpoint 没有可续跑的暂停用例')
                    allowed = saved.get('allowed_actions') or []
                    if 'revise_case' not in allowed and not actions_are_read_only(resume_actions):
                        raise ValueError('该检查点处于未知写结果，只允许只读回查；不能通过 resume_actions 写操作')
                    stages = [{'name': '续跑', 'actions': resume_actions}]
                    steps = prepare_flow(stages, allow_writes)
                    prepared = [{'id': f"{paused_case['id']}-continued",
                                 'name': paused_case['name'] + '（续跑）', 'stages': stages,
                                 'steps': steps, 'cleanup': None}] + prepared
                elif not prepared:
                    raise ValueError('checkpoint 没有剩余用例；要续跑暂停用例请传 resume_actions')
            else:
                if 'cases' not in args:
                    raise ValueError('run_suite 需要 cases，或暂停后传 checkpoint 继续剩余用例')
                prepared = compile_suite(args['cases'], allow_writes,
                                         strict=not self.replaying_suite, allow_small=self.allow_small_suites)
            if resume_from:
                self.suite_checkpoints.pop(resume_from, None)
            if self.page_lock.locked():
                raise ToolFailure('页面正在执行其他动作，套件尚未开始')
            async with self.page_lock:
                eng = await asyncio.wait_for(self.eng(), READ_TIMEOUT)
                deadline = time.monotonic() + timeout
                case_results = []
                completed_cases = 0
                first_pause = None
                try:
                    paused_at = None
                    for index, case in enumerate(prepared):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise asyncio.TimeoutError
                        ident = f'{case_id}:{case["id"]}' if case_id else case['id']
                        before = await table_snapshot(eng) if (self.acceptance or self.workspace) else None
                        mark = eng.mark()
                        flow = run_flow(eng, case['stages'], allow_writes,
                                        record=self.quality.plan_result)
                        result = await asyncio.wait_for(flow, remaining)
                        if case.get('cleanup'):
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise asyncio.TimeoutError
                            cleaned = await asyncio.wait_for(
                                execute_until(eng, case['cleanup'], allow_writes), remaining)
                            result['cleanup'] = {
                                'status': cleaned['status'], 'reason': cleaned.get('reason'),
                                'detail': cleaned.get('detail'), 'assertions': cleaned.get('assertions', []),
                                'evidence': cleaned.get('evidence', []), 'pause': cleaned.get('pause'),
                            }
                            if cleaned.get('evidence'):
                                result.setdefault('evidence', []).extend(cleaned['evidence'])
                            if result['status'] == 'completed' and cleaned['status'] != 'completed':
                                result['status'] = 'paused'
                                result['reason'] = 'cleanup_failed'
                                result['detail'] = cleaned.get('detail') or cleaned.get('reason')
                                result['pause'] = cleaned.get('pause')
                        if case.get('readback'):
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise asyncio.TimeoutError
                            rows = result.get('stages') or []
                            stage = len(rows) or 1
                            step = rows[-1].get('completed', result.get('completed', 0)) if rows else result.get('completed', 0)
                            auto_rows = await asyncio.wait_for(
                                _auto_readbacks(eng, mark, case['readback'], stage, step,
                                                wait=min(READBACK_WAIT, remaining)), remaining)
                            result.setdefault('assertions', []).extend(auto_rows)
                            stages = result.get('stages') or []
                            if stages:
                                stages[-1].setdefault('assertions', []).extend(auto_rows)
                            self.quality.assertion_result(auto_rows)
                            if result['status'] == 'completed' and any(row['status'] != 'passed' for row in auto_rows):
                                reason = 'readback_failed'
                                detail = '；'.join(row.get('failure') or '' for row in auto_rows)
                                result.update(status='paused', reason=reason, detail=detail,
                                              pause=pause_summary(reason, detail, result.get('completed', 0),
                                                                  result.get('planned', 0), result.get('writes', 0)))
                        self.flow_count += 1
                        self.quality.flow_result(result)
                        await self._finalize_plan(eng, 'run_suite', case, ident, mark, before, result)
                        case_results.append({'id': ident, 'name': case['name'], **result})
                        if result['status'] == 'completed':
                            completed_cases += 1
                        else:
                            if first_pause is None:
                                first_pause = result.get('pause')
                            if on_pause != 'continue':
                                paused_at = index
                                break
                except asyncio.TimeoutError:
                    raise ToolFailure(
                        f'套件超过 {timeout} 秒，已完成 {completed_cases}/{len(prepared)} 个用例。'
                        '先回查已发请求，勿直接重跑；用 quality_report 查看已落盘结果') from None
                paused = completed_cases < len(prepared)
                checkpoint = None
                if paused and paused_at is not None:
                    checkpoint = uuid4().hex[:16]
                    paused_case_result = next((item for item in case_results if item['status'] != 'completed'), None)
                    allowed_actions = (_exception_pack(paused_case_result, checkpoint) or {}).get('allowed_actions', [])
                    self.suite_checkpoints[checkpoint] = {
                        'remaining': prepared[paused_at + 1:], 'allow_writes': allow_writes,
                        'on_pause': on_pause, 'case_id': case_id,
                        'paused_case': prepared[paused_at], 'pause': first_pause,
                        'allowed_actions': allowed_actions,
                    }
                    while len(self.suite_checkpoints) > 16:
                        self.suite_checkpoints.pop(next(iter(self.suite_checkpoints)))
                self.suite_count += 1
                self.suite_cases += len(prepared)
                self.suite_completed += completed_cases
                result = {
                    'status': 'paused' if paused else 'completed', 'resumed': bool(resume_from),
                    'cases_total': len(prepared), 'cases_completed': completed_cases,
                    'cases_remaining': len(prepared) - completed_cases,
                    'actions_total': sum(item.get('actions_total', 0) for item in case_results),
                    'actions_completed': sum(item.get('actions_completed', 0) for item in case_results),
                    'assertions_total': sum(len(item.get('assertions', [])) for item in case_results),
                    'assertions_passed': sum(1 for item in case_results for assertion in item.get('assertions', [])
                                             if assertion.get('ok') is True),
                    'assertions_failed': sum(1 for item in case_results for assertion in item.get('assertions', [])
                                             if assertion.get('ok') is False),
                    'assertions_not_evaluated': sum(1 for item in case_results for assertion in item.get('assertions', [])
                                                    if assertion.get('status') == 'not_evaluated'),
                    'assertions_blocked': sum(1 for item in case_results for assertion in item.get('assertions', [])
                                              if assertion.get('status') == 'blocked'),
                    'probe_cases': sum(bool(case.get('probe')) for case in prepared),
                    'readback_waived': sum(bool(case.get('no_readback_reason')) for case in prepared),
                    'cases': case_results, 'pause': first_pause if paused else None,
                    'checkpoint': checkpoint,
                    'checkpoint_cases': len(prepared) - paused_at - 1 if checkpoint else 0,
                    'page': case_results[-1].get('page') if case_results else None,
                    'evidence': [item for case_result in case_results for item in case_result.get('evidence', [])
                                 if isinstance(item, dict)],
                }
                if paused:
                    paused_case_result = next((item for item in case_results if item['status'] != 'completed'), None)
                    exception = _exception_pack(paused_case_result, checkpoint)
                    if exception:
                        result['exception'] = exception
                if not paused and args.get('save', True):
                    saved_name = _save_replayable_suite(
                        self.workspace, prepared, self.acceptance.origin if self.acceptance else None,
                        case_results[-1].get('page') if case_results else None)
                    if saved_name:
                        result['saved_suite'] = saved_name
                if resume_from and resume_actions is not None and not paused and self.workspace:
                    draft = _write_resume_draft(self.workspace, saved, resume_actions,
                                                self.acceptance.origin if self.acceptance else None)
                    if draft:
                        result['learned_draft'] = draft
                return json.dumps(result, ensure_ascii=False)
        if name == 'replay_suite':
            if not self.workspace:
                raise PolicyError('replay_suite 仅限黑盒工作区')
            from pathlib import Path
            rel = Path(args['path'])
            if rel.is_absolute() or len(rel.parts) != 2 or rel.parts[0] != 'scenarios' or rel.suffix != '.json':
                raise ValueError('path 需要 run_suite 返回的 scenarios/suite-*.json 相对路径')
            file = self.workspace.root / rel
            if file.is_symlink() or file.resolve() != file or not file.is_file():
                raise ValueError('固化套件不存在或路径无效')
            data = json.loads(file.read_text(encoding='utf-8'))
            if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('cases'), list):
                raise ValueError('固化套件格式无效')
            nested = {'cases': data['cases'], 'on_pause': args.get('on_pause', 'stop'),
                      'timeout_seconds': args.get('timeout_seconds', BATCH_TIMEOUT), 'save': False}
            if 'allow_writes' in args:
                nested['allow_writes'] = args['allow_writes']
            if case_id:
                nested['case_id'] = case_id
            self.replaying_suite = True
            try:
                replayed = json.loads(await self._dispatch('run_suite', nested))
            finally:
                self.replaying_suite = False
            replayed['replayed_from'] = rel.as_posix()
            return json.dumps(replayed, ensure_ascii=False)
        if name in ('execute_until','run_flow'):
            from .executor import execute_until

            timeout = args.get('timeout_seconds', BATCH_TIMEOUT)
            if type(timeout) is not int or not 1 <= timeout <= 150:
                raise ValueError('timeout_seconds 需要 1–150 之间的整数')
            if self.page_lock.locked():
                raise ToolFailure('页面正在执行其他动作，计划尚未开始')
            async with self.page_lock:
                eng = await asyncio.wait_for(self.eng(), READ_TIMEOUT)
                vision = args.get('vision', 'off')
                if vision not in ('off', 'auto'):
                    raise ValueError('vision 支持 off 或 auto')
                plan = {k: v for k, v in args.items() if k not in ('timeout_seconds', 'vision', 'include')}
                if self.workspace:
                    plan.setdefault('allow_writes', True)
                mark = eng.mark()
                before = await table_snapshot(eng) if (self.acceptance or self.workspace) else None
                try:
                    if name == 'run_flow':
                        from .flow import run_flow
                        self.flow_count += 1
                        flow = run_flow(eng, **plan, record=self.quality.plan_result)
                        result = await asyncio.wait_for(flow, timeout)
                    else:
                        result = await asyncio.wait_for(execute_until(eng, **plan), timeout)
                except asyncio.TimeoutError:
                    raise ToolFailure(f'计划超过 {timeout} 秒，已停止后续动作。请先回查页面和请求，勿直接重跑') from None
                if name == 'run_flow':
                    self.quality.flow_result(result)
                else:
                    self.quality.plan_result(result)
                await self._finalize_plan(eng, name, args, case_id, mark, before, result)
                reason = result.get('reason') or (result.get('pause') or {}).get('reason')
                if vision == 'auto' and reason in ('unknown_state', 'unexpected_dialog', 'not_ready'):
                    try:
                        frame = await eng.conn.call('Page.captureScreenshot', {'format': 'jpeg', 'quality': 75}, timeout=2)
                        result['image'] = frame['data']
                        self.quality.image(frame['data'], False, len(frame['data']))
                    except Exception as exc:
                        result['vision_error'] = str(exc)[:160]
                if args.get('include'):
                    result = project_plan(result, args['include'])
                return json.dumps(result, ensure_ascii=False)
        if name == 'metrics':
            return json.dumps({**self.quality.metrics(), 'flows':self.flow_count, **self.protection(),
                               'suites':self.suite_status(),
                               'write_audit':self.audit.summary(),
                               'workspace':self.workspace_status(),
                               'test_data':self.ledger.entries[-30:], 'policy': {'mode':self.policy.mode,
                               'raw_js':self.policy.js, 'blocked':self.blocked, 'batch_js_started':self.js_started}}, ensure_ascii=False)
        if name in mcp_quality.OFFLINE:
            result = await asyncio.to_thread(self.quality.offline, name, args)
            return json.dumps(result, ensure_ascii=False)
        if name == "network" and self.engine is not None:
            # 历史记录已在 Python 内存里，不向页面发命令，也无需等待页面锁。
            return await self._call(self.engine, name, args)
        if name in ("run_scenario", "execute_plan", "field_validation", "field_validation_batch"):
            if self.page_lock.locked():
                raise ToolFailure("页面正在执行其他动作，场景尚未开始")
            async with self.page_lock:
                try:
                    eng = await asyncio.wait_for(self.eng(), READ_TIMEOUT)
                except asyncio.TimeoutError:
                    raise ToolFailure(f"接管浏览器超过 {READ_TIMEOUT} 秒，场景尚未开始") from None
                # 场景已经启动后保留自己的回滚和清理路径。
                stop_requested = asyncio.Event()
                self.active_scenario = (asyncio.current_task(), stop_requested)
                try:
                    if name == 'field_validation_batch':
                        from .field_cases import field_validation
                        fields = args.get('fields')
                        if not isinstance(fields, list) or not 2 <= len(fields) <= 8:
                            raise ValueError('fields 需要 2–8 个字段校验组')
                        rows = []
                        for index, spec in enumerate(fields, 1):
                            if (not isinstance(spec, dict) or not isinstance(spec.get('field'), str)
                                    or not isinstance(spec.get('cases'), list)):
                                raise ValueError(f'第 {index} 组需要 field 和 cases')
                            sub = {key: value for key, value in spec.items() if key != 'id'}
                            result = await field_validation(eng, stop=stop_requested, **sub)
                            self.quality.field_result(result)
                            ident = spec.get('id') or spec['field']
                            full_id = f'{case_id}:{ident}' if case_id else ident
                            if self.acceptance:
                                self.acceptance.exploration.record('field_validation', full_id, result)
                            rows.append({'id': full_id, **result})
                        status = 'passed' if all(row.get('status') == 'passed' for row in rows) else 'review'
                        return json.dumps({
                            'status': status, 'fields_total': len(rows),
                            'fields_passed': sum(row.get('status') == 'passed' for row in rows),
                            'cases_total': sum(row.get('total', 0) for row in rows),
                            'cases_passed': sum(row.get('passed', 0) for row in rows),
                            'fields': rows,
                        }, ensure_ascii=False)
                    if name == 'field_validation':
                        from .field_cases import field_validation
                        result = await field_validation(eng, stop=stop_requested, **args)
                        self.quality.field_result(result)
                        if self.acceptance:
                            self.acceptance.exploration.record(name,case_id,result)
                        return json.dumps(result, ensure_ascii=False)
                    return await self._call(eng, name, args, stop_requested=stop_requested)
                finally:
                    self.active_scenario = None

        progress = BatchProgress() if name == "batch" else None
        timeout = args.get("timeout_seconds", BATCH_TIMEOUT) if progress else READ_TIMEOUT
        if progress and (type(timeout) is not int or not 1 <= timeout <= 150):
            raise ValueError("timeout_seconds 需要 1–150 之间的整数")
        if name in ("act", "api"):
            timeout = 25
        try:
            if progress:
                return await self._bounded_batch(args, progress, timeout)
            return await asyncio.wait_for(self._serialized_call(name, args, progress), timeout)
        except asyncio.TimeoutError:
            if progress:
                recent = "\n".join(progress.output[-5:])[-1500:]
                detail = f"batch 超过 {timeout} 秒，停在{progress.current}。请先核对页面和请求记录，再决定是否重跑。"
                if progress.running_file:
                    detail += " 场景会停止启动新步骤，并处理已有回滚或清理。"
                raise ToolFailure(f"{recent}\n{detail}".lstrip()) from None
            raise ToolFailure(f"{name} 超过 {timeout} 秒，请检查页面是否响应或是否还有动作在运行") from None

    async def _live_state(self, since=None, wait_ms=0, vision=None, delta=False, preload=True, full=False):
        if type(delta) is not bool:
            raise ValueError('delta 需要布尔值')
        if type(full) is not bool:
            raise ValueError('full 需要布尔值')
        if vision not in (None, 'stream', 'off'):
            raise ValueError('vision 支持 stream 或 off')
        eng = self.engine
        if not eng or eng.conn.closed:
            async with self.page_lock:
                eng = await asyncio.wait_for(self.eng(), READ_TIMEOUT)
        if not eng.live.state:
            await asyncio.wait_for(eng.live_sync(), READ_TIMEOUT)
        auto = since is None
        if not full and auto and self.live_cursor:
            since = self.live_cursor
        elif auto and (delta or wait_ms):
            since = self.live_cursor or (eng.live.cursor if wait_ms else None)
        if vision == 'stream':
            await eng.vision.start(eng.conn)
        elif vision == 'off':
            await eng.vision.stop(eng.conn)
        result = await eng.live.read(since, wait_ms)
        if result.get('reset'):
            self.quality.cursor_resets += 1
        origin = eng.live.state.get('origin')
        if not self.workspace and preload and origin and origin not in self.reviewed:
            try:
                review = await asyncio.to_thread(startup_review, origin, self.ledger.site)
                if review:
                    result['regression'] = review
            except (ValueError, OSError) as exc:
                result['regression'] = {'warning':str(exc)[:160]}
            self.reviewed.add(origin)
        if auto and preload and self.engine is eng:
            # 并发等待者共享进度，显式 since 可独立回放，不能回退自动游标。
            previous = self.live_cursor or ''
            if not previous.startswith(eng.live.session + ':') or int(previous.split(':')[1]) <= int(result['cursor'].split(':')[1]):
                self.live_cursor = result['cursor']
        changed = since is None or bool(result.get('events') or result.get('reset'))
        return json.dumps({**result, 'changed': changed, 'streaming': eng.vision.active,
                           **self.protection()}, ensure_ascii=False)

    async def _bounded_batch(self, args: dict, progress: BatchProgress, timeout: int) -> str:
        task = asyncio.create_task(self._serialized_call("batch", args, progress))
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if progress.running_file and not task.done():
                progress.stop_requested.set()
                self.finishing_files.add(task)
                task.add_done_callback(self._finish_file)
            else:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            raise

    def _finish_file(self, task: asyncio.Task):
        self.finishing_files.discard(task)
        if not task.cancelled():
            task.exception()

    def cancel(self, task: asyncio.Task):
        if self.active_scenario and task is self.active_scenario[0]:
            self.active_scenario[1].set()
        else:
            task.cancel()

    async def _serialized_call(self, name: str, args: dict, progress: BatchProgress | None) -> str:
        """act / batch 自动回带一行状态：agent 不必再调一次 page_state。"""
        if name == "fixture_image":
            return json.dumps(fixture_image(**args), ensure_ascii=False)
        async with self.page_lock:
            return await self._page_call(name, args, progress)

    async def _page_call(self, name: str, args: dict, progress: BatchProgress | None) -> str:
        eng = await self.eng()
        if name not in ("act", "batch"):
            return await self._call(eng, name, args)
        mark = eng.mark() if name == "act" else None
        failure = None
        try:
            text = await self._call(eng, name, args, progress)
        except ToolFailure as e:
            failure = e
            text = str(e)
        try:
            text = f"{text}\n· {format_state(await asyncio.wait_for(eng.state(mark), 0.75))}"
        except Exception:
            pass
        if failure:
            raise ToolFailure(text) from failure
        return text

    async def _call(self, eng: Engine, name: str, args: dict, progress: BatchProgress | None = None,
                    *, stop_requested: asyncio.Event | None = None) -> str:
        if name == 'query_ui':
            from .query_ui import query_ui
            key = self._query_key(eng, args)
            if key in self.query_cache:
                result = dict(self.query_cache[key])
                result.update(cached=True, changed=False, since=eng.live.cursor)
                return json.dumps(result, ensure_ascii=False)
            result = await query_ui(eng, **args)
            self.query_cache[key] = result
            return json.dumps(result, ensure_ascii=False)
        if name in ("execute_plan", "inspect_feature", "layout", "verify_persistence"):
            result = await self.quality.run(name, args, eng, stop_requested)
            text = json.dumps(result, ensure_ascii=False)
            if isinstance(result, dict) and (result.get("fails") or result.get("status") == "review"):
                raise ToolFailure(text)
            return text
        if name == "page_state":
            return format_dump(await eng.dump())
        if name == "find":
            return json.dumps(await eng.find(**args), ensure_ascii=False)
        if name == "options":
            return json.dumps(await eng.options(**args), ensure_ascii=False)
        if name == "table":
            return json.dumps(await eng.table(**args), ensure_ascii=False)
        if name == "network":
            data = eng.network(**args)
            if isinstance(data, dict) and data.get('state') == 'pending':
                deadline = time.monotonic() + .5
                while time.monotonic() < deadline and data.get('state') == 'pending':
                    await asyncio.sleep(.025)
                    data = eng.network(**{**args, 'request_id':data['request_id']})
            return json.dumps(data, ensure_ascii=False)
        if name == "act":
            from .scenario import execute_action

            action = args.get("action")
            arg = args.get("text")
            if "ref" in args:
                arg = await self.quality.snapshots.resolve(eng, args)
            elif action in CONTROL_ACTIONS:
                from .ops import control_argument

                arg = args["spec"] if "spec" in args else control_argument(action, arg or "")
                if action == "hover" and isinstance(arg, str) and (args.get("role") or args.get("row")):
                    arg = {"text": arg, "role": args.get("role"), "row": args.get("row")}
            elif action == "click":
                arg = {"text": arg, "row": args.get("row")}
            elif action in ("fill", "select"):
                key = "value" if action == "fill" else "option"
                arg = {"row": args["row"], key: args["value"]} if args.get("row") else {arg: args["value"]}
                if action == "select" and "search" in args:
                    if args.get("row"):
                        arg["search"] = args["search"]
                    else:
                        arg = {args["text"]: {key: args["value"], "search": args["search"]}}
            elif action == "open":
                arg = {"row": args.get("row", ""), "action": arg}
            result = await execute_action(eng, action, arg)
            label = (result or {}).get("route") or args.get("text") or ""
            return f"✓ {action} {label}".rstrip()
        if name == "batch":
            from .ops import run_lines

            script = args.get("script", "")
            if not isinstance(script, str) or not any(line.strip() and not line.lstrip().startswith("#")
                                                       for line in script.splitlines()):
                raise ToolFailure("batch 的 script 需要至少一条命令，每行一条")
            lines = [line.strip() for line in script.splitlines() if line.strip() and not line.lstrip().startswith('#')]
            if not args.get('keep_going') and all(line.startswith('checkbox ') for line in lines):
                from .executor import execute_until
                actions = [{'checkbox':json.loads(line.partition(' ')[2])} for line in lines]
                progress.step(1,'checkbox')
                result = await execute_until(eng, actions)
                self.quality.plan_result(result)
                if result['reason']:
                    raise ToolFailure(f"矩阵已完成 {result['completed']}/{result['planned']}，暂停 {result['reason']}。先回查，不重放。")
                return '\n'.join(['✓ checkbox']*len(lines)) + '\n矩阵已核对。连续编辑可使用 run_flow 的 matrix_edit。'
            def on_step(index, command):
                progress.step(index, command)
                if command == 'js':
                    self.js_started += 1

            res = await run_lines(eng, script.splitlines(), emit=progress.output.append, on_step=on_step,
                                  keep_going=bool(args.get("keep_going")),
                                  stop_requested=progress.stop_requested,
                                  allow_irreversible=bool(args.get("allow_irreversible")))
            progress.running_file = False
            out = "\n".join(progress.output)
            if res["writes"]:
                out += "\n写请求：" + ", ".join(f"{w['method']} {w['url'][:80]}" for w in res["writes"])
            if res["errors"]:
                raise ToolFailure(out)
            progress.current = "末尾状态回读"
            return out or "（无输出）"
        if name == "run_scenario":
            from . import scenario as sc

            path, inline = args.get("path"), args.get("scenario")
            if bool(path) == (inline is not None):
                raise ValueError("run_scenario 请选择 path 或 scenario")
            if args.get("resume") and not args.get("journal"):
                raise ValueError("resume 需要 journal")
            data = sc.bind_parameters(sc.load(path) if path else inline, args.get("params"))
            why = sc.validate(data, allow_irreversible=bool(args.get("allow_irreversible")))
            if why:
                raise ValueError(why)
            ledger = None
            if 'test_data' in args:
                ledger = self.ledger.begin(args['test_data'], data, args, eng.target.get('url'))
            only = args.get("only")
            journal = sc.Journal(args["journal"], data, only, bool(args.get("resume"))) if args.get("journal") else None
            started = time.monotonic()
            res = await sc.run(eng, data, shots_dir=args.get("shots") or data.get("shots_dir"),
                               verbose=False, stop_on_fail=True, only=only, journal=journal,
                               stop_requested=stop_requested,
                               allow_irreversible=bool(args.get("allow_irreversible")))
            self.quality.scenario(res)
            tracked = self.ledger.finish(ledger, res) if ledger else None
            passed = sum(1 for r in res if r["ok"])
            paused = any(r.get("paused") for r in res)
            status = "paused" if paused else ("passed" if passed == len(res) else "failed")
            text = f"{status} · {passed}/{len(res)} 通过 · {time.monotonic() - started:.2f}s"
            if tracked:
                text += '\ntest_data ' + json.dumps(tracked, ensure_ascii=False)
            if args.get("report"):
                text += f"\n报告 {sc.write_report(res, args['report'], data.get('name', ''), data.get('source'))}"
            for item in (r for r in res if not r["ok"]):
                ev = item["evidence"]
                detail = {"diagnosis": item.get("diagnosis"), "step": item["index"], "action": item["action"], "ms": item["ms"],
                          "fails": item["fails"], "route": ev.get("route"), "shot": ev.get("shot"),
                          "requests": [{k: request.get(k) for k in ("method", "url", "status", "ms", "error")}
                                       for request in ev.get("requests", [])]}
                text += "\n" + json.dumps(detail, ensure_ascii=False)
            for item in (r for r in res if r.get("captured")):
                text += "\n结果 " + json.dumps(item["captured"], ensure_ascii=False)
            if paused and journal:
                text += f"\n检查点 {journal.path}（同场景传 resume=true）"
            if status == "failed":
                raise ToolFailure(text)
            return text
        if name == "api":
            res = await eng.api(args["method"], args["path"], args.get("body"), args.get("base"))
            if res['status'] in (401,403):
                return (f"{res['status']} {args['method'].upper()} 请求被拒绝。检查账号权限，使用已授权页面操作。"
                        '历史响应仅用于取证，可用 network 传 path、status 和 fields 查询，不能证明本次请求成功。')
            return f"{res['status']} {args['method'].upper()} {args['path']}\n{res['body'][:1500]}"
        if name == "shot":
            return await eng.shot(args["path"])
        raise RuntimeError(f"未知工具 {name}")

    def report(self):
        metrics, writes = self._metrics_snapshot()
        result = {'metrics':metrics, 'test_data':self.ledger.entries[-30:], 'flows':self.flow_count,
                  **self.protection(), 'blocked':self.blocked, 'write_audit':writes,
                  'workspace':self.workspace_status(),
                  'evidence':self.evidence[-30:]}
        if self.acceptance:
            result['acceptance'] = self.acceptance.summary(write_audit=writes)
            result['file'] = self.acceptance.save(result['metrics'],writes)
        elif self.quality.last is not None:
            result['last_run'] = self.quality.summary()
        return result

    async def close(self):
        if self.finishing_files:
            await asyncio.gather(*self.finishing_files, return_exceptions=True)
        if self.engine:
            await self.engine.close()
        if self.acceptance:
            self.report()


def send(payload: dict):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


async def _reply_tool(srv: Server, mid, params: dict, cancelled: set):
    try:
        name = params["name"]
        args = params.get("arguments", {})
        if not isinstance(args, dict):
            raise ValueError("工具 arguments 需要 JSON 对象")
        text = await srv.call(name, args)
        result = {"content": [{"type": "text", "text": text}]}
        if name == 'live_frame' and not text.startswith('{'):
            result = {'content': [{'type': 'image', 'mimeType': 'image/jpeg', 'data': text}]}
            eng = srv.frame_engine(args) if hasattr(srv,'frame_engine') else srv.engine
            result['content'].append({'type': 'text', 'text': json.dumps(eng.vision.last_region)})
        elif name == 'execute_until' and args.get('vision') == 'auto':
            summary = json.loads(text)
            if image := summary.pop('image', None):
                result['content'][0]['text'] = json.dumps(summary, ensure_ascii=False)
                result['content'].append({'type': 'image', 'mimeType': 'image/jpeg', 'data': image})
    except asyncio.CancelledError:
        return
    except Exception as error:
        text = str(error) if isinstance(error, ToolFailure) else f"错误：{str(error)[:400]}"
        result = {"content": [{"type": "text", "text": text}], "isError": True}
    if mid not in cancelled:
        send({"jsonrpc": "2.0", "id": mid, "result": result})


def _utf8_stdio():
    """Windows 默认用本地编码且会把 \\n 翻译成 \\r\\n：MCP 行分隔 JSON 必须固定成 UTF-8 + \\n。"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass
    try:
        sys.stdout.reconfigure(newline="\n")
    except (AttributeError, OSError, ValueError):
        pass


async def serve(open_browser: Callable[[], Awaitable[Engine]] | None, *, policy=None, site=None, workspace=None, switchable=False):
    _utf8_stdio()
    guide = blackbox.skill_text() if workspace else INSTRUCTIONS
    if switchable:
        from .session_modes import SessionModes, GUIDE
        srv = SessionModes(workspace,open_browser,site)
        guide = GUIDE + guide
    elif workspace and workspace.dynamic and not workspace.origin:
        from .dynamic_session import DynamicSession
        srv = DynamicSession(workspace)
    else:
        srv = Server(open_browser, policy=policy, site=site, workspace=workspace)
    loop = asyncio.get_running_loop()
    pending: dict[int | str, asyncio.Task] = {}
    cancelled: set[int | str] = set()

    def forget(mid):
        pending.pop(mid, None)
        cancelled.discard(mid)

    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        mid = msg.get("id")
        if mid is not None and type(mid) not in (str, int):
            continue
        method = msg.get("method")
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": PROTOCOL,
                "instructions": srv.policy.instructions + guide,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "aitest", "version": VERSION},
            }})
        elif method == "notifications/initialized":
            continue
        elif method == "notifications/cancelled":
            params = msg.get("params")
            request_id = params.get("requestId") if isinstance(params, dict) else None
            if type(request_id) in (str, int) and (task := pending.get(request_id)) and not task.done():
                cancelled.add(request_id)
                srv.cancel(task)
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": srv.tools}})
        elif method == "tools/call":
            if mid is None or mid in pending:
                continue
            params = msg.get("params")
            task = asyncio.create_task(_reply_tool(srv, mid, params if isinstance(params, dict) else {}, cancelled))
            pending[mid] = task
            task.add_done_callback(lambda _, mid=mid: forget(mid))
        elif method in ("ping",):
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        elif mid is not None:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"未知方法 {method}"}})
    try:
        await asyncio.gather(*pending.values())
    finally:
        await srv.close()
