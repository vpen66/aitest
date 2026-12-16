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
from .data_ledger import DataLedger, WriteAudit
from .history import startup_review
from .mcp_schema import BATCH_TIMEOUT, INSTRUCTIONS, TOOLS as BASE_TOOLS
from .mcp_schema import BLACKBOX_FILES, ACCEPTANCE_RUN, help_for
from . import blackbox, session_tools
from .exploration import readback, table_snapshot
from .acceptance import Acceptance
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
        self.acceptance = (getattr(workspace, 'acceptance', None) or Acceptance(workspace)) if workspace and workspace.origin else None
        self.tools = ([t for t in TOOLS if t['name'] in blackbox.TOOLS] + [BLACKBOX_FILES, ACCEPTANCE_RUN]) if workspace else TOOLS
        self.flow_count = 0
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
            self.quality.record(name, started, text, args)

    async def _dispatch(self, name, args):
        case_id = None
        if name in ('execute_until','run_flow','field_validation','save_evidence') and 'case_id' in args:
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
            from uuid import uuid4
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
                item = {'saved':ref, 'bytes':path.stat().st_size, 'case_id':case_id, 'cursor':eng.live.cursor}
                self.evidence.append(item)
                if self.acceptance:
                    self.acceptance.evidence.append(ref)
                    if case_id in self.acceptance.rows:
                        self.acceptance.rows[case_id].setdefault('evidence', []).append(ref)
                    elif case_id:
                        self.acceptance.exploration.evidence.setdefault(case_id,[]).append(ref)
                    self.acceptance.save()
                return json.dumps(item)
        if name == 'live_state':
            return await self._live_state(**args)
        if name == 'live_frame':
            if 'selector' in args or 'scale' in args or 'index' in args:
                if ('selector' not in args or args.keys() - {'selector','scale','mode','wait_ms','index'}
                        or args.get('mode','auto') not in ('auto','region')):
                    raise ValueError('局部查看需要 selector，可附 scale、wait_ms 和 mode=region')
                args = {k:v for k,v in args.items() if k!='mode'}
                async with self.page_lock:
                    eng = await self.eng()
                    data = await asyncio.wait_for(eng.vision.focus(eng, **args), 12)
                    if isinstance(data,dict):
                        return json.dumps(data,ensure_ascii=False)
                    self.quality.image(data, True, len(data))
                    self.quality.frame_reasons['focused'] += 1
                    return data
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
                if self.workspace:
                    plan.setdefault('allow_writes', True)
                mark = eng.mark()
                before = await table_snapshot(eng) if self.acceptance else None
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
                if self.acceptance:
                    result['readback'] = await readback(eng,mark,before,result)
                    self.acceptance.exploration.record(name,case_id,result)
                if name=='run_flow':
                    return json.dumps(result,ensure_ascii=False)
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
            return json.dumps({**self.quality.metrics(), 'flows':self.flow_count, **self.protection(),
                               'write_audit':self.audit.summary(),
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
        return json.dumps({**result, 'streaming': eng.vision.active, **self.protection()}, ensure_ascii=False)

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
        self.audit.collect(self.engine)
        result = {'metrics':self.quality.metrics(), 'test_data':self.ledger.entries[-30:], 'flows':self.flow_count,
                  **self.protection(), 'blocked':self.blocked, 'write_audit':self.audit.summary(),
                  'evidence':self.evidence[-30:]}
        if self.acceptance:
            result['acceptance'] = self.acceptance.summary()
            result['file'] = self.acceptance.save(result['metrics'],result['write_audit'])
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
