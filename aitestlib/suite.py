"""套件选测与隔离 worker。场景判定仍由 scenario.run 负责。"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from dataclasses import dataclass
from fnmatch import fnmatchcase
from urllib.parse import urlsplit
from urllib.request import urlopen

from . import scenario as sc
from .cdp import list_targets
from .engine import Engine
from .journal import render


def changed_files(base: str) -> list[str]:
    """从 merge-base 到当前工作树，包含未跟踪文件及重命名前后的路径。"""
    def git(*args, cwd=None):
        result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=False)
        if result.returncode:
            raise ValueError(f"Git 选测失败：{os.fsdecode(result.stderr).strip()}")
        return result.stdout

    root = os.fsdecode(git("rev-parse", "--show-toplevel")).rstrip("\r\n")
    ref = git("rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}", cwd=root).strip().decode()
    pivot = git("merge-base", ref, "HEAD", cwd=root).strip().decode()
    tracked = git("diff", "--no-renames", "--name-only", "-z", pivot, "--", cwd=root)
    untracked = git("ls-files", "--others", "--exclude-standard", "-z", cwd=root)
    return sorted({os.fsdecode(path) for path in (tracked + untracked).split(b"\0") if path})


def select_paths(paths: list[str], changed: list[str]) -> tuple[list[str], str]:
    if not changed:
        return [], "工作树相对基准没有改动"
    selected, matched = [], set()
    for path in paths:
        try:
            covers = sc.load(path).get("covers", [])
        except (OSError, ValueError, AttributeError, TypeError, sc.yaml.YAMLError):
            return paths, f"无法读取 {path}，回退全套件"
        if not isinstance(covers, list) or any(not isinstance(p, str) or not p.strip() for p in covers):
            return paths, f"{path} 的 covers 无效，回退全套件"
        hits = {file for file in changed if any(fnmatchcase(file, pattern) for pattern in covers)}
        matched.update(hits)
        if hits or not covers:
            selected.append(path)
    if unknown := sorted(set(changed) - matched):
        return paths, f"存在未映射的改动，回退全套件：{', '.join(unknown[:5])}"
    return selected, f"选中 {len(selected)}/{len(paths)} 个场景（含未声明 covers 的场景）"


@dataclass(frozen=True)
class Worker:
    scope: str
    endpoint: str
    match: str
    guard: dict
    variables: dict


def load_workers(path: str) -> list[Worker]:
    with open(path, encoding="utf-8") as stream:
        config = sc.yaml.safe_load(stream)
    entries = config.get("workers") if isinstance(config, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError("worker 文件必须包含非空 workers 列表")
    workers = []
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError("worker 必须是映射")
        scope, endpoint, match = (item.get(key) for key in ("scope", "endpoint", "match"))
        if not all(isinstance(value, str) and value.strip() for value in (scope, endpoint, match)):
            raise ValueError("每个 worker 需要 scope、endpoint 和 match")
        endpoint = endpoint.rstrip("/")
        url = urlsplit(endpoint)
        if url.scheme not in {"http", "https"} or not url.hostname or url.path or url.query or url.fragment or url.username:
            raise ValueError(f"worker {scope} 的 endpoint 必须是 CDP HTTP(S) 地址")
        variables = item.get("vars", {})
        if not isinstance(variables, dict) or "aitest_run_id" in variables:
            raise ValueError(f"worker {scope} 的 vars 必须是映射，aitest_run_id 由执行器生成")
        guard = render(item.get("guard"), variables)
        if not isinstance(guard, dict) or not sc._condition_keys(guard) <= {"text", "field"}:
            raise ValueError(f"worker {scope} 需要可识别测试账号或工作区的 text / field guard")
        if "text" in guard and (not isinstance(guard["text"], str) or not guard["text"].strip()):
            raise ValueError(f"worker {scope} 的 guard.text 需要非空文本")
        for field in guard.get("field", {}).values():
            value = field.get("value") if isinstance(field, dict) else field
            if not isinstance(value, (str, int)) or not str(value).strip():
                raise ValueError(f"worker {scope} 的 guard.field 需要可精确比对的 value")
        workers.append(Worker(scope, endpoint, match, guard, variables))
    for attr in ("scope", "endpoint", "guard"):
        values = [json.dumps(getattr(worker, attr), sort_keys=True) for worker in workers]
        if len(set(values)) != len(values):
            raise ValueError(f"worker 的 {attr} 必须互不相同")
    return workers


def _worker_target(worker: Worker) -> tuple[str, dict]:
    with urlopen(f"{worker.endpoint}/json/version", timeout=5) as response:
        version = json.load(response)
    browser_id = urlsplit(version.get("webSocketDebuggerUrl", "")).path
    prefix = "/devtools/browser/"
    if not browser_id.startswith(prefix) or len(browser_id) == len(prefix):
        raise ValueError(f"worker {worker.scope} 无法验证 Chrome 实例身份")
    targets = [target for target in list_targets(worker.endpoint)
               if target.get("type") == "page" and target.get("webSocketDebuggerUrl")
               and target.get("url", "").startswith(("http://", "https://"))
               and worker.match in target.get("url", "") + target.get("title", "")]
    if len(targets) != 1:
        raise ValueError(f"worker {worker.scope} 的 match 必须匹配一个 HTTP(S) 标签页，实际 {len(targets)} 个")
    return browser_id, targets[0]


async def _check_guard(worker: Worker, engine: Engine):
    _, failed = await sc.observe(engine, worker.guard, engine.mark(), 1.5)
    if failed:
        raise ValueError(f"worker {worker.scope} 身份核对失败：{'；'.join(failed)}")


def validate_parallel(data: dict, path: str, workers: list[Worker]):
    """并行场景须有独立证据目录，且可全自动执行。"""
    required = data.get("worker_vars", [])
    if not isinstance(required, list) or any(not isinstance(key, str) or not key for key in required):
        raise ValueError(f"{path} 的 worker_vars 必须是变量名列表")
    if data.get("mutates") and not required:
        raise ValueError(f"{path} 并行写场景需要 worker_vars 指定隔离数据的变量")
    steps = data.get("steps") or []
    for key in required:
        if "${" + key + "}" not in json.dumps(steps, ensure_ascii=False, default=str):
            raise ValueError(f"{path} 的步骤未使用 worker 变量 {key}")
        values = [worker.variables.get(key) for worker in workers]
        if any(type(value) not in (str, int) or not str(value).strip() for value in values):
            raise ValueError(f"{path} 需要每个 worker 为 {key} 配置值")
        if len({str(value) for value in values}) != len(values):
            raise ValueError(f"{path} 的 worker 变量 {key} 必须互不相同")
    if why := sc.validate(data):
        raise ValueError(f"{path}：{why}")
    for step in steps:
        action, arg = sc.parse_step(step)
        if action == "api" and isinstance(arg, dict):
            method = str(arg.get("method", "GET")).upper()
            if method not in {"GET", "HEAD", "OPTIONS"} and not data.get("mutates"):
                raise ValueError(f"{path} 的并行写 API 需要 mutates: true")
        if action == "pause":
            raise ValueError(f"{path} 含 pause，请用串行运行")
        if action == "shot" and arg is not None:
            if not isinstance(arg, str) or any(token in arg for token in ("/", "\\", ":", "${", "{{")):
                raise ValueError(f"{path} 的 shot 须使用文件名，证据目录由套件分配")


async def run_parallel(cases, workers, execute):
    """返回本批次的退出码，以及是否需要停止后续批次。"""
    targets = await asyncio.gather(*(asyncio.to_thread(_worker_target, worker) for worker in workers))
    if len({identity for identity, _ in targets}) != len(targets):
        raise ValueError("多个 worker 指向同一个 Chrome 实例，请使用独立 profile 和调试端口")

    engines = []
    try:
        for worker, (_, target) in zip(workers, targets):
            engine = Engine(worker.endpoint, target)
            engines.append(engine)
            await engine.open()
        # 所有 worker 通过后才允许执行第一个场景。
        checks = await asyncio.gather(*(_check_guard(worker, engine) for worker, engine in zip(workers, engines)),
                                      return_exceptions=True)
        if errors := [str(result) for result in checks if isinstance(result, Exception)]:
            raise ValueError("；".join(errors))
        pending = iter(cases)

        async def lane(worker, engine):
            failed = False
            for case in pending:
                try:
                    await _check_guard(worker, engine)
                    code, retire = await execute(case, engine, worker)
                    failed |= bool(code)
                    if retire:
                        print(f"✗ worker {worker.scope} 已停止接收场景，请检查测试数据")
                        return True, True
                except (OSError, RuntimeError, ValueError, sc.yaml.YAMLError) as exc:
                    print(f"✗ worker {worker.scope} / {case[0]}：{exc}")
                    return True, True
            return failed, False

        outcomes = await asyncio.gather(*(lane(worker, engine) for worker, engine in zip(workers, engines)))
        leftover = list(pending)
        if leftover:
            print(f"✗ worker 已停止，剩余 {len(leftover)} 个场景未执行")
        return int(any(failed for failed, _ in outcomes) or bool(leftover)), any(retired for _, retired in outcomes)
    finally:
        await asyncio.gather(*(engine.close() for engine in engines), return_exceptions=True)
