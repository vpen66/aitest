"""新工具的参数和会话内证据。大报告留在本地，只回传摘要。"""

from collections import Counter
import time

from .actions import readback
from .diagnostics import evidence
from .history import load_plan, regression_check
from .inspection import Snapshots, layout
from .paths import root
from .planning import preview
from .quality import execute
from .strategies import from_snapshot


def tool(name, description, fields=None, required=()):
    properties = {k: {"type": v} for k, v in (fields or {}).items()}
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
    }


_PLAN = {"path": "string", "plan": "object", "knowledge": "string"}
TOOLS = [
    tool(
        "inspect_feature", "当前页面控件、接口与短引用。传 since 获取该快照以来的差异。", {"since": "integer"}
    ),
    tool(
        "plan_tests",
        "使用 inspect_feature 的 snapshot_id 生成候选，或用 path / plan 展开已有计划。",
        {**_PLAN, "snapshot_id": "integer"},
    ),
    tool(
        "execute_plan",
        "执行有来源的计划并保存质量报告。path 或 plan 二选一，out 为报告根目录。",
        {**_PLAN, "out": "string", "model": "string"},
    ),
    tool(
        "verify_persistence",
        "一次 GET 精确核对业务记录。提供 expect_json 或删除后预期状态 404/410。",
        {"path": "string", "base": "string", "expect_json": "object", "expect_status": "integer"},
        ["path"],
    ),
    tool("coverage", "最近一次计划的执行覆盖率、高风险覆盖和未测原因。"),
    tool("get_evidence", "最近一次计划或场景的步骤证据，可传 case_id。", {"case_id": "string"}),
    tool("diagnose_failure", "根据步骤证据返回失败分类、写入风险和下一步。", {"case_id": "string"}),
    tool("layout", "检查可见控件溢出和遮挡。", {"selector": "string", "limit": "integer"}),
    tool("metrics", "会话调用次数、耗时、字节数，batch 中 JS 使用率、执行计划长度、暂停原因和视觉数据量。"),
]
OFFLINE = {"plan_tests", "coverage", "get_evidence", "diagnose_failure", "regression_check"}


class QualitySession:
    def __init__(self):
        self.snapshots = Snapshots()
        self.last = None
        self.counts, self.ms, self.sizes = Counter(), Counter(), Counter()
        self.js_batches = self.js_commands = 0
        self.lengths, self.pauses = Counter(), Counter()
        self.pause_classes, self.assertions = Counter(), Counter()
        self.flow_lengths, self.flow_stages = Counter(), Counter()
        self.expected_interactions = 0
        self.completed_steps = self.completed_plans = 0
        self.images = Counter(full=0, cropped=0, semantic=0, unchanged=0, base64_bytes=0, full_base64_bytes=0)
        self.frame_reasons, self.region_reasons, self.outcomes = Counter(), Counter(), Counter()
        self.fields = Counter(groups=0, total=0, executed=0, passed=0, restored=0)
        self.first_call = self.idle_since = None
        self.active_calls = self.idle_seconds = 0
        self.attach_seconds = 0.0
        self.attach_attempts = self.attach_retries = self.recoveries = 0
        self.cdp_calls, self.cdp_seconds = Counter(), Counter()
        self.action_ms = self.check_ms = self.cursor_resets = 0
        self.action_ms_by_name = {}

    def begin(self, now):
        if self.first_call is None:
            self.first_call = now
        elif not self.active_calls:
            self.idle_seconds += now - self.idle_since
        self.active_calls += 1

    def cdp_timing(self, method, seconds):
        self.cdp_calls[method] += 1
        self.cdp_seconds[method] += seconds

    def record(self, name, started, text, args):
        if self.active_calls:
            self.active_calls -= 1
            if not self.active_calls:
                self.idle_since = time.monotonic()
        self.counts[name] += 1
        self.ms[name] += round((time.monotonic() - started) * 1000)
        self.sizes[name] += len(text.encode("utf-8"))
        if name == 'batch' and isinstance(args, dict) and isinstance(args.get('script'), str):
            count = sum(line.strip().partition(' ')[0] == 'js' for line in args['script'].splitlines())
            self.js_batches += int(count > 0)
            self.js_commands += count

    def plan_result(self, result):
        self.action_ms += result['action_ms']
        for name, value in result.get('action_ms_by_name', {}).items():
            self.action_ms_by_name[name] = self.action_ms_by_name.get(name, 0) + value
        self.check_ms += result['check_ms']
        self.lengths[result['planned']] += 1
        self.completed_steps += result['completed']
        if result['reason']:
            self.pauses[result['reason']] += 1
        else:
            self.completed_plans += 1
        if result.get('pause'):
            self.pause_classes[result['pause'].get('classification', 'unexpected_runtime_error')] += 1
        for assertion in result.get('assertions', []):
            self.assertions['total'] += 1
            if assertion.get('ok') is True:
                self.assertions['passed'] += 1
            elif assertion.get('ok') is False:
                self.assertions['failed'] += 1
            elif assertion.get('status') == 'blocked':
                self.assertions['blocked'] += 1
            else:
                self.assertions['not_evaluated'] += 1
        self.expected_interactions += result.get('expected_interactions', 0)

    def flow_result(self, result):
        self.flow_lengths[result.get('actions_total', 0)] += 1
        self.flow_stages[len(result.get('stages') or [])] += 1

    def assertion_result(self, assertions):
        for assertion in assertions or []:
            self.assertions['total'] += 1
            if assertion.get('ok') is True:
                self.assertions['passed'] += 1
            elif assertion.get('ok') is False:
                self.assertions['failed'] += 1
            elif assertion.get('status') == 'blocked':
                self.assertions['blocked'] += 1
            else:
                self.assertions['not_evaluated'] += 1

    def image(self, data, cropped, original):
        self.images['cropped' if cropped else 'full'] += 1
        self.images['base64_bytes'] += len(data)
        self.images['full_base64_bytes'] += original

    def field_result(self, result):
        self.outcomes.update(r['classification'] for r in result['cases'])
        for case in result['cases']:
            self.assertions['total'] += 1
            self.assertions['passed' if case.get('ok') else 'failed'] += 1
        self.fields.update(groups=1, total=result['total'], executed=len(result['cases']),
                           passed=result['passed'], restored=int(result['restore']=='verified'))

    def metrics(self):
        end = time.monotonic() if self.active_calls else self.idle_since
        elapsed = end - self.first_call if self.first_call is not None else 0
        batches = self.counts['batch']
        plans = sum(self.lengths.values())
        steps = sum(n * count for n, count in self.lengths.items())
        flows = sum(self.flow_lengths.values())
        flow_steps = sum(n * count for n, count in self.flow_lengths.items())
        return {
            'calls': dict(self.counts), 'ms': dict(self.ms), 'bytes': dict(self.sizes),
            'timing': {'elapsed_ms': round(elapsed * 1000), 'idle_gap_ms': round(self.idle_seconds * 1000),
                       'busy_ms': round((elapsed - self.idle_seconds) * 1000), 'tool_sum_ms': sum(self.ms.values()),
                       'attach_ms': round(self.attach_seconds * 1000), 'attach_attempts': self.attach_attempts,
                       'attach_retries': self.attach_retries, 'recoveries': self.recoveries,
                       'cdp_calls': sum(self.cdp_calls.values()), 'cdp_ms': round(sum(self.cdp_seconds.values()) * 1000),
                       'cdp_by_method_ms': {k: round(v * 1000, 1) for k, v in self.cdp_seconds.items()},
                       'action_ms': self.action_ms, 'check_ms': self.check_ms},
            'action_ms_by_name': dict(self.action_ms_by_name),
            'cursor_resets': self.cursor_resets,
            'field_validation': {**self.fields, 'outcomes':dict(self.outcomes)},
            'js': {'batches': self.js_batches, 'commands': self.js_commands,
                   'batch_pct': round(100 * self.js_batches / batches, 2) if batches else 0},
            'plans': {'count': plans, 'lengths': dict(self.lengths), 'steps': steps,
                      'single_step_pct': round(100*self.lengths[1]/plans,2) if plans else 0,
                      'completed_pct': round(100*self.completed_plans/plans,2) if plans else 0,
                      'average_length': round(steps / plans, 2) if plans else 0,
                      'completed': self.completed_plans, 'completed_steps': self.completed_steps,
                      'pause_reasons': dict(self.pauses), 'pause_classes': dict(self.pause_classes)},
            'assertions': dict(self.assertions),
            'expected_interactions': self.expected_interactions,
            'run_flows': {'count':flows, 'lengths':dict(self.flow_lengths),
                          'stage_counts':dict(self.flow_stages),
                          'single_action_pct':round(100*self.flow_lengths[1]/flows,2) if flows else 0,
                          'average_actions':round(flow_steps/flows,2) if flows else 0},
            'vision': {**self.images, 'reasons':dict(self.frame_reasons), 'semantic_reasons':dict(self.region_reasons),
                       'saved_base64_bytes': self.images['full_base64_bytes'] - self.images['base64_bytes'],
                       'return_pct': round(100 * self.images['base64_bytes'] / max(sum(self.sizes.values()), 1), 2)},
        }

    def scenario(self, results):
        self.last = {"cases": [{"id": "scenario", "steps": evidence(results)}]}

    def offline(self, name, args):
        if name == 'regression_check':
            return regression_check(**args)
        if name == "plan_tests":
            if "snapshot_id" in args:
                if len(args) != 1 or not self.snapshots.last or args["snapshot_id"] != self.snapshots.seq:
                    raise ValueError("请单独传入最近一次 inspect_feature 的 snapshot_id")
                return from_snapshot(self.snapshots.last[1])
            return preview(load_plan(**args))
        if self.last is None:
            raise ValueError("没有本会话的场景或计划结果")
        if name == "coverage":
            if "total" not in self.last:
                raise ValueError("单场景没有计划覆盖率，请先执行 execute_plan")
            return {
                **self.summary(),
                "uncovered": [
                    r.get("name") for r in self.last["cases"] if r["status"] in ("pending", "blocked", "error")
                ],
            }
        result = {}
        for row in self.last["cases"]:
            if args.get("case_id") and row["id"] != args["case_id"]:
                continue
            result[row["id"]] = [s for s in row.get("steps", []) if name == "get_evidence" or not s["ok"]]
        return result

    def summary(self):
        return {k: v for k, v in self.last.items() if k != "cases"}

    async def run(self, name, args, eng, stop):
        if name == "inspect_feature":
            return await self.snapshots.read(eng, **args)
        if name == "layout":
            return await layout(eng, **args)
        if name == "verify_persistence":
            return await readback(eng, args)
        if name == "execute_plan":
            plan = load_plan(args.get("path"), args.get("plan"), args.get("knowledge"))
            folder = args.get("out") or root(origin=eng.target.get("url")) / "reports"
            self.last = None
            self.last = await execute(plan, eng, folder, stop=stop, model=args.get("model"))
            return self.summary()
        raise ValueError(f"未知工具 {name}")
