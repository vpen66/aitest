"""临时数据沿用场景执行和清理逻辑。只持久化测试别名与状态，不记录请求内容。"""
import json
import re
import time
from urllib.parse import urlsplit
from uuid import uuid4

from .paths import resolve
from .network_fields import PRIVATE, SECRET_VALUE


def _readback_preview(record, limit=8):
    """只预览已捕获 GET 的少量脱敏标量，供显式断言使用，不改变 verified 状态。"""
    if not isinstance(record, dict) or record.get('resp_truncated'):
        return {}
    try:
        data = json.loads(record.get('resp'))
    except (TypeError, ValueError):
        return {}
    out = {}

    def walk(value, path, depth):
        if len(out) >= limit or depth > 5:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, f'{path}.{key}' if path else str(key), depth + 1)
        elif isinstance(value, list):
            for index, child in enumerate(value[:3]):
                walk(child, f'{path}.{index}' if path else str(index), depth + 1)
        elif path and isinstance(value, (str, int, float, bool)) and value is not None:
            if not PRIVATE.search(re.sub(r'[^\w]|_', '', path)) and not SECRET_VALUE.search(str(value)):
                out[path] = value

    walk(data, '', 0)
    return out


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
        for request_index, req in enumerate(requests[self.offset:], self.offset):
            if req.get('method') in ('GET', 'HEAD', 'OPTIONS', None):
                continue
            row = {'seq':len(self.rows)+1, 'window':window, 'method':req['method'],
                   'request_id':req.get('id'), 'ts':req.get('ts'),
                   '_path':req.get('url', '').split('?', 1)[0],
                   '_order':request_index, '_engine':id(engine), '_verified':[], '_failed':[]}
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

    @staticmethod
    def _compatible(write_path, read_path):
        write, read = write_path.rstrip('/'), read_path.rstrip('/')
        return write == read or write.startswith(read + '/') or read.startswith(write + '/')

    def note_assertions(self, eng, assertions):
        """只有通过的网络回读断言才把写请求标为 verified。"""
        requests = getattr(eng, 'requests', [])
        by_id = {record.get('id'): index for index, record in enumerate(requests)}
        for assertion in assertions or []:
            if assertion.get('status') not in ('passed', 'failed'):
                continue
            request_id = (assertion.get('actual') or {}).get('request_id')
            for request_id in [request_id] if request_id else []:
                index = by_id.get(request_id)
                if index is None:
                    continue
                read = requests[index]
                if read.get('method') not in ('GET', 'HEAD'):
                    continue
                path = read.get('url', '').split('?', 1)[0]
                candidates = [row for row in self.rows if row.get('outcome') != 'blocked'
                              and row.get('_engine') == id(eng)
                              and row.get('_order', index + 1) < index
                              and self._compatible(row.get('_path', ''), path)]
                if candidates:
                    target = candidates[-1]
                    bucket = target['_verified'] if assertion.get('status') == 'passed' else target['_failed']
                    if request_id not in bucket:
                        bucket.append(request_id)

    def readback_candidates(self, eng, limit=5):
        """返回未 verified 写请求及已捕获的 GET 候选，供模型直接补断言。"""
        requests = getattr(eng, 'requests', [])
        out = []
        for row in reversed(self.rows):
            if row.get('outcome') == 'blocked' or row.get('_verified') or row.get('_failed'):
                continue
            if row.get('_engine') != id(eng):
                continue
            later = [record for record in requests[row.get('_order', len(requests)) + 1:]
                     if record.get('method') in ('GET', 'HEAD') and record.get('finished')
                     and 200 <= (record.get('status') or 0) < 300
                     and self._compatible(row.get('_path', ''), record.get('url', '').split('?', 1)[0])]
            item = {'write_request_id': row.get('request_id'), 'method': row.get('method'),
                    'path': urlsplit(row.get('_path', '')).path[:240]}
            if later:
                read = later[-1]
                item.update(readback_request_id=read.get('id'), readback_method=read.get('method'),
                            readback_status=read.get('status'), state='observed')
                read_path = urlsplit(read.get('url', '')).path
                item['suggested_expect'] = {'response': {
                    'method':read.get('method'), 'path_exact':read_path, 'status':read.get('status')}}
                preview = _readback_preview(read)
                if preview:
                    item['observed_fields'] = preview
            else:
                item['state'] = 'pending'
            out.append(item)
            if len(out) == limit:
                break
        return out

    @staticmethod
    def _public(row):
        return {key: value for key, value in row.items() if not key.startswith('_')}

    def summary(self):
        from collections import Counter
        counts = Counter(row['outcome'] for row in self.rows)
        requests = getattr(self.engine, 'requests', [])
        pending = 0
        verified = failed = observed = 0
        for row in self.rows:
            if row.get('outcome') == 'blocked':
                continue
            if row.get('_verified'):
                verified += 1
                continue
            if row.get('_failed'):
                failed += 1
                continue
            if row.get('_engine') != id(self.engine):
                pending += 1
                continue
            later = [record for record in requests[row.get('_order', len(requests)) + 1:]
                     if record.get('method') in ('GET', 'HEAD') and record.get('finished')
                     and 200 <= (record.get('status') or 0) < 300
                     and self._compatible(row.get('_path', ''), record.get('url', '').split('?', 1)[0])]
            if later:
                observed += 1
            else:
                pending += 1
        nonblocked = [row for row in self.rows if row.get('outcome') != 'blocked']
        successful = sum(200 <= (row.get('status') or 0) < 300 for row in nonblocked)
        rejected = sum(400 <= (row.get('status') or 0) < 500 for row in nonblocked)
        failed_count = sum((row.get('status') or 0) >= 500 for row in nonblocked)
        unknown = sum(row.get('outcome') == 'unknown' for row in nonblocked)
        other = len(nonblocked) - successful - rejected - failed_count - unknown
        return {'total':len(self.rows), 'outcomes':dict(counts), 'recent':[self._public(row) for row in self.rows[-30:]],
                'truncated':len(self.rows)>30, 'needs_readback':pending + observed + failed,
                'writes':{'total':len(self.rows), 'successful':successful, 'rejected':rejected,
                          'failed':failed_count, 'blocked':counts.get('blocked', 0),
                          'unknown':unknown, 'other':other},
                'readbacks':{'verified':verified, 'pending':pending, 'failed':failed, 'observed':observed}}
