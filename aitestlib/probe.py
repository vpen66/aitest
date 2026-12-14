"""黑盒表单探测。记录输入、浏览器校验和请求证据。"""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .web_semantics import http_origin

DEFAULT_VALUES = ["", "0", "-1", "1.234", "abc", "99999999999999999999999"]
TEXT_TYPES = {"text", "search", "textarea", "email", "url", "tel", "number"}


def _fields(snapshot: dict) -> list[dict]:
    return (snapshot.get("layer") or snapshot.get("form") or {}).get("fields") or []


class Probe:
    def __init__(self, engine, open_button: str | None, field: str, submit: str | None):
        self.eng = engine
        self.open_button = open_button
        self.field = field
        self.submit = submit

    async def ensure_open(self) -> bool:
        snapshot = await self.eng.dump()
        if snapshot.get("layer") or not self.open_button:
            return bool(_fields(snapshot))
        mark = self.eng.mark()
        await self.eng.click(self.open_button, role="button", scope="page", strict=True)
        opened = await self.eng.wait_layer()
        if self.eng.writes_since(mark):
            raise RuntimeError("打开表单时观察到疑似写请求，已停止探测")
        return bool(opened and _fields(await self.eng.dump()))

    async def run_one(self, value: str) -> dict:
        return await self.run_one_for(self.field, value)

    async def run_one_for(self, field: str, value: str) -> dict:
        rec = {"value": value, "actual": None, "status": None, "requests": [], "message": "", "stop": True}
        if not self.submit:
            raise ValueError("探测提交需要 --submit 指定实际控件名称")
        if not await self.ensure_open():
            return {**rec, "message": "未找到探测表单"}
        before = await self.eng.dump()
        fields = [f for f in _fields(before) if f.get("label") == field]
        if len(fields) != 1:
            return {**rec, "message": f"字段「{field}」命中 {len(fields)} 个"}
        mark = self.eng.mark()
        try:
            typed = await self.eng.type_into(field, value)
            rec["actual"] = typed.get("actual")
            if not typed.get("took"):
                rec["input_rejected"] = True
                rec["message"] = "控件未保留输入值"
            elif self.eng.since(mark):
                rec["message"] = "输入时已观察到请求，未继续提交"
            else:
                await self.eng.arm_validation(field)
                await self.eng.click(self.submit, role="button", scope="layer" if before.get("layer") else "page",
                                     strict=True)
                await self.eng.wait_idle(1.5, 0.4)
        except (RuntimeError, TimeoutError) as exc:
            rec["message"] = str(exc)
        finally:
            rec["invalid_event"] = await self.eng.take_validation()
        for r in self.eng.since(mark):
            if r["method"] == "OPTIONS":
                continue
            rec["requests"].append({"method": r["method"], "path": urlsplit(r["url"]).path,
                                    "origin": http_origin(r["url"]), "status": r.get("status"),
                                    "network_error": r.get("network_error")})
        if len(rec["requests"]) == 1:
            rec["status"] = rec["requests"][0]["status"]
        try:
            after = await self.eng.dump()
        except (RuntimeError, TimeoutError):
            return rec
        same_form = (before.get("url"), bool(before.get("layer"))) == (after.get("url"), bool(after.get("layer")))
        outcome = next((f for f in _fields(after) if f.get("label") == field), {})
        rec["field_error"] = outcome.get("error") or ""
        rec["feedback"] = {key: [m for m in after.get(key, []) if m not in before.get(key, [])]
                           for key in ("errors", "messages", "notifications")}
        rec["layer_closed"] = bool(before.get("layer")) and not bool(after.get("layer"))
        if (rec["invalid_event"] or rec.get("input_rejected")) and not rec["requests"] and same_form:
            # Restore this field before trying another value or field.
            original = fields[0].get("value")
            if isinstance(original, str):
                try:
                    restore = await self.eng.type_into(field, original)
                    rec["stop"] = not restore.get("took") or bool(self.eng.since(mark))
                except (RuntimeError, TimeoutError) as exc:
                    rec["message"] = f"恢复原值失败：{exc}"
        return rec

    @staticmethod
    def verdict(rec: dict) -> str:
        if rec.get("requests"):
            status = rec.get("status")
            if status and 400 <= status < 500:
                return f"HTTP {status} 拒绝"
            if status and 200 <= status < 300:
                return f"HTTP {status}，业务结果未知"
            return "有请求，结果未知"
        if rec.get("invalid_event"):
            return "浏览器校验拦截"
        if rec.get("input_rejected"):
            return "控件未保留输入"
        return "结果未知"


async def run(engine, field: str, values: list[str], open_button: str | None = None,
              submit: str | None = None, emit=print) -> list[dict]:
    return await _run_cases(Probe(engine, open_button, field, submit), ((field, v) for v in values), emit)


async def _run_cases(probe: Probe, values, emit) -> list[dict]:
    cases = []
    for field, value in values:
        case = await probe.run_one_for(field, value)
        case.update(field=field, verdict=probe.verdict(case))
        cases.append(case)
        detail = case["message"] or "；".join(
            message for key in ("notifications", "errors", "messages")
            for message in (case.get("feedback") or {}).get(key, []))
        emit(f"  {field} {value or '(空)'!r} → {case['verdict']} {detail}".rstrip())
        if case["stop"]:
            emit("  停止后续尝试，请先核对当前表单与请求证据")
            break
    return cases


def _matrix_values(field: dict) -> list[str]:
    constraints = field.get("constraints") or {}
    if field.get("inputType") == "number" or constraints.get("inputmode") in ("numeric", "decimal"):
        return DEFAULT_VALUES
    max_length = constraints.get("maxlength", "")
    length = int(max_length) + 1 if str(max_length).isdigit() and int(max_length) < 1024 else 256
    return ["", " ", "x" * length]


async def matrix(engine, open_button: str | None, feature: str, out_dir: str,
                 route: str = "", emit=print, dry_run: bool = False,
                 submit: str | None = None) -> tuple[str, list[dict]]:
    probe = Probe(engine, open_button, "", submit)
    if not dry_run and not submit:
        raise ValueError("矩阵提交需要 --submit 指定实际控件名称")
    if not await probe.ensure_open():
        raise RuntimeError("未找到探测表单，请检查 --open 或打开目标表单")
    snapshot = await engine.dump()
    layer = bool(snapshot.get("layer"))
    fields = [f for f in _fields(snapshot) if f.get("inputType") in TEXT_TYPES
              and not f.get("disabled") and not f.get("readOnly")]
    for field in fields:
        emit(f"  {field['label']} ({field['inputType']})")
    if dry_run:
        return "", []
    cases = await _run_cases(probe, ((f["label"], v) for f in fields for v in _matrix_values(f)), emit)
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{feature}.probe.yaml"
    path.with_suffix(".json").write_text(json.dumps(cases, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    steps = [{"goto": route}] if route and (not layer or open_button) else []
    if layer and open_button and route:
        steps.append({"click": {"text": open_button, "role": "button", "scope": "page"}, "wait_for": {"layer": True}})
    first = next((case for case in cases if case.get("invalid_event") and not case["requests"]), None)
    if first:
        steps.extend([
            {"fill": {first["field"]: first["value"]}},
            {"expect": {"field": {first["field"]: {"invalid": True}}}},
        ])
    else:
        steps.append("dump")
    with path.open("w", encoding="utf-8") as out:
        out.write("# 浏览器校验草案。请求、提示和未知结果保存在同名 JSON 中。\n")
        if layer and not (open_button and route):
            out.write("# 回放前先打开目标表单。\n")
        yaml.safe_dump({"name": f"{feature}-probe", "source": "probe", "mutates": bool(first or open_button),
                        "steps": steps}, out, allow_unicode=True, sort_keys=False)
    return str(path), cases
