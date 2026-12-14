"""请求身份选择与结构化业务断言。预期值不参与选择响应。"""

import json
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs, urlsplit

from .web_semantics import http_origin


_MISSING = object()
_TYPES = {
    "integer": (int,),
    "number": (int, float, Decimal),
    "string": (str,),
    "boolean": (bool,),
    "object": (dict,),
    "array": (list,),
    "null": (type(None),),
}
_OPS = {
    "equals",
    "not_equals",
    "equals_decimal",
    "exists",
    "length",
    "type",
    "contains",
    "gt",
    "gte",
    "lt",
    "lte",
    "equals_field",
    "lt_field",
    "gt_field",
    "any",
}


def value_at(data, path):
    if path == "$":
        return data
    for key in path.removeprefix("$.").split("."):
        if isinstance(data, list) and key.isdecimal() and int(key) < len(data):
            data = data[int(key)]
        elif isinstance(data, dict) and key in data:
            data = data[key]
        else:
            return _MISSING
    return data


def number(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("需要十进制数") from None
    if not result.is_finite():
        raise ValueError("需要有限十进制数")
    return result


def equal(left, right):
    if isinstance(left, (Decimal, float)) and type(right) in _TYPES["number"]:
        return number(left) == number(right)
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(equal(left[k], v) for k, v in right.items())
    return left == right


def validate_json(spec):
    if not isinstance(spec, dict) or not spec:
        raise ValueError("JSON 断言需要非空路径映射")
    for path, ops in spec.items():
        if not isinstance(path, str) or not path or not isinstance(ops, dict) or not ops or ops.keys() - _OPS:
            raise ValueError(f"无效 JSON 断言 {path}")
        if "exists" in ops and type(ops["exists"]) is not bool:
            raise ValueError("exists 需要布尔值")
        if "type" in ops and ops["type"] not in _TYPES:
            raise ValueError("未知 JSON 类型")
        if "length" in ops and (type(ops["length"]) is not int or ops["length"] < 0):
            raise ValueError("length 需要非负整数")
        for op in ops.keys() & {"gt", "gte", "lt", "lte", "equals_decimal"}:
            number(ops[op])
        for op in ops.keys() & {"equals_field", "lt_field", "gt_field"}:
            if not isinstance(ops[op], str) or not ops[op]:
                raise ValueError(f"{op} 需要字段路径")
        if "any" in ops:
            validate_json(ops["any"])


def _matches(data, value, op, want):
    if op == "exists":
        return (value is not _MISSING) == want
    if value is _MISSING:
        return False
    if op.endswith("_field"):
        op, want = op[:-6], value_at(data, want)
        if want is _MISSING:
            return False
    if op == "type":
        return type(value) in _TYPES[want]
    if op == "length":
        return isinstance(value, (str, dict, list)) and len(value) == want
    if op == "any":
        return isinstance(value, list) and any(not _errors(item, want) for item in value)
    if op == "contains":
        if isinstance(value, list):
            return any(equal(item, want) for item in value)
        return isinstance(value, str) and isinstance(want, str) and want in value
    if op in ("equals", "not_equals"):
        return equal(value, want) == (op == "equals")
    try:
        a, b = number(value), number(want)
    except ValueError:
        return False
    return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b, "equals_decimal": a == b}[op]


def _errors(data, spec):
    return [
        f"JSON {path} 未满足 {op}"
        for path, ops in spec.items()
        for op, want in ops.items()
        if not _matches(data, value_at(data, path), op, want)
    ]


def check_json(text, spec):
    validate_json(spec)
    try:
        data = json.loads(text, parse_float=Decimal, parse_constant=number)
    except (ValueError, TypeError):
        return ["响应或请求体不是完整 JSON"]
    return _errors(data, spec)


def validate_network(key, spec):
    if not isinstance(spec, dict) or not any(spec.get(k) for k in ("method", "path", "path_exact")):
        raise ValueError(f"{key} 条件需要 method、path 或 path_exact")
    if spec.get("match") == "unique" and spec.get("count", 1) != 1:
        raise ValueError("unique 需要 count=1")
    for option, val in spec.items():
        if option == "schema":
            schema_validator(val)
        elif option in ("json", "body_json"):
            validate_json(val)
        elif (
            option == "query_equals"
            and isinstance(val, dict)
            and val
            and all(
                isinstance(k, str)
                and (
                    type(v) in (str, int) or isinstance(v, list) and v and all(type(x) in (str, int) for x in v)
                )
                for k, v in val.items()
            )
        ):
            continue
        elif option == "match" and val in ("first", "last", "unique"):
            continue
        elif option == "count" and type(val) is int and val > 0:
            continue
        elif (option == "status" and type(val) is int) or (option == "body_ready" and type(val) is bool):
            continue
        elif option not in {
            "method",
            "path",
            "path_exact",
            "query",
            "origin",
            "body_contains",
            "response_contains",
        } or not isinstance(val, str):
            raise ValueError(f"无效的 {key}.{option}")


def candidates(engine, spec, mark):
    for rec in engine.since(mark, api_only=False):
        url = rec["url"]
        if spec.get("origin") and http_origin(url) != spec["origin"]:
            continue
        if spec.get("method") and rec["method"] != spec["method"].upper():
            continue
        if spec.get("path_exact") and urlsplit(url).path != spec["path_exact"]:
            continue
        if spec.get("path") and spec["path"] not in url:
            continue
        if spec.get("query") and spec["query"] not in urlsplit(url).query:
            continue
        if spec.get("query_equals"):
            query = parse_qs(urlsplit(url).query, keep_blank_values=True)
            if any(
                query.get(k) != list(map(str, v if isinstance(v, list) else [v]))
                for k, v in spec["query_equals"].items()
            ):
                continue
        if "body_contains" in spec and spec["body_contains"] not in (rec.get("post") or ""):
            continue
        yield rec


def select_request(engine, spec, mark):
    hits = list(candidates(engine, spec, mark))
    if not hits:
        target = spec.get("path_exact") or spec.get("path") or spec.get("method")
        if spec.get("path_exact") and any(
            urlsplit(r["url"]).path == target for r in engine.since(mark, api_only=False)
        ):
            return None, [f"同路径请求存在，筛选条件未匹配 {target}"]
        return None, ["没抓到请求 " + str(target)]
    count = 1 if spec.get("match") == "unique" else spec.get("count")
    failures = [] if count is None or len(hits) == count else [f"请求数 {len(hits)} ≠ {count}"]
    return hits[0 if spec.get("match") == "first" else -1], failures


def find_request(engine, spec, mark):
    return select_request(engine, spec, mark)[0]


def check_api(spec, res, *, cleanup=False):
    errors = []
    status = res["status"]
    expected = spec.get("expect_status")
    if expected is not None and expected != status:
        errors.append(f"接口状态 {status} ≠ {expected}")
    elif (
        expected is None
        and (cleanup or "expect_json" in spec or "expect_schema" in spec)
        and not 200 <= status < 300
    ):
        errors.append(f"接口状态 {status} 不在 2xx")
    if spec.get("expect_body") and spec["expect_body"] not in (res.get("body") or ""):
        errors.append("响应体不含 expect_body 指定文本")
    if "expect_schema" in spec:
        errors.extend(check_schema(res.get("body"), spec["expect_schema"]))
    if "expect_json" in spec:
        errors.extend(check_json(res.get("body"), spec["expect_json"]))
    return errors


def schema_validator(schema):
    """只解析本地文档，禁止在验证期间发网络请求。"""
    try:
        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import SchemaError
    except ImportError as exc:
        raise ValueError("JSON Schema 需要安装 aitest[schema]") from exc

    def local_only(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("$ref", "$dynamicRef") and not str(value).startswith("#"):
                    raise ValueError("Schema 引用只允许当前文档内部路径")
                local_only(value)
        elif isinstance(node, list):
            for item in node:
                local_only(item)

    local_only(schema)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"无效的 JSON Schema {exc.message[:120]}") from exc
    return Draft202012Validator(schema)


def check_schema(text, schema):
    validator = schema_validator(schema)
    try:
        data = json.loads(text, parse_constant=number)
    except (ValueError, TypeError):
        return ["响应不是完整 JSON"]
    error = next(validator.iter_errors(data), None)
    return [f"JSON Schema {error.json_path} 未满足 {error.validator}"] if error else []
