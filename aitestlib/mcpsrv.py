"""P4：MCP 薄壳（stdio，行分隔 JSON-RPC）。

只做转发，不复制语义：所有能力都落在 Engine / ops / scenario 上。
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from . import __version__ as VERSION
from . import mcp_quality
from .mcp_policy import Policy, PolicyError, current
from .data_ledger import DataLedger
from .history import startup_review
from .mcp_schema import BATCH_TIMEOUT, INSTRUCTIONS, TOOLS as BASE_TOOLS
from .mcp_schema import BLACKBOX_FILES, help_for
from . import blackbox, session_tools
from .engine import Engine
from .cdp import CDPUnavailable
from .fixtures import fixture_image
from .report import format_dump, format_state
from .scenario import CONTROL_ACTIONS

PROTOCOL = "2024-11-05"
READ_TIMEOUT = 10
ATTACH_DELAYS = (0, .2, .5, 1.0)


class ToolFailure(RuntimeError):
    """已执行的动作或断言失败，保留执行诊断。"""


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
        self.tools = ([t for t in TOOLS if t['name'] in blackbox.TOOLS] + [BLACKBOX_FILES]) if workspace else TOOLS
        self.flow_count = 0
        self.policy = Policy('strict') if workspace else policy or Policy()
        self.ledger = DataLedger(site)
        self.reviewed = set()
        self.retry_after = 0.0
        self.blocked = 0
        self.js_started = 0
        self.open_browser = open_browser
        self.engine: Engine | None = None
        self.quality = mcp_quality.QualitySession()
        self.live_cursor = None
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
                self.engine = candidate
                if hasattr(candidate.conn, 'on_timing'):
                    candidate.conn.on_timing = self.quality.cdp_timing
                if old is not None or delay:
                    self.quality.recoveries += 1
                return candidate
        finally:
            self.quality.attach_seconds += time.monotonic() - started

    async def call(self, name: str, args: dict) -> str:
        started = time.monotonic()
        self.quality.begin(started)
        token = current.set(self.policy)
        text = ""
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
            self.quality.record(name, started, text, args)

    async def _dispatch(self, name, args):
        if name == 'tool_help':
            return json.dumps(help_for(self.tools, **args), ensure_ascii=False)
        if name == 'blackbox_files' and self.workspace:
            return json.dumps(self.workspace.files(**args), ensure_ascii=False)
        if name in ('browser_status','browser_targets','browser_attach','browser_reconnect'):
            return json.dumps(await session_tools.manage(self, name, args), ensure_ascii=False)
        if self.workspace and name != 'metrics':
            eng = self.engine
            if not eng or not eng.conn or eng.conn.closed:
                async with self.page_lock:
                    eng = await asyncio.wait_for(self.eng(), READ_TIMEOUT)
            if await asyncio.wait_for(eng.ev('location.origin'), 3) != self.workspace.origin:
                raise PolicyError('页面已离开授权来源，暂停黑盒操作，请核对目标')
        if name == 'live_state':
            return await self._live_state(**args)
        if name == 'live_frame':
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
                plan = {k: v for k, v in args.items() if k not in ('timeout_seconds', 'vision')}
                try:
                    if name == 'run_flow':
                        from .flow import run_flow
                        self.flow_count += 1
                        flow = run_flow(eng, **plan, record=self.quality.plan_result)
                        return json.dumps(await asyncio.wait_for(flow, timeout), ensure_ascii=False)
                    result = await asyncio.wait_for(execute_until(eng, **plan), timeout)
                except asyncio.TimeoutError:
                    raise ToolFailure(f'计划超过 {timeout} 秒，已停止后续动作。请先回查页面和请求，勿直接重跑') from None
                self.quality.plan_result(result)
                if vision == 'auto' and result['reason'] in ('unknown_state', 'unexpected_dialog', 'not_ready'):
                    try:
                        frame = await eng.conn.call('Page.captureScreenshot', {'format': 'jpeg', 'quality': 75}, timeout=2)
                        result['image'] = frame['data']
                        self.quality.image(frame['data'], False, len(frame['data']))
                    except Exception as exc:
                        result['vision_error'] = str(exc)[:160]
                return json.dumps(result, ensure_ascii=False)
        if name == 'metrics':
            return json.dumps({**self.quality.metrics(), 'flows':self.flow_count, 'blackbox':bool(self.workspace),
                               'test_data':self.ledger.entries[-30:], 'policy': {'mode':self.policy.mode,
                               'raw_js':self.policy.js, 'blocked':self.blocked, 'batch_js_started':self.js_started}}, ensure_ascii=False)
        if name in mcp_quality.OFFLINE:
            result = await asyncio.to_thread(self.quality.offline, name, args)
            return json.dumps(result, ensure_ascii=False)
        if name == "network" and self.engine is not None:
            # 历史记录已在 Python 内存里，不向页面发命令，也无需等待页面锁。
            return await self._call(self.engine, name, args)
        if name in ("run_scenario", "execute_plan", "field_validation"):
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
                    if name == 'field_validation':
                        from .field_cases import field_validation
                        result = await field_validation(eng, stop=stop_requested, **args)
                        self.quality.field_result(result)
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

    async def _live_state(self, since=None, wait_ms=0, vision=None, delta=False, preload=True):
        if type(delta) is not bool:
            raise ValueError('delta 需要布尔值')
        if vision not in (None, 'stream', 'off'):
            raise ValueError('vision 支持 stream 或 off')
        eng = self.engine
        if not eng or eng.conn.closed:
            async with self.page_lock:
                eng = await asyncio.wait_for(self.eng(), READ_TIMEOUT)
        if not eng.live.state:
            await asyncio.wait_for(eng.live_sync(), READ_TIMEOUT)
        auto = since is None
        if auto and (delta or wait_ms):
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
        return json.dumps({**result, 'streaming': eng.vision.active}, ensure_ascii=False)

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
            return json.dumps(await query_ui(eng, **args), ensure_ascii=False)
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

    async def close(self):
        if self.finishing_files:
            await asyncio.gather(*self.finishing_files, return_exceptions=True)
        if self.engine:
            await self.engine.close()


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
            result['content'].append({'type': 'text', 'text': json.dumps(srv.engine.vision.last_region)})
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


async def serve(open_browser: Callable[[], Awaitable[Engine]], *, policy=None, site=None, workspace=None):
    _utf8_stdio()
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
                "instructions": srv.policy.instructions + (blackbox.skill_text() if workspace else INSTRUCTIONS),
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
