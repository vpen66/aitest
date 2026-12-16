"""从已完成的 XHR/Fetch 读取指定标量，绝不补发请求。"""
import json
import re
from urllib.parse import urlsplit

from .contracts import value_at, _MISSING
from .web_semantics import http_origin, is_api_request


PRIVATE = re.compile(r'password|passcode|passwd|pwd|token|secret|authorization|cookie|session|credential|'
                     r'privatekey|apikey|appkey|accesskey|sm[24]key|signature|captcha|otp|phone|mobile|email|'
                     r'idcard|identitynumber|银行卡|身份证|手机号|密钥|私钥|验证码|密码|令牌', re.I)
SECRET_VALUE = re.compile(r'Bearer\s+|eyJ[\w-]+\.[\w-]+\.|-----BEGIN |\b1[3-9]\d{9}\b|[\w.+-]+@[\w.-]+\.|[\w+/=-]{32,}', re.I)


def sanitized_body(body):
    """黑盒只缓存可检查的 JSON 结构。敏感字段在进入缓存前脱敏，与请求地址无关。"""
    def clean(value):
        if isinstance(value, dict):
            return {key: None if PRIVATE.search(re.sub(r'[^\w]|_', '', key)) else clean(item)
                    for key,item in value.items() if not SECRET_VALUE.search(key)}
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, str) and SECRET_VALUE.search(value):
            return '<redacted>'
        return value

    if len(body)>256_000:
        return '<unavailable>'
    try:
        data = json.loads(body)
        if not isinstance(data,(list,dict)):
            return '<unavailable>'
        return json.dumps(clean(data),ensure_ascii=False,separators=(',',':'))
    except (ValueError,RecursionError):
        return '<unavailable>'


def structure(data):
    """只返回可查询的路径和类型，数组以首项举例，不展开敏感分支。"""
    paths = {}
    truncated = False

    def visit(value, path, depth):
        nonlocal truncated
        if depth > 7 or len(paths) >= 100 or len(path) > 120:
            truncated = True
            return
        if PRIVATE.search(re.sub(r'[^\w]|_', '', path)):
            paths[path] = 'sensitive'
        elif isinstance(value, dict):
            paths[path] = 'object'
            for key, child in value.items():
                if len(paths) >= 100:
                    truncated = True
                    break
                if not re.fullmatch(r'[\w-]{1,64}', key) or SECRET_VALUE.search(key):
                    truncated = True
                    continue
                visit(child, f'{path}.{key}', depth + 1)
        elif isinstance(value, list):
            paths[path] = 'array'
            if value:
                visit(value[0], path + '.0', depth + 1)
        else:
            paths[path] = {str:'string', int:'integer', float:'number', bool:'boolean', type(None):'null'}[type(value)]

    visit(data, '$', 0)
    return {'schema':paths, 'schema_truncated':truncated}


def response_fields(requests, *, path, fields=None, method='GET', status=200, origin=None, request_id=None, view=None):
    if isinstance(fields,str):
        fields = [fields]
    if isinstance(fields,list):
        fields = [re.sub(r'\[(\d+)\]',r'.\1',key).lstrip('.') if isinstance(key,str) else key for key in fields]
    if (not isinstance(path, str) or not path.startswith('/') or urlsplit(path).path != path
            or not isinstance(method, str) or not method.strip() or type(status) is not int):
        raise ValueError('network.fields 需要精确路径 path、method 和整数 status')
    if origin is not None and (not isinstance(origin, str) or not origin or http_origin(origin) != origin):
        raise ValueError('origin 需要完整 HTTP(S) 来源，不带路径')
    if view == 'schema' and fields is not None:
        raise ValueError('view=schema 只返回结构，请移除 fields')
    if view != 'schema' and (not isinstance(fields, list) or not 1 <= len(fields) <= 20 or any(
            not isinstance(p, str) or len(p) > 120 or not re.fullmatch(r'(?:\$\.)?[\w-]+(?:\.[\w-]+)*', p)
            for p in fields)):
        raise ValueError('fields 需要 1–20 个 JSON 标量路径，例如 ["data.name", "rows.0.id"]')
    matches = [r for r in requests if is_api_request(r) and urlsplit(r['url']).path == path
               and r['method'] == method.upper() and r.get('status') == status
               and (origin is None or http_origin(r['url']) == origin)
               and (request_id is None or r.get('id') == request_id)]
    if not matches:
        return {'state': 'not_captured', 'path': path, 'fields': {}}
    if len({http_origin(r['url']) for r in matches}) > 1:
        raise ValueError('多个接口来源命中，请指定 origin 或 request_id')
    rec = matches[-1]
    result = {'request_id':rec['id'], 'path':path, 'method':rec['method'], 'status':status,
              'origin':http_origin(rec['url']), 'ts':rec.get('ts'), 'matches':len(matches), 'fields':{}}
    if rec.get('network_error') or rec.get('resp') == '<unavailable>':
        return {**result, 'state':'unavailable'}
    if not rec.get('finished') or rec.get('resp') is None:
        return {**result, 'state':'pending'}
    if rec.get('resp_truncated'):
        return {**result, 'state':'truncated'}
    try:
        data = json.loads(rec['resp'])
    except (ValueError, TypeError, RecursionError):
        return {**result, 'state':'invalid_json'}
    if view == 'schema':
        return {**result, 'state':'ready', **structure(data)}
    for key in fields:
        value = value_at(data, key)
        if PRIVATE.search(re.sub(r'[^\w]|_', '', key)) or isinstance(value, str) and (value=='<redacted>' or SECRET_VALUE.search(value)):
            item = {'redacted':True}
        elif value is _MISSING:
            item = {'missing':True}
        elif isinstance(value, (dict, list)):
            item = {'type':'object' if isinstance(value, dict) else 'array', 'length':len(value)}
        elif isinstance(value, str) and len(value)>256:
            item = {'truncated':True, 'length':len(value)}
        else:
            item = {'value':value}
        result['fields'][key] = item
    if any(item.get('missing') for item in result['fields'].values()):
        result['hint'] = '保留 path、method、status 和 request_id，移除 fields 并传 view=schema 查询真实字段路径。'
    return {**result, 'state':'ready'}
