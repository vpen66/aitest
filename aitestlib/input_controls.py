from __future__ import annotations

import asyncio
import json
import time

def _same(want: str, got: str | None) -> bool:
    """比较"想输入"与"实际读回"，容忍数字格式差异。"""
    if got is None:
        return False
    a, b = str(want).strip(), str(got).strip()
    if a == b:
        return True
    try:
        return abs(float(a) - float(b)) < 1e-9
    except Exception:
        return False


def _control_js(label: str, kind: str = "input", row: str | None = None, *,
                selector: str | None = None, context: list[str] | None = None, scope: str | None = None) -> str:
    """生成"取控件元素"的 JS 表达式：给了 row 就走行作用域，否则走 label 定位。"""
    if row:
        return (f"window.__ait.controlIn(window.__ait.rowScope({json.dumps(row, ensure_ascii=False)}), "
                f"{json.dumps(kind)})")
    spec = json.dumps({"selector": selector, "context": context, "scope": scope}, ensure_ascii=False)
    return (f"(() => {{ const f = window.__ait.field({json.dumps(label, ensure_ascii=False)}, {spec}); "
            f"return f && f.control; }})()")


class InputControls:
    # ---------- 动作 ----------
    async def _mouse(self, x: float, y: float, click: bool = True):
        await self.conn.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "none"})
        if not click:
            return
        await self.conn.call(
            "Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left",
                                         "buttons": 1, "clickCount": 1}
        )
        await self.conn.call(
            "Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left",
                                         "buttons": 0, "clickCount": 1}
        )

    async def locate(self, text: str, role: str | None = None, scope: str | None = None,
                     exact: bool = True, row: str | None = None, *, strict: bool = False,
                     hover: bool = False, selector: str | None = None,
                     context: list[str] | None = None, row_exact: bool = False,
                     first: bool = False, candidate_id: str | None = None) -> dict:
        opts = {"text": text, "role": role, "scope": scope, "exact": exact, "row": row,
                "strict": strict, "hover": hover, "selector": selector, "context": context,
                "rowExact": row_exact, "first": first, "candidate_id": candidate_id}
        js = f"""
        (() => {{
          const o = {json.dumps(opts, ensure_ascii=False)};
          const A = window.__ait;
          let root = o.scope === 'layer' ? A.layer() : (o.scope === 'auto' ? A.layer() || document : document);
          if (o.context) {{
            const scope = root;
            root = A.context(o.context);
            if (!root) return JSON.stringify({{err: 'no-context'}});
            if (o.strict && o.scope === 'auto' && scope !== document &&
                !A.within(root.host || root.defaultView?.frameElement || root, scope))
              return JSON.stringify({{err:'outside-layer'}});
          }}
          if (o.row) {{
            const layer = o.scope === 'page' ? A.layer() : null;
            const rows = A.query(root, A.ROLES.row).filter(e => A.rendered(e)
              && (!layer || !A.within(e, layer))
              && (o.rowExact ? A.txt(e) === o.row : A.txt(e).includes(o.row)));
            if (!rows.length) return JSON.stringify({{err: 'no-row'}});
            if (o.strict && rows.length > 1) return JSON.stringify({{err: 'ambiguous'}});
            root = rows[0];
          }}
          const memoKey = location.origin + location.pathname + location.search + location.hash
            + '|' + A.norm(o.text) + '|' + (o.role || '');
          const candidateSig = e => e.tagName.toLowerCase() + '|' + (e.getAttribute('role') || '')
            + '|' + String(e.parentElement?.className || '').slice(0, 80);
          let hits;
          if (o.candidate_id) {{
            const saved = window.__aitCandidates;
            const parts = String(o.candidate_id).split(':');
            const picked = saved && parts.length === 2 && saved.token === parts[0] ? saved.hits[Number(parts[1])] : null;
            if (!picked || !picked.isConnected || !A.rendered(picked)) return JSON.stringify({{err: 'candidate_stale'}});
            window.__aitLocatorMemory = window.__aitLocatorMemory || {{}};
            window.__aitLocatorMemory[saved.key] = {{signature: candidateSig(picked), count: saved.hits.length}};
            hits = [picked];
            o.strict = true;
          }} else {{
            hits = A.find(o.text, {{...o, root, all: o.strict}});
            if (o.strict && hits.length > 1) {{
              const inner = hits.filter(e => !hits.some(other => other !== e && A.within(other, e)));
              if (inner.length) hits = inner;
            }}
            if (o.strict && hits.length > 1 && !o.first) {{
              const token = Math.random().toString(36).slice(2, 8);
              window.__aitCandidates = {{token, hits, key: memoKey}};
              const memory = (window.__aitLocatorMemory || {{}})[memoKey];
              const learned = memory && memory.count === hits.length
                ? hits.findIndex(e => candidateSig(e) === memory.signature) : -1;
              return JSON.stringify({{err: 'ambiguous', candidate_token: token,
                candidates: hits.slice(0, 8).map((e, i) => {{
                  const b = e.getBoundingClientRect();
                  return {{candidate_id: token + ':' + i, tag: e.tagName.toLowerCase(),
                    role: e.getAttribute('role') || '', text: A.txt(e).slice(0, 60),
                    bounds: {{x: Math.round(b.left), y: Math.round(b.top),
                              width: Math.round(b.width), height: Math.round(b.height)}},
                    context: String(e.parentElement?.className || '').split(/\\s+/).slice(0, 3).join('.')}};
                }}),
                ...(learned >= 0 ? {{learned_candidate_id: token + ':' + learned}} : {{}})}});
            }}
          }}
          const el = o.strict ? hits[0] : hits;
          if (!el) return JSON.stringify({{err: 'not-found'}});
          const target = window.__ait.clickTarget(el);
          if (!o.hover && A.closest(target, ':disabled, [aria-disabled=true], [inert]')) return JSON.stringify({{err: 'disabled'}});
          if (o.scope === 'layer' && window.__ait.animating(target)) return JSON.stringify({{err: 'animating'}});
          const rect = window.__ait.rect(target);
          const points = [[rect.x, rect.y], [rect.x - rect.w / 3, rect.y], [rect.x + rect.w / 3, rect.y]];
          const point = points.find(([x, y]) => window.__ait.within(window.__ait.hit(x, y), target));
          if (!point) {{
            const cover = window.__ait.hit(rect.x, rect.y);
            return JSON.stringify({{err: 'obscured', cover: window.__ait.describe(cover)}});
          }}
          return JSON.stringify({{ok: true, text: window.__ait.txt(el).slice(0, 40), tag: el.tagName, x: point[0], y: point[1]}});
        }})()
        """
        raw = await self.ev(js)
        return json.loads(raw) if raw else {"err": "empty"}

    async def click(self, text: str, role: str | None = None, scope: str | None = None,
                    exact: bool = True, row: str | None = None, required: bool = True, *,
                    strict: bool = False, ready_timeout: float = 1.5, hover: bool = False,
                    selector: str | None = None, context: list[str] | None = None, row_exact: bool = False,
                    first: bool = False, candidate_id: str | None = None) -> dict:
        await self.ensure()
        deadline = time.monotonic() + (ready_timeout if required else 0)
        while True:
            options = {}
            if selector is not None:
                options["selector"] = selector
            if context is not None:
                options["context"] = context
            if row_exact:
                options["row_exact"] = True
            loc = await self.locate(text, role=role, scope=scope, exact=exact, row=row, strict=strict,
                                    hover=hover, first=first, candidate_id=candidate_id, **options)
            if not loc.get("err") or loc["err"] in ("ambiguous", "candidate_stale") or time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.075)
        if loc.get("err"):
            if required:
                action = "悬停" if hover else "点击"
                if loc.get("err") == "ambiguous" and loc.get("candidates"):
                    parts = []
                    for item in loc["candidates"][:4]:
                        b = item.get("bounds") or {}
                        parts.append(f"{item.get('candidate_id')}={item.get('role') or item.get('tag')}"
                                     f"「{item.get('text', '')}」@{b.get('x')},{b.get('y')} {b.get('width')}x{b.get('height')}")
                    learned = (f"learned_candidate_id={loc['learned_candidate_id']}；"
                               if loc.get("learned_candidate_id") else "")
                    why = (f"ambiguous（{len(loc['candidates'])} 候选）；请带 click.candidate_id："
                           + learned + "；".join(parts))
                else:
                    why = f"{loc['err']}，被 {loc['cover']} 覆盖" if loc.get("cover") else loc["err"]
                raise RuntimeError(f"无法{action}「{text}」（{why}）")
            return loc
        await self._mouse(loc["x"], loc["y"], click=not hover)
        return loc

    async def choice(self, kind: str, spec: dict, *, read_only: bool = False) -> dict:
        params = {**spec, **self._control_scope(spec.get("scope", "auto"), spec.get("selector"))}
        expected = True if kind == "radio" else spec["checked"]
        key = spec.get("option") if kind == "radio" else spec.get("label") or spec["selector"]
        await self.ensure()
        expression = f"window.__ait.choiceControl({json.dumps(kind)}, {json.dumps(params, ensure_ascii=False)}"
        if read_only:
            return await self.ev(expression + ", false)")
        deadline = time.monotonic() + 1.5
        while True:
            state = await self.ev(expression + ", true)")
            if state["count"] == 1 and state["checked"] == expected:
                return state
            if state["count"] > 1 or state.get("disabled") or time.monotonic() >= deadline:
                raise RuntimeError(f"无法操作 {kind}「{key}」（命中 {state['count']} 个，禁用={bool(state.get('disabled'))}）")
            if state.get("ready"):
                await self._mouse(state["x"], state["y"])
                break
            await asyncio.sleep(0.075)
        deadline = time.monotonic() + 0.75
        while True:
            state = await self.ev(expression + ", false)")
            if state.get("checked") == expected or time.monotonic() >= deadline:
                return state
            await asyncio.sleep(0.075)

    async def paginate(self, target: int | str, *, scope: str = "auto", selector: str | None = None,
                       action_selector: str | None = None) -> dict:
        if target not in ("next", "prev") and (type(target) is not int or target < 1):
            raise ValueError("paginate 需要 next、prev 或正整数页码")
        spec = {"target": target, **self._control_scope(scope, selector)}
        if action_selector is not None:
            spec["action_selector"] = self._control_scope(scope, action_selector)["selector"]
        await self.ensure()
        expression = f"window.__ait.paginationControl({json.dumps(spec, ensure_ascii=False)})"
        deadline = time.monotonic() + 1.5
        while True:
            result = await self.ev(expression)
            if result.get("current"):
                return {"page": target, "changed": False}
            if result.get("disabled"):
                raise RuntimeError(f"分页动作「{target}」已禁用")
            if result["count"] > 1 or time.monotonic() >= deadline:
                label = "分页器" if result.get("pager") else "分页控件"
                raise RuntimeError(f"分页动作「{target}」不可执行（命中 {result['count']} 个{label}）")
            if result.get("ready"):
                await self._mouse(result["x"], result["y"])
                return {"target": target}
            await asyncio.sleep(0.075)

    async def field(self, label: str) -> dict:
        js = f"""
        (() => {{
          const f = window.__ait.field({json.dumps(label, ensure_ascii=False)});
          if (!f || !f.control) return JSON.stringify({{err: 'no-field'}});
          const c = f.control;
          if (window.__ait.closest(c, ':disabled, [readonly], [inert], [aria-disabled=true]'))
            return JSON.stringify({{err: 'disabled'}});
          const target = c.classList && c.classList.contains('ant-select') ? c.querySelector('.ant-select-selector') : c;
          const rect = window.__ait.rect(target || c);
          if (!window.__ait.within(window.__ait.hit(rect.x, rect.y), c)) return JSON.stringify({{err: 'obscured'}});
          return JSON.stringify({{ok: true, kind: c.tagName, x: rect.x, y: rect.y,
                                 value: c.value === undefined ? null : c.value}});
        }})()
        """
        loc = json.loads(await self.ev(js))
        if loc.get("err"):
            raise RuntimeError(f"找不到字段「{label}」")
        return loc

    async def fill(self, label: str, value: str, row: str | None = None, *,
                   selector: str | None = None, context: list[str] | None = None, scope: str | None = None,
                   native_only: bool = False) -> dict:
        """填值：默认走**真实键盘**（antd InputNumber 不认原生 setter），并回读校验。

        row 给了就用行作用域定位（自定义行布局：`{row: 日额度, value: 300}`）。
        """
        await self.ensure()
        expr = _control_js(label, "input", row, selector=selector, context=context, scope=scope)
        js = f"""
        (() => {{
          let c = {expr};
          if (c && c.classList && c.classList.contains('ant-select')) c = window.__ait.controlIn(c, 'input');
          if (!c) return JSON.stringify({{err: 'no-field'}});
          if (!c.matches('input, textarea')) return JSON.stringify({{err: 'not-text-input'}});
          if (window.__ait.closest(c, ':disabled, [readonly], [inert], [aria-disabled=true]')) return JSON.stringify({{err: 'disabled'}});
          const layer = window.__ait.layer();
          if (layer && !window.__ait.within(c, layer)) return JSON.stringify({{err: 'obscured'}});
          if (layer && window.__ait.animating(c)) {{
            return JSON.stringify({{err: 'animating'}});
          }}
          const rect = window.__ait.rect(c);
          const hit = window.__ait.hit(rect.x, rect.y);
          if (layer && !c.contains(hit)) return JSON.stringify({{err: 'obscured'}});
          return JSON.stringify({{ok: true, clickable: c.contains(hit), x: rect.x, y: rect.y, type: c.type}});
        }})()
        """
        deadline = time.monotonic() + 1.5
        while True:
            loc = json.loads(await self.ev(js))
            if loc.get("err") not in {"obscured", "animating"} or time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.075)
        if loc.get("err"):
            raise RuntimeError(f"字段不可输入「{row or label}」（{loc['err']}）")
        if loc["clickable"]:
            await self._mouse(loc["x"], loc["y"])
        focused = await self.ev(f"""(() => {{
          const c = {expr};
          if (!c) return 0;
          c.focus();
          if (c.select) c.select();
          else if (c.setSelectionRange) c.setSelectionRange(0, String(c.value).length);
          return c.getRootNode().activeElement === c;
        }})()""")
        if not focused:
            raise RuntimeError(f"字段未获得焦点「{row or label}」")
        if value == "":
            await self.press("Backspace")
        else:
            await self.conn.call("Input.insertText", {"text": value})
        read = f"(() => {{ const c = {expr}; return c ? String(c.value) : null; }})()"
        got = await self.ev(read)
        def matches(got):
            return _same(value, got) if loc.get("type") == "number" else value == got

        if not matches(got):
            await asyncio.sleep(0.075)
            got = await self.ev(read)
        if not matches(got) and not native_only:
            # 兜底：带掩码/受控的输入框不吃 insertText 时退回原生 setter
            await self.ev(f"""(() => {{
              const c = {expr};
              if (!c) return 0;
              window.__ait.setVal(c, {json.dumps(value, ensure_ascii=False)});
              return 1;
            }})()""")
            await asyncio.sleep(0.1)
            got = await self.ev(f"(() => {{ const c = {expr}; return c ? String(c.value) : null; }})()")
        return {"ok": True, "value": got, "requested": value, "matched": matches(got)}

    async def type_into(self, label: str, text: str) -> dict:
        """真实键盘输入（走浏览器编辑管线，rc-input-number 也认），并回读实际值。"""
        loc = await self.field(label)
        await self._mouse(loc["x"], loc["y"])
        # 用 JS 聚焦并全选，再 insertText 覆盖（Cmd+A 在部分组件里不生效）
        await self.ev(f"""(() => {{
          const f = window.__ait.field({json.dumps(label, ensure_ascii=False)});
          if (!f || !f.control) return 0;
          f.control.focus();
          if (f.control.select) f.control.select();
          else if (f.control.setSelectionRange) f.control.setSelectionRange(0, String(f.control.value).length);
          return 1;
        }})()""")
        if text:
            await self.conn.call("Input.insertText", {"text": text})
        else:
            await self.press("Backspace")
        await asyncio.sleep(0.25)
        got = await self.ev(f"""(() => {{
          const f = window.__ait.field({json.dumps(label, ensure_ascii=False)});
          return f && f.control ? String(f.control.value) : null;
        }})()""")
        return {"wanted": text, "actual": got, "took": text == got}

    async def arm_validation(self, label: str):
        await self.ev(f"""(() => {{
          window.__aitValidation?.stop();
          const el = window.__ait.field({json.dumps(label, ensure_ascii=False)})?.control;
          if (!el) return;
          const event = {{seen: false}};
          const listener = e => {{ if (e.isTrusted) event.seen = true; }};
          event.stop = () => el.removeEventListener('invalid', listener);
          el.addEventListener('invalid', listener);
          window.__aitValidation = event;
        }})()""")

    async def take_validation(self) -> bool:
        try:
            return bool(await self.ev("""(() => {
              const event = window.__aitValidation;
              if (!event) return false;
              event.stop();
              delete window.__aitValidation;
              return event.seen;
            })()"""))
        except (RuntimeError, asyncio.TimeoutError):
            return False

    async def drag(self, source, destination):
        """只按下一次。滚动定位后再次确认两端同时可达，取消时也释放鼠标。"""
        await self.ensure()
        async def point(spec):
            loc = await self.locate(**{'text':'',**spec},hover=True)
            if loc.get('err'):
                raise RuntimeError(f"拖拽定位失败 {loc['err']}")
            return loc['x'],loc['y']
        start,end = await point(source),await point(destination)
        if start==end or start!=await point(source) or end!=await point(destination):
            raise RuntimeError('拖拽目标重叠或位置发生变化')
        x,y = start
        await self._mouse(x,y,click=False)
        try:
            await self.conn.call('Input.dispatchMouseEvent',{'type':'mousePressed','x':x,'y':y,'button':'left','buttons':1,'clickCount':1})
            await asyncio.sleep(.12)
            for i in range(1,17):
                x,y = (a+(b-a)*i/16 for a,b in zip(start,end))
                await self.conn.call('Input.dispatchMouseEvent',{'type':'mouseMoved','x':x,'y':y,'buttons':1,'button':'left'})
                await asyncio.sleep(.016)
        finally:
            await self.conn.call('Input.dispatchMouseEvent',{'type':'mouseReleased','x':x,'y':y,'button':'left','buttons':0,'clickCount':1})
