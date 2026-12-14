"""新工具的参数和会话内证据。大报告留在本地，只回传摘要。"""

from collections import Counter
import time

from .actions import readback
from .diagnostics import evidence
from .history import load_plan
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
    tool("metrics", "会话调用次数、服务端耗时和返回字节数。"),
]
OFFLINE = {"plan_tests", "metrics", "coverage", "get_evidence", "diagnose_failure"}


class QualitySession:
    def __init__(self):
        self.snapshots = Snapshots()
        self.last = None
        self.counts, self.ms, self.sizes = Counter(), Counter(), Counter()

    def record(self, name, started, text):
        self.counts[name] += 1
        self.ms[name] += round((time.monotonic() - started) * 1000)
        self.sizes[name] += len(text.encode("utf-8"))

    def scenario(self, results):
        self.last = {"cases": [{"id": "scenario", "steps": evidence(results)}]}

    def offline(self, name, args):
        if name == "metrics":
            return {"calls": self.counts, "ms": self.ms, "bytes": self.sizes}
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
