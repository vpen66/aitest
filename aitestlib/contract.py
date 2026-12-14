"""从后端仓库推导语义断言（contract mining）。

扫描三类"合同字面量"：
  1. 校验注解的 message         @NotNull(message = "年累计额度不能为空")
  2. 业务异常                   throw new ConflictException("该企业已存在必填设置")
  3. 常量                        private static final String X_MESSAGE = "..."

再从路由常量类 / @RequestMapping 推断候选路径，产出：
  contract-rules.json    结构化清单（可给 agent 读）
  semantic.draft.yaml    可直接补 body 的用例骨架

原则：只生成**候选用例**，路径与请求体留 TODO——因为"该不该拒绝"必须由人/AI 结合上下文确认。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, asdict

STATUS_BY_EXCEPTION = {
    "BadRequestException": 400,
    "ConflictException": 409,
    "NotFoundException": 404,
    "UnauthorizedException": 401,
    "ForbiddenException": 403,
    "BusinessException": 400,
}

RE_ANNO_MSG = re.compile(r'@(\w+)\s*\(([^)]*?)message\s*=\s*"([^"]+)"', re.S)
RE_THROW = re.compile(r'throw\s+new\s+(\w+Exception)\s*\(\s*"([^"]+)"')
RE_CONST = re.compile(r'(?:static\s+final\s+String|String)\s+(\w*_?MESSAGE(?:_\w+)?)\s*=\s*"([^"]+)"')
RE_CLASS = re.compile(r'class\s+(\w+)')
RE_MAPPING = re.compile(r'@(RequestMapping|GetMapping|PostMapping|PutMapping|DeleteMapping)\s*\(\s*(?:value\s*=\s*)?"([^"]+)"')
RE_ROUTER_CONST = re.compile(r'(?:public\s+static\s+final\s+String|String)\s+(\w+)\s*=\s*"([^"]+)"')
RE_ROUTER_FILE = re.compile(r'(?i)(router|routes?|urls?|paths?|endpoints?|api)')

SKIP_DIRS = {".git", "target", "build", "node_modules", "test", "tests"}


@dataclass
class Rule:
    kind: str            # annotation | throw | const
    message: str
    file: str
    line: int
    status: int | None = None
    symbol: str | None = None
    domain: str | None = None      # 由所在包/类名推断
    path_hint: str | None = None
    method_hint: str | None = None


def _iter_java(repo: str):
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith(".java"):
                yield os.path.join(root, name)


def _line_of(text: str, idx: int) -> int:
    return text.count("\n", 0, idx) + 1


LAYER_SEGS = {"impl", "service", "services", "controller", "controllers", "api", "web", "rest",
              "domain", "infrastructure", "application", "repository", "mapper", "adapter",
              "handler", "facade", "endpoint", "endpoints", "usecase", "usecases"}


def _domain(path: str) -> str:
    """域 = 业务包名，不依赖具体项目的包结构。

    取分层目录（service/controller/domain…）之后的那一层；
    若分层目录就是最后一层，则取它前面那一层；都没有时退到最贴近业务的包名。
    例：com/acme/core/services/impl/order/OrderServiceImpl.java → order
        com/acme/order/controller/OrderController.java → order
    """
    parts = [p for p in path.replace(os.sep, "/").split("/") if p]
    joined = "/".join(parts)
    if "main/java" in joined:
        i = joined.index("main/java")
        tail = joined[i + len("main/java"):].strip("/").split("/")
    else:
        tail = parts
    tail = [p for p in tail if p]
    if tail and tail[-1].endswith(".java"):
        tail = tail[:-1]
    if not tail:
        return ""
    last_layer = max((i for i, p in enumerate(tail) if p.lower() in LAYER_SEGS), default=-1)
    if last_layer >= 0:
        if last_layer + 1 < len(tail):
            return tail[last_layer + 1]
        if last_layer - 1 >= 0:
            return tail[last_layer - 1]
        return ""
    return tail[-1]


def collect(repo: str, flt: str | None = None) -> list[Rule]:
    rules: list[Rule] = []
    for path in _iter_java(repo):
        rel0 = os.path.relpath(path, repo)
        if flt and not re.search(flt, rel0):
            continue
        try:
            text = open(path, encoding="utf-8", errors="ignore").read()
        except Exception:
            continue
        rel = rel0
        dom = _domain(path)

        for m in RE_ANNO_MSG.finditer(text):
            anno, _, msg = m.groups()
            rules.append(Rule("annotation", msg.strip(), rel, _line_of(text, m.start()),
                              status=400, symbol=anno, domain=dom))
        for m in RE_THROW.finditer(text):
            exc, msg = m.groups()
            rules.append(Rule("throw", msg.strip(), rel, _line_of(text, m.start()),
                              status=STATUS_BY_EXCEPTION.get(exc, 400), symbol=exc, domain=dom))
        for m in RE_CONST.finditer(text):
            name, msg = m.groups()
            rules.append(Rule("const", msg.strip(), rel, _line_of(text, m.start()),
                              symbol=name, domain=dom))
    # const 规则补状态：看同一文件里它是被哪个异常抛出的
    by_file: dict[str, str] = {}
    for r in rules:
        if r.kind == "const" and r.symbol:
            text = by_file.get(r.file)
            if text is None:
                try:
                    text = open(os.path.join(repo, r.file), encoding="utf-8", errors="ignore").read()
                except Exception:
                    text = ""
                by_file[r.file] = text
            m = re.search(r'throw\s+new\s+(\w+Exception)\s*\(\s*' + re.escape(r.symbol), text)
            if m:
                r.status = STATUS_BY_EXCEPTION.get(m.group(1), 400)

    # 去重（同文同域）
    seen, out = set(), []
    for r in rules:
        k = (r.message, r.domain, r.status)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def router_paths(repo: str) -> list[tuple[str, str]]:
    """抽路由常量类里的路径常量：[(NAME, '/api/...')]。

    不绑定某个类名：文件名含 router/routes/urls/paths/api 的都算候选。
    """
    consts: list[tuple[str, str]] = []
    for path in _iter_java(repo):
        if not RE_ROUTER_FILE.search(os.path.basename(path)):
            continue
        try:
            text = open(path, encoding="utf-8", errors="ignore").read()
        except Exception:
            continue
        for m in RE_ROUTER_CONST.finditer(text):
            name, val = m.groups()
            if val.startswith("/") and "/api/" in val:
                consts.append((name, val))
        # 解析 "NAME = PREFIX + \"/suffix\"" 的拼接（多轮，处理多级前缀）
        mapping = dict(consts)
        for _ in range(4):
            changed = False
            for m in re.finditer(r'(\w+)\s*=\s*(\w+)\s*\+\s*"([^"]+)"', text):
                name, base, suffix = m.groups()
                if base in mapping and name not in mapping:
                    mapping[name] = mapping[base].rstrip("/") + suffix
                    consts.append((name, mapping[name]))
                    changed = True
            if not changed:
                break
    return consts


def guess_path(rule: Rule, consts: list[tuple[str, str]]) -> str | None:
    """按 domain 与符号名做弱匹配，只给候选。"""
    # 用「文件名里的驼峰词 + 符号名」做 token；要求至少命中 2 个才敢给路径
    fname = os.path.basename(rule.file).replace(".java", "")
    tokens = {t.upper() for t in re.findall(r"[A-Z][a-z]+", fname + " " + (rule.symbol or ""))}
    tokens -= {"IMPL", "SERVICE", "SERVICES", "CONTROLLER", "MESSAGE", "EXCEPTION", "THE", "AND"}
    tokens |= ({rule.domain.upper()} if rule.domain else set())
    best, score = None, 0
    for name, val in consts:
        hit = sum(1 for t in tokens if len(t) > 2 and t in name)
        if hit > score:
            best, score = val, hit
    return best if score >= 2 else None


def guess_method(rule: Rule) -> str | None:
    sym = (rule.symbol or "") + " " + rule.message
    if re.search(r"已存在|重复|唯一", rule.message):
        return "POST"
    if re.search(r"不能为空|必须|超过|格式|长度", rule.message):
        return "PUT"
    if re.search(r"不存在", rule.message):
        return "GET"
    return None


def observed_paths(pages_json: str | None) -> list[tuple[str, str]]:
    """从 explore 的 pages.json 里取实测的 (method, path)，比静态推断可靠。"""
    if not pages_json or not os.path.exists(pages_json):
        return []
    try:
        data = json.load(open(pages_json, encoding="utf-8"))
    except Exception:
        return []
    out = []
    for a in data.get("api") or []:
        path = a.get("path")
        if path and path.startswith("/api/"):
            out.append((a.get("method") or "GET", path))
    return out


def match_observed(rule: Rule, observed: list[tuple[str, str]]) -> tuple[str, str] | None:
    fname = os.path.basename(rule.file).replace(".java", "")
    toks = {t.lower() for t in re.findall(r"[A-Z][a-z]+", fname + " " + (rule.symbol or ""))}
    toks -= {"impl", "service", "services", "controller", "message", "exception", "the", "and"}
    best, score = None, 0
    for method, path in observed:
        seg = re.split(r"[/\-]", path.lower())
        hit = sum(1 for t in toks if len(t) > 3 and any(t in s for s in seg if s))
        if hit > score:
            best, score = (method, path), hit
    return best if score >= 2 else None


def write(repo: str, out_dir: str, flt: str | None = None, max_per_domain: int = 40,
          pages_json: str | None = None) -> tuple[str, str]:
    rules = collect(repo, flt)
    consts = router_paths(repo)
    observed = observed_paths(pages_json)
    for r in rules:
        r.path_hint = guess_path(r, consts)
        r.method_hint = guess_method(r)
        if not r.path_hint and observed:
            m = match_observed(r, observed)
            if m:
                r.path_hint, r.method_hint = m[1], (r.method_hint or m[0])

    os.makedirs(out_dir, exist_ok=True)
    json_path = os.path.join(out_dir, "contract-rules.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"repo": repo, "rule_count": len(rules),
                   "router_constants": len(consts),
                   "rules": [asdict(r) for r in rules]}, f, ensure_ascii=False, indent=1)

    by_domain: dict[str, list[Rule]] = {}
    for r in rules:
        by_domain.setdefault(r.domain or "(未识别)", []).append(r)

    yml = ["# 由 `aitest contract` 从后端代码推导的候选用例。",
           "# 每条都来自代码里的字面量（校验注解 message / 业务异常 / 常量）。",
           "# ⚠ 路径(path)与请求体(body)是 TODO：必须补成能真正触发该分支的请求，",
           "#   全是负向请求时天然不写数据；正向请求必须配 rollback。",
           f"# 扫描: {repo}   规则数: {len(rules)}   路由常量: {len(consts)}",
           "name: contract-semantic", "mutates: true", "steps:"]
    for dom, items in sorted(by_domain.items()):
        yml.append(f"\n  # ===== {dom}（{len(items)} 条）=====")
        for r in items[:max_per_domain]:
            tag = {"annotation": "校验注解", "throw": "业务异常", "const": "常量提示"}[r.kind]
            yml.append(f"  # [{tag}] {r.file}:{r.line}  {r.message}")
            method = r.method_hint or "POST"
            path = r.path_hint or "/api/TODO"
            status = r.status or "TODO"
            yml.append("  - api:")
            yml.append(f"      method: {method}")
            yml.append(f"      path: {path}   # TODO 确认路径与 ID")
            yml.append("      body: {}       # TODO 构造能触发该分支的请求体")
            yml.append(f"      expect_status: {status}")
            yml.append(f"      expect_body: {json.dumps(r.message, ensure_ascii=False)}")
    yml_path = os.path.join(out_dir, "semantic.draft.yaml")
    with open(yml_path, "w", encoding="utf-8") as f:
        f.write("\n".join(yml) + "\n")
    return json_path, yml_path
