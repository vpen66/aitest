"""预置验收与页面请求的事后核对。浏览器正常发送请求。"""
import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path
import time
from uuid import uuid4
from urllib.parse import urlsplit

import yaml

from .flow import expand_stages, prepare_flow, run_flow
from .exploration import Exploration
from .mcp_policy import PolicyError
from .web_semantics import http_origin


def validate_phase(phase, recovery=False):
    if not isinstance(phase, dict) or phase.keys() - {'stages', 'writes'}:
        raise ValueError('每个执行阶段需要 stages，可附 writes')
    writes = phase.get('writes', [])
    if not isinstance(writes, list) or len(writes) > 20:
        raise ValueError('writes 需要最多 20 条预期请求')
    for rule in writes:
        if (not isinstance(rule, dict) or set(rule) != {'method', 'url'}
                or rule['method'] not in ('POST','PUT','PATCH','DELETE')
                or not isinstance(rule['url'], str) or not http_origin(rule['url'])
                or urlsplit(rule['url']).fragment or '*' in rule['url']):
            raise ValueError('每条预期请求需要 method 和不含通配符的完整 HTTP(S) url')
    prepare_flow(phase.get('stages'), True)
    actions = [a for stage in expand_stages(phase['stages']) for a in stage['actions']]
    if not any(a.get('expect') or a.get('check') or a.get('expect_rejection') for a in actions):
        raise ValueError('验收需要明确 expect、check 或 expect_rejection')
    if recovery and not (actions[-1].get('check') or actions[-1].get('expect')):
        raise ValueError('恢复阶段最后一步应有回查断言')


def plan_catalog(workspace):
    """预检操作者放入的多站点计划。工具参数不能指定授权文件。"""
    folder = workspace.root/'plans'
    if folder.is_symlink():
        raise ValueError('验收计划目录不允许符号链接')
    files = [workspace.root/'acceptance.yaml', *sorted(folder.glob('*.yaml'))]
    plans = {}
    for file in files:
        if file.is_symlink():
            raise ValueError('验收计划不允许符号链接')
        if not file.exists():
            continue
        gate = Acceptance(workspace,plan_file=file)
        if gate.origin in plans:
            raise ValueError('同一 origin 只能有一份验收计划')
        plans[gate.origin] = gate
    return plans


class Acceptance:
    def __init__(self, workspace, *, plan_file=None):
        self.root = workspace.root
        self.origin = workspace.origin
        self.dynamic = workspace.dynamic
        self.id = time.strftime('%Y%m%d-%H%M%S-') + uuid4().hex[:8]
        self.plan = {}
        self.rows = {}
        self.unmatched = 0
        self.sent = 0
        self.requirements = {}
        self.read = set()
        self.offsets = {}
        self.evidence = []
        self.evidence_details = []
        self.metrics = None
        self.write_audit = None
        self.exploration = Exploration()
        from .history import _manual
        self.warnings = []
        reports = [f for f in workspace.files() if f.startswith('regression/') and f.endswith('.md')]
        self.regression = list(_manual(self.root, reports, self.warnings).values())
        file = self.plan_file = plan_file or self.root / 'acceptance.yaml'
        if file.resolve() != file:
            raise ValueError('验收计划不允许符号链接')
        if not file.exists():
            return
        raw = file.read_bytes()
        self.plan_digest = hashlib.sha256(raw).hexdigest()
        try:
            config = yaml.safe_load(raw)
        except yaml.YAMLError as exc:
            raise ValueError('acceptance.yaml 解析失败，请检查文件格式') from exc
        if not isinstance(config, dict) or not isinstance(config.get('origin'),str):
            raise ValueError('验收计划必须绑定明确的站点 origin')
        if self.dynamic:
            from .blackbox import target_origin
            if target_origin(config['origin']) != config['origin']:
                raise ValueError('验收计划 origin 只允许规范的协议、主机和端口')
            if self.origin is None:
                self.origin = config['origin']  # 启动时仅预检，选站后才允许执行
            elif config['origin'] != self.origin:
                if plan_file:
                    raise ValueError('验收计划与测试站点不一致')
                return
        elif config['origin'] != workspace.origin:
            raise ValueError('验收计划必须绑定当前站点 origin')
        self.plan = config.get('cases')
        if not isinstance(self.plan, dict) or not self.plan:
            raise ValueError('验收计划需要非空 cases')
        for key, case in self.plan.items():
            if not isinstance(key, str) or not key.strip() or not isinstance(case, dict):
                raise ValueError('测试点需要明确 ID 和内容')
            source = case.get('source')
            if (not isinstance(source, str) or Path(source).parts[:1] not in (('requirements',),('contracts',))
                    or not isinstance(case.get('expected'), str) or not case['expected'].strip()):
                raise ValueError(f'{key} 缺少需求文件 source 或预期 expected')
            workspace.files('read', source)
            text = (self.root / source).read_text(encoding='utf-8')
            if not text.strip():
                raise ValueError(f'{key} 的需求文件为空')
            self.requirements[source] = hashlib.sha256(text.encode()).hexdigest()
            validate_phase(case.get('test'))
            if 'authorized' in case and case['authorized'] is not True:
                raise ValueError(f'{key} 已显式禁止执行或 authorized 无效')
            if case.get('retain') is True:
                if ('cleanup' in case or not isinstance(case.get('retain_reason'), str)
                        or not case['retain_reason'].strip()):
                    raise ValueError(f'{key} 显式保留数据需要说明原因且不可同时声明 cleanup')
            if 'cleanup' in case:
                validate_phase(case['cleanup'], recovery=True)
            self.rows[key] = {'status':'pending','source':source,'expected':case['expected']}

    def note_read(self, path, offset, result):
        if path in self.requirements and offset == self.offsets.get(path, 0) and result.get('content'):
            if result.get('next') is None:
                self.read.add(path)
            else:
                self.offsets[path] = result['next']

    async def phase(self, eng, phase, record):
        if await eng.ev('location.origin') != self.origin:
            raise PolicyError('站点已变化，停止执行后续页面动作')
        mark = eng.mark()
        expected = Counter((w['method'],w['url']) for w in phase.get('writes',[]))
        try:
            result = await asyncio.wait_for(run_flow(eng,phase['stages'],True,record=record),90)
        finally:
            # 即便流程取消或超时，也记录此前已观察到的请求。未声明 writes 时只计数。
            actual = Counter((r['method'],r['url']) for r in eng.writes_since(mark))
            self.sent += actual.total()
            if 'writes' in phase:
                self.unmatched += (actual - expected).total()
        mismatch = 'writes' in phase and actual != expected
        return {'ok':result['status']=='completed' and not mismatch,
                'completed':result['completed'], 'planned':result['planned'],
                'observed':actual.total(), 'matched':(actual & expected).total(),
                'reason':result['stages'][-1].get('reason') or ('write_mismatch' if mismatch else None)}

    async def _checked_phase(self, eng, phase, record):
        try:
            return await self.phase(eng, phase, record)
        except asyncio.TimeoutError:
            return {'ok':False, 'reason':'timeout'}
        except (OSError, RuntimeError, ValueError) as exc:
            return {'ok':False, 'reason':type(exc).__name__}

    async def run(self, eng, key, record):
        if key not in self.plan:
            raise PolicyError('请先由操作者在工作区 acceptance.yaml 中定义该测试点')
        case, row = self.plan[key], self.rows[key]
        source = case['source']
        if source not in self.read:
            raise PolicyError(f'执行前先用 blackbox_files 读完 {source}，offset={self.offsets.get(source,0)}')
        plan = self.plan_file
        if plan.resolve() != plan or hashlib.sha256(plan.read_bytes()).hexdigest() != self.plan_digest:
            raise PolicyError('验收计划已改变，停止执行，请重新加载 MCP')
        file = self.root / source
        if file.resolve() != file or hashlib.sha256(file.read_text(encoding='utf-8').encode()).hexdigest() != self.requirements[source]:
            raise PolicyError('需求已改变，请复核计划后重启服务')
        if row['status'] != 'pending':
            raise PolicyError('测试点已执行或中断，请核对报告，不得重复提交')
        row.update(status='in_progress', residual=bool(case['test'].get('writes')))
        self.save()
        start, prior_unmatched = self.sent, self.unmatched
        try:
            row['test'] = await self._checked_phase(eng, case['test'], record)
        except asyncio.CancelledError:
            row['test'] = {'ok':False, 'reason':'cancelled'}
            raise
        finally:
            extra = self.unmatched - prior_unmatched
            row.update(status='review', writes=self.sent-start, residual=None if self.sent>start else False,
                       unverified_requests=extra)
            if row['writes'] > extra and 'cleanup' in case:
                row['cleanup'] = await self._checked_phase(eng, case['cleanup'], record)
                row['residual'] = self.unmatched > prior_unmatched or not row['cleanup']['ok'] or (not case['cleanup'].get('writes')
                                                              and not row.get('test',{}).get('ok'))
            if extra or (row['writes'] and 'writes' in case['test'] and 'cleanup' not in case):
                row['residual'] = True
            if row['writes'] and case.get('retain'):
                row.update(retain_reason=case['retain_reason'],residual=True)
            if row.get('test',{}).get('ok') and row['residual'] is not True:
                row['status'] = 'passed'
            self.save()
        return row

    def summary(self, *, full=False, write_audit=None):
        count = len(self.rows)
        done = sum(r['status'] in ('review','passed') for r in self.rows.values())
        passed = sum(r['status']=='passed' for r in self.rows.values())
        unmatched = sorted({r['ref'] for r in self.regression} - self.rows.keys())
        exploration = self.exploration.summary(full=full)
        outcomes = exploration.get('outcomes', {})
        writes = write_audit or {}
        return {'run_id':self.id,'origin':self.origin,
                'status':('passed' if count and count == passed and not unmatched and not self.warnings else 'review')
                         if count else 'exploration_review',
                'mode':'acceptance' if count else 'exploration',
                'planned_cases':count, 'coverage_mode':'predefined_plan' if count else 'no_predefined_plan',
                'regression':{'manual_review':self.regression[:30], 'missing':unmatched, 'unreadable':self.warnings},
                'total':count,'executed':done,'passed':passed,'coverage_pct':round(100*done/count,1) if count else None,
                'network_policy':'audit','write_guard':'off','exploration':exploration,
                'exploration_runs':exploration.get('runs',0), 'observed':outcomes.get('observed',0),
                'verified':outcomes.get('verified',0), 'paused':outcomes.get('paused',0),
                'expected_interactions':exploration.get('expected_interactions',0),
                'recoverable_business_errors':(exploration.get('pause_classes') or {}).get('recoverable_business_error',0),
                'unexpected_runtime_errors':(exploration.get('pause_classes') or {}).get('unexpected_runtime_error',0),
                'planned_writes_dispatched':self.sent,
                'exploration_writes_dispatched':max(0, writes.get('total',0)-self.sent),
                'write_audit_total':writes.get('total',0),
                'readbacks_verified':(writes.get('readbacks') or {}).get('verified',0),
                'writes_dispatched':self.sent,'writes_dispatched_scope':'planned_acceptance_only',
                'blocked_writes':0,'cases':self.rows,'evidence':self.evidence,
                'evidence_details':self.evidence_details[-100:]}

    def record_evidence(self, item):
        path = item.get('saved') if isinstance(item, dict) else item
        if not isinstance(path, str) or not path:
            return
        if path not in self.evidence:
            self.evidence.append(path)
        if isinstance(item, dict) and not any(row.get('saved') == path for row in self.evidence_details):
            self.evidence_details.append(item)

    def save(self, metrics=None, write_audit=None):
        if metrics is not None:
            self.metrics = metrics
        if write_audit is not None:
            self.write_audit = write_audit
        folder = self.root / 'reports'
        if folder.resolve() != folder:
            raise PolicyError('报告目录不允许符号链接')
        path = folder / ('acceptance-' + self.id + '.json')
        tmp = path.with_suffix('.tmp')
        with tmp.open('x',encoding='utf-8') as stream:
            json.dump({**self.summary(full=True, write_audit=self.write_audit),
                       'metrics':self.metrics,'write_audit':self.write_audit,
                       'snapshot_at':int(time.time())},
                      stream,ensure_ascii=False,indent=2)
        tmp.replace(path)
        return path.name
