"""临时数据沿用场景执行和清理逻辑。只持久化测试别名与状态，不记录请求内容。"""
import json
import re
import time
from uuid import uuid4

from .paths import resolve


class DataLedger:
    def __init__(self, site=None):
        self.site = site
        self.entries = []

    def begin(self, spec, scenario, args, origin):
        if not isinstance(spec, dict) or spec.keys() - {'alias', 'authorized', 'recovery'}:
            raise ValueError('test_data 需要 alias、authorized 和 recovery')
        alias = spec.get('alias')
        if not isinstance(alias, str) or not re.fullmatch(r'[\w.-]{1,64}', alias):
            raise ValueError('alias 请使用非敏感的测试别名')
        recovery = spec.get('recovery')
        if spec.get('authorized') is not True or recovery not in ('delete','restore','disable'):
            raise ValueError('临时数据需明确授权，并指定 delete、restore 或 disable')
        if not (scenario.get('mutates') is True and scenario.get('cleanup') and scenario.get('verify_cleanup')):
            raise ValueError('临时数据场景需要 mutates、cleanup 和 verify_cleanup')
        if args.get('allow_irreversible') or args.get('only') or args.get('resume'):
            raise ValueError('临时数据场景需完整执行，不支持跳过清理、分段或续跑')
        verify = scenario['verify_cleanup']
        if recovery == 'delete' and verify.get('expect_status') not in (404,410):
            raise ValueError('删除后请断言 404 或 410')
        if recovery != 'delete' and not verify.get('expect_json'):
            raise ValueError('恢复或停用后必须回查具体业务字段')
        folder = resolve(site=self.site, origin=origin).root / 'reports' / 'test-data'
        folder.mkdir(parents=True, exist_ok=True)
        entry = {'id':uuid4().hex, 'alias':alias, 'recovery':recovery, 'started':int(time.time()),
                 'status':'pending_review', 'residual':True}
        path = folder / (entry['id'] + '.json')
        self.save(path, entry)
        self.entries.append(entry)
        return path, entry

    @staticmethod
    def save(path, entry):
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(entry, ensure_ascii=False, indent=2), encoding='utf-8')
        tmp.replace(path)

    def finish(self, handle, results):
        path, entry = handle
        cleanup = next((r for r in results if r['action']=='cleanup'), {})
        verified = bool(cleanup.get('ok') and cleanup.get('cleanup_verified'))
        entry.update(status='verified' if verified else 'pending_review',
                     residual=not verified or entry['recovery']=='disable',
                     writes=sum(bool(r.get('wrote')) for r in results), ended=int(time.time()))
        self.save(path, entry)
        return entry


class WriteAudit:
    """按浏览器请求计数。工具名仅表示观察窗口，异步请求不推断因果。"""
    def __init__(self):
        self.engine = None
        self.offset = 0
        self.rows = []
        self.pending = []

    def collect(self, engine, window='background'):
        if engine is not self.engine:
            if self.engine is not None:
                self.collect(self.engine)
            self.engine, self.offset = engine, 0
            self.pending.clear()
        requests = getattr(engine, 'requests', None)
        if not isinstance(requests, list):
            return
        for req in requests[self.offset:]:
            if req.get('method') in ('GET', 'HEAD', 'OPTIONS', None):
                continue
            row = {'seq':len(self.rows)+1, 'window':window, 'method':req['method'],
                   'request_id':req.get('id'), 'ts':req.get('ts')}
            self.rows.append(row)
            self.pending.append((row, req))
        self.offset = len(requests)
        remaining = []
        for row, req in self.pending:
            status = req.get('status')
            if req.get('blocked'):
                outcome = 'blocked'
            elif not req.get('finished') or req.get('network_error') or status is None:
                outcome = 'unknown'
            elif 200 <= status < 300:
                outcome = 'http_success'
            else:
                outcome = 'http_other'
            row.update(status=status, outcome=outcome)
            if not req.get('finished'):
                remaining.append((row, req))
        self.pending = remaining

    def summary(self):
        from collections import Counter
        counts = Counter(row['outcome'] for row in self.rows)
        return {'total':len(self.rows), 'outcomes':dict(counts), 'recent':self.rows[-30:],
                'truncated':len(self.rows)>30, 'needs_readback':len(self.rows)-counts['blocked']}
