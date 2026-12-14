"""P2 录制：你在页面上点一遍，它把"先验"记下来。

产物：
  .aitest/pages.json              每个路由的控件画像 + 接口形状 + 鉴权头
  .aitest/scenarios/<name>.draft.yaml   可直接改的意图化场景骨架

要点：先验必须是**人能读能改**的 JSON/YAML，不是黑盒快照。
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from urllib.parse import urlsplit

import yaml

from .js import PAGE_JS
from .web_semantics import is_api_request, request_key


RECORDER_JS = r"""
(() => {
  if (window.__aitrec) return;
  window.__aitrec = true;
  const A = window.__ait;
  const watched = new Set();
  const send = event => window.__aitrec && window.__aitRecordEvent(JSON.stringify({...event, route: A.route()}));
  const context = el => {
    const path = [];
    let root = el.getRootNode();
    while (root !== document) {
      const host = root.host || root.defaultView?.frameElement;
      if (!host?.id) return [];
      path.unshift('#' + CSS.escape(host.id));
      root = host.getRootNode();
    }
    return path;
  };
  const click = event => {
    if (!event.isTrusted) return;
    const el = event.composedPath().find(node => node.matches && A.actionRole(node));
    if (!el || el.matches('select') || el.closest('.ant-select, .el-select, [role=combobox]')) return;
    const name = A.acc(el);
    const selector = el.id ? '#' + CSS.escape(el.id) : undefined;
    if (!name && !selector) return;
    const scope = A.within(el, A.layer()) ? 'layer' : 'page';
    const row = A.closest(el, A.ROLES.row);
    const form = el.form || A.closest(el, 'form, [role=form]');
    send({t: 'click', name, selector, role: A.actionRole(el), scope, row: row && A.txt(row),
          form: !row && !selector && form?.id ? '#' + CSS.escape(form.id) : undefined, context: context(el)});
  };
  const change = event => {
    if (!event.isTrusted) return;
    const el = event.target;
    if (!el.matches(A.fieldSelector) || el.matches('[type=password], [type=file], [type=checkbox], [type=radio]')) return;
    const field = A.acc(el) || el.placeholder;
    if (!field) return;
    const locator = {context: context(el), selector: el.id ? '#' + CSS.escape(el.id) : undefined,
      scope: A.within(el, A.layer()) ? 'layer' : 'page'};
    if (el.matches('select')) {
      if (!el.multiple && el.selectedOptions.length) send({t: 'set', field, isSelect: true, value: el.selectedOptions[0].label, ...locator});
    } else if (!el.closest('.ant-select, .el-select, [role=combobox]')) {
      send({t: 'set', field, value: el.value, ...locator});
    }
  };
  const watch = root => {
    if (!root || watched.has(root)) return;
    watched.add(root);
    if (root.nodeType === 9) root.addEventListener('click', click, true);
    root.addEventListener('change', change, true);
  };
  const selections = new WeakMap();
  const scan = () => {
    for (const node of A.query(document, '*')) {
      if (node.shadowRoot) watch(node.shadowRoot);
      if (node.matches('iframe, frame')) watch(node.contentDocument);
      if (!node.matches('.ant-form-item, .el-form-item')) continue;
      const selected = node.querySelector('.ant-select-selection-item, .el-select__selected-item');
      const field = A.txt(node.querySelector('.ant-form-item-label label, .el-form-item__label')).replace(/\*$/, '').trim();
      const value = A.txt(selected);
      if (field && value && selections.has(node) && selections.get(node) !== value) {
        send({t: 'set', field, value, isSelect: true});
      }
      selections.set(node, value);
    }
  };
  watch(document);
  scan();
  const timer = setInterval(scan, 300);
  window.__aitrecStop = () => {
    clearInterval(timer);
    for (const root of watched) {
      root.removeEventListener('click', click, true);
      root.removeEventListener('change', change, true);
    }
    window.__aitrec = false;
  };

})()
"""


def _shape(resp: str | None):
    """粗略推断响应形状，够用来写断言即可。"""
    if not resp:
        return None
    try:
        data = json.loads(resp)
    except Exception:
        return "string"
    if isinstance(data, dict):
        if "data" in data and len(data) <= 3:
            return {"wrapper": list(data.keys()), "data": _shape(json.dumps(data["data"]))}
        return {"keys": list(data.keys())[:12]}
    if isinstance(data, list):
        first = data[0] if data else None
        return {f"array[{len(data)}]": list(first.keys())[:12] if isinstance(first, dict) else type(first).__name__}
    return type(data).__name__


class Recorder:
    def __init__(self, engine, out_dir: str, feature: str):
        self.eng = engine
        self.out_dir = out_dir
        self.feature = feature
        self.routes: dict[str, dict] = {}
        self.steps: list[dict] = []
        self.origin = ""
        self.started_url = ""
        self.script_id = None
        self.request_mark = engine.mark()
        self.last_route = ""
        self.started = time.time()

    async def install(self):
        self.origin = await self.eng.ev("location.origin")
        self.started_url = await self.eng.ev("location.href")
        await self.eng.conn.call("Runtime.addBinding", {"name": "__aitRecordEvent"})
        script = (f"if (window === window.top && location.origin === {json.dumps(self.origin)}) "
                  f"{{ {PAGE_JS}; {RECORDER_JS}; }}")
        response = await self.eng.conn.call("Page.addScriptToEvaluateOnNewDocument", {"source": script})
        self.script_id = response["identifier"]
        self.steps.append({"goto": self.started_url})
        await self.eng.ensure()
        await self.eng.ev(RECORDER_JS)

    async def stop(self):
        if self.script_id:
            await self.eng.conn.call("Page.removeScriptToEvaluateOnNewDocument", {"identifier": self.script_id})
        await self.eng.ev("window.__aitrecStop?.()")
        await self.eng.conn.call("Runtime.removeBinding", {"name": "__aitRecordEvent"})

    async def tick(self):
        self.drain()
        try:
            if await self.eng.ev("location.origin") != self.origin:
                return None
            snapshot = await self.eng.dump()
        except (RuntimeError, asyncio.TimeoutError):
            return None
        return {**snapshot, "columns": (snapshot.get("table") or {}).get("columns", []),
                "layerTitles": [(snapshot.get("layer") or {}).get("title")]}

    def drain(self):
        events, self.eng.record_events = self.eng.record_events, []
        for event in events:
            self._absorb(event)

    def _absorb(self, ev: dict):
        if ev.get("t") == "click" and (ev.get("name") or ev.get("selector")):
            click = {"text": ev.get("name") or "", "strict": True}
            for key in ("role", "scope", "row", "selector", "context"):
                if ev.get(key):
                    click[key] = ev[key]
            if ev.get("form"):
                click["context"] = [*click.get("context", []), ev["form"]]
            if ev.get("row"):
                click["row_exact"] = True
            self.steps.append({"click": click})
        elif ev.get("t") == "set" and ev.get("field") and isinstance(ev.get("value"), str):
            select = ev.get("isSelect")
            locator = {key: ev[key] for key in ("selector", "context", "scope") if ev.get(key)}
            value = {"option" if select else "value": ev["value"], **locator} if locator else ev["value"]
            self.steps.append({"select" if select else "fill": {ev["field"]: value}})

    def observe(self, prof: dict | None):
        if not prof:
            return
        route = prof.get("route") or ""
        if not route:
            return
        if route not in self.routes:
            self.routes[route] = {
                "title": prof.get("title"),
                "tabs": prof.get("tabs"),
                "filters": prof.get("filters"),
                "columns": prof.get("columns"),
                "buttons": prof.get("buttons"),
                "layerTitles": [],
            }
        cur = self.routes[route]
        for t in prof.get("layerTitles") or []:
            if t and t not in cur["layerTitles"]:
                cur["layerTitles"].append(t)
        if route != self.last_route:
            self.last_route = route
            self.steps.append(f"  - goto: \"{route}\"")

    def build(self) -> dict:
        apis = []
        seen = set()
        for rec in self.eng.requests[self.request_mark:]:
            if not is_api_request(rec):
                continue
            p = urlsplit(rec["url"])
            key = request_key(rec)
            if key in seen:
                continue
            seen.add(key)
            apis.append({
                "method": rec["method"],
                "origin": key[0],
                "path": p.path,
                "query": [q.split("=")[0] for q in (p.query or "").split("&") if q],
                "status": rec.get("status"),
                "req_shape": _shape(rec.get("post")),
                "resp_shape": _shape(rec.get("resp")),
            })
        return {
            "feature": self.feature,
            "origin": self.origin,
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "duration_s": int(time.time() - self.started),
            "auth_header": self.eng.auth[0] if self.eng.auth else None,
            "routes": self.routes,
            "api": apis,
        }

    def write(self):
        os.makedirs(self.out_dir, exist_ok=True)
        pages = os.path.join(self.out_dir, "pages.json")
        data = self.build()
        with open(pages, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)

        scen_dir = os.path.join(self.out_dir, "scenarios")
        os.makedirs(scen_dir, exist_ok=True)
        scenario = os.path.join(scen_dir, f"{self.feature}.draft.yaml")
        with open(scenario, "w", encoding="utf-8") as f:
            f.write("# 按录制顺序回放。业务断言由测试人员补充。\n")
            yaml.safe_dump({"name": self.feature, "mutates": any("click" in step for step in self.steps),
                            "steps": self.steps or ["dump"]}, f, allow_unicode=True, sort_keys=False)
        return pages, scenario
