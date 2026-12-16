from __future__ import annotations

import asyncio
import json
import time

from .input_controls import _control_js


class SelectControls:
    async def _open_select(self, label: str, row: str | None, search: str | None, **locator) -> str:
        await self.ensure()
        expr = _control_js(label, "select", row, **locator)
        js = f"""
        (() => {{
          let c = {expr};
          c = c?.closest('.ant-select, .el-select') || c?.closest('[role=combobox]') || c;
          if (!c) return JSON.stringify({{err: 'no-select'}});
          window.__ait.pick = c;   // 组件根固定下来：选完后 placeholder 变了，再按文案查会漂到别的下拉
          if (c.matches('.ant-select-disabled, .is-disabled, [aria-disabled=true]')) {{
            return JSON.stringify({{err: 'disabled'}});
          }}
          const expanded = c.matches('[aria-expanded=true], .ant-select-open')
            || !!c.querySelector('[aria-expanded=true]');
          if (expanded) return JSON.stringify({{expanded}});
          const target = c.querySelector('.ant-select-selector, .el-select__wrapper') || c;
          const A = window.__ait;
          if (A.animating(target)) return JSON.stringify({{err: 'animating'}});
          const rect = A.rect(target);
          const cover = A.hit(rect.x, rect.y);
          if (!A.within(cover, target)) {{
            return JSON.stringify({{err: 'obscured', cover: A.describe(cover),
                                    point: [Math.round(rect.x), Math.round(rect.y)]}});
          }}
          return JSON.stringify({{expanded, x: rect.x, y: rect.y}});
        }})()
        """
        deadline = time.monotonic() + 2
        while True:
            loc = json.loads(await self.ev(js))
            if not loc.get("err"):
                break
            if loc["err"] == "disabled" or time.monotonic() >= deadline:
                detail = f"被 {loc['cover']} 覆盖 @ {loc.get('point')}" if loc.get("cover") else loc["err"]
                raise RuntimeError(f"下拉「{row or label}」不可打开：{detail}")
            await asyncio.sleep(0.075)
        if not loc["expanded"]:
            await self._mouse(loc["x"], loc["y"])
        if search is not None:
            focused = await self.ev(f"""(() => {{
              const c = {expr};
              const input = c?.closest('.ant-select, .el-select')?.querySelector('input:not([readonly])')
                         || (c?.matches('input:not([readonly])') ? c : null);
              if (!input) return false;
              input.focus();
              input.select();
              return true;
            }})()""")
            if not focused:
                raise RuntimeError(f"下拉「{row or label}」没有可搜索输入框")
            if search:
                await self.conn.call("Input.insertText", {"text": search})
            else:
                await self.press("Backspace")
        return expr

    @staticmethod
    def _select_options_js(expr: str, option: str | None = None, limit: int = 8) -> str:
        options = f"""(() => {{
          const A = window.__ait;
          const c = window.__ait.pick || {expr};
          if (!c) return {{count: 0, names: [], visibleCount: 0}};
          const controller = c.matches('[aria-controls], [aria-owns]') ? c : c.querySelector('[aria-controls], [aria-owns]');
          const list = controller && [...A.refs(controller, 'aria-controls'), ...A.refs(controller, 'aria-owns')][0];
          const popupSelector = '.ant-select-dropdown:not(.ant-select-dropdown-hidden), .el-select-dropdown';
          const dropdown = list?.closest(popupSelector);
          const frameworkOptions = '.ant-select-item-option, .el-select-dropdown__item';
          const visible = e => A.rendered(e);
          // rc-select 的 aria-controls 可能指向虚拟列表的无障碍镜像。
          // 优先选择关联浮层内的真实选项，镜像和隐藏菜单不能截断回退。
          const linked = [...(dropdown || list)?.querySelectorAll(frameworkOptions + ', [role=option]') || []]
            .filter(visible);
          const portaled = A.query(c.ownerDocument, popupSelector).filter(visible)
            .flatMap(popup => [...popup.querySelectorAll(frameworkOptions)].filter(visible));
          const linkedOptions = linked.filter(e => e.matches(frameworkOptions));
          const items = linkedOptions.length ? linkedOptions : (linked.length ? linked : portaled);
          if (!list && !items.length) {{
            items.push(...A.query(c.getRootNode(), '[role=listbox] [role=option]').filter(visible));
          }}
          const value = A.norm({json.dumps(option, ensure_ascii=False)});
          const matches = items.filter(e => [A.acc(e), A.txt(e), e.title]
                                               .some(text => text && A.norm(text) === value)
                                             && !e.matches('[aria-disabled=true], .ant-select-item-option-disabled, .is-disabled'));
          const names = items.slice(0, {limit}).map(e => e.title || A.txt(e)).filter(Boolean);
          if ({str(option is None).lower()}) return {{names, visibleCount: items.length}};
          if (matches.length !== 1) return {{count: matches.length, names}};
          const target = matches[0];
          const rect = A.rect(target);
          const top = A.hit(rect.x, rect.y);
          return {{count: 1, ready: A.within(top, target), x: rect.x, y: rect.y, names}};
        }})()"""
        return options

    async def _native_select(self, label: str, row: str | None, option: str | None = None,
                             limit: int = 12, search: str | None = None, **locator) -> dict | None:
        await self.ensure()
        selector = _control_js(label, "select", row, **locator)
        return await self.ev(f"""(() => {{
          const control = {selector};
          if (!control?.matches('select')) return null;
          const spec = {json.dumps({'option': option, 'search': search, 'limit': limit}, ensure_ascii=False)};
          const options = [...control.options].filter(el => !el.matches(':disabled, [hidden]'));
          const names = options.map(el => el.label).filter(name => !spec.search || name.includes(spec.search));
          if (spec.option === null) return {{names: names.slice(0, spec.limit), visibleCount: names.length}};
          if (window.__ait.closest(control, ':disabled, [aria-disabled=true], [inert]') || control.multiple) return {{error: 'disabled-or-multiple'}};
          const hits = options.filter(el => el.label === spec.option);
          if (hits.length !== 1) return {{error: 'not-unique', count: hits.length}};
          control.selectedIndex = hits[0].index;
          const EventType = control.ownerDocument.defaultView.Event;
          control.dispatchEvent(new EventType('input', {{bubbles: true, composed: true}}));
          control.dispatchEvent(new EventType('change', {{bubbles: true}}));
          const current = {selector};
          return {{ok: current?.selectedOptions[0]?.label === spec.option}};
        }})()""")

    async def options(self, label: str, row: str | None = None, *, search: str | None = None,
                      limit: int = 12) -> dict:
        if not 1 <= limit <= 50:
            raise ValueError("options 的 limit 范围 1–50")
        native = await self._native_select(label, row, limit=limit, search=search)
        if native is not None:
            return native
        expression = await self._open_select(label, row, search)
        query = self._select_options_js(expression, limit=limit)
        deadline = time.monotonic() + (3 if search is not None else 1.5)
        if search is not None:
            await self.wait_idle(1.5, 0.3)
        while True:
            result = await self.ev(query)
            if result["visibleCount"] or time.monotonic() >= deadline:
                return result
            await asyncio.sleep(0.075)

    async def select(self, label: str, option: str, row: str | None = None, *,
                     search: str | None = None, selector: str | None = None,
                     context: list[str] | None = None, scope: str | None = None) -> dict:
        locator = {"selector": selector, "context": context, "scope": scope}
        native = await self._native_select(label, row, option, search=search, **locator)
        if native is not None:
            if not native.get("ok"):
                raise RuntimeError(f"原生下拉「{row or label}」无法唯一选中「{option}」（{native}）")
            return native
        by_recipe = await self._select_by_recipe(label, row, option, **locator)
        if by_recipe is not None:
            return by_recipe
        expr = await self._open_select(label, row, search, **locator)
        options = self._select_options_js(expr, option)
        deadline = time.monotonic() + 3
        while True:
            result = await self.ev(options)
            if result.get("ready"):
                await self._mouse(result["x"], result["y"])
                break
            if result["count"] > 1:
                raise RuntimeError(f"下拉「{row or label}」有多个同名选项「{option}」")
            if time.monotonic() >= deadline:
                hint = "、".join(result.get("names") or []) or "无可见选项，可指定 search 搜索"
                raise RuntimeError(f"下拉「{row or label}」找不到「{option}」；候选：{hint}")
            await asyncio.sleep(0.075)

        selected = f"""(() => {{
          const A = window.__ait;
          const root = A.pick || {expr}?.closest('.ant-select, .el-select');
          if (!root) return false;
          const labels = root.querySelectorAll('.ant-select-selection-item, .el-select__selected-item');
          const value = A.norm({json.dumps(option, ensure_ascii=False)});
          return [...labels].some(e => A.norm(A.txt(e)) === value || A.norm(e.title) === value);
        }})()"""
        verify_by = time.monotonic() + 0.5
        while await self.ev(selected) is False:
            if time.monotonic() >= verify_by:
                raise RuntimeError(f"下拉「{row or label}」点击后未选中「{option}」")
            await asyncio.sleep(0.05)
        return {"ok": True}

    async def component(self, kind: str, label: str, value: str = "", *, row=None,
                        selector=None, context=None, scope=None) -> dict:
        """按组件配方操作：select / tree-select / cascader / date-picker 等。"""
        from .components import RecipeError, describe, find_recipe, load_all
        from .components import run as run_recipe

        kind = (kind or "").strip().lower()
        aliases = {"date": "date-picker", "daterange": "date-picker", "tree": "tree-select",
                   "cascade": "cascader", "cascader-select": "cascader"}
        recipe_kind = aliases.get(kind, kind)
        control_kind = "select" if recipe_kind in ("select", "tree-select", "cascader") else "input"
        async def _chain_of(expr):
            return await self.ev(f"(() => {{ const c = {expr}; "
                                 f"return c ? window.__ait.componentChain(c) : []; }})()")

        expr = _control_js(label, control_kind, row, selector=selector, context=context, scope=scope)
        chain = await _chain_of(expr)
        if not chain:
            # 上一个操作留下的浮层可能还没收干净，会让字段定位暂时失效：关掉再解析一次。
            try:
                if await self.ev("(() => [...document.querySelectorAll('.el-popper, .ant-select-dropdown, "
                                 ".el-select-dropdown, .ant-picker-dropdown')].some(n => n.offsetWidth > 0))()"):
                    await self.press("Escape")
                    await asyncio.sleep(0.25)
                    chain = await _chain_of(expr)
            except (RuntimeError, TimeoutError):
                pass
        recipes = load_all()
        recipe = next((hit for item in (chain or [])
                       if (hit := find_recipe(recipes, recipe_kind, item["info"]))), None)
        if recipe is None:
            info = (chain or [{}])[0].get("info")
            if recipe_kind in ("select", "tree-select", "cascader"):
                return await self.select(label, value, row=row, selector=selector, context=context, scope=scope)
            self.component_misses.append({"kind": recipe_kind, "label": row or label,
                                          "error": "没有匹配的配方", "structure": describe(info)})
            raise RuntimeError(f"没有适配「{recipe_kind}」的组件配方（结构 {describe(info)}）；"
                               f"可用 `aitest inspect` 看特征")
        try:
            result = await run_recipe(self, recipe, control_expr=expr, value=value, option=value,
                                      label=row or label)
        except RecipeError as exc:
            self.component_misses.append({"kind": recipe_kind, "recipe": recipe.name,
                                          "label": row or label, "error": str(exc)[:200]})
            raise RuntimeError(f"组件「{recipe_kind}」配方执行失败：{exc}") from None
        self.component_used.append({"kind": recipe_kind, "recipe": result["recipe"],
                                    "label": row or label, "value": result.get("value")})
        return result

    async def _select_by_recipe(self, label, row, option, *, selector=None, context=None, scope=None):
        """组件配方优先：命中就按配方选并校验；失败回退旧启发式，并把 miss 记下来。"""
        from .components import RecipeError, find_recipe, load_all
        from .components import run as run_recipe

        expr = _control_js(label, "select", row, selector=selector, context=context, scope=scope)
        chain = await self.ev(f"(() => {{ const c = {expr}; "
                              f"return c ? window.__ait.componentChain(c) : []; }})()")
        recipes = load_all()
        recipe = next((hit for item in (chain or [])
                       if (hit := find_recipe(recipes, "select", item["info"]))), None)
        if recipe is None:
            return None
        try:
            result = await run_recipe(self, recipe, control_expr=expr, option=option, label=row or label)
        except (RecipeError, RuntimeError) as exc:
            self.component_misses.append({"kind": "select", "recipe": recipe.name, "label": row or label,
                                          "error": str(exc)[:200]})
            return None
        self.component_used.append({"kind": "select", "recipe": result["recipe"],
                                    "label": row or label, "value": result.get("value")})
        return {"ok": True, "by": result["recipe"]}

    async def checkbox(self, checked: bool, *, selector: str | None = None, group: str = "",
                       row: str = "", column: str = "", scope: str = "layer", read_only: bool = False) -> dict:
        await self.ensure()
        target_spec = json.dumps({"selector": selector, "group": group, "row": row, "column": column},
                                 ensure_ascii=False)
        locate = f"""(scroll) => {{
          const A = window.__ait;
          const root = {'A.layer()' if scope == 'layer' else 'document'};
          if (!root) return {{count: 0}};
          const spec = {target_spec};
          const controls = spec.selector
            ? [...root.querySelectorAll(spec.selector)].filter(e => e.matches('input[type=checkbox], [role=checkbox]'))
            : A.matrixCheckboxes(root).filter(c => ['group', 'row', 'column'].every(k =>
                !spec[k] || A.norm(c[k]) === A.norm(spec[k]))).map(c => c.el);
          const visible = controls.filter(e => A.vis(e) && getComputedStyle(e).visibility === 'visible');
          if (visible.length !== 1) return {{count: visible.length}};
          const el = visible[0];
          const state = typeof el.checked === 'boolean' ? el.checked
            : el.getAttribute('aria-checked') === 'true';
          const mixed = !!el.indeterminate || el.matches('[aria-checked=mixed]');
          if (!scroll) return {{count: 1, checked: state, mixed}};
          const target = el.closest('label') || el;
          const {{x, y}} = A.rect(target);
          return {{count: 1, checked: state, mixed, x, y,
                   ready: window.__ait.within(window.__ait.hit(x, y), target),
                   disabled: el.matches(':disabled, [aria-disabled=true]')}};
        }}"""
        state = await self.ev(f"({locate})({str(not read_only).lower()})")
        if state["count"] != 1 or read_only or (not state.get('mixed') and state["checked"] == checked):
            return state
        if state["disabled"] or not state["ready"]:
            raise RuntimeError(f"复选框不可操作：{selector or ' / '.join((group, row, column))}")
        await self._mouse(state["x"], state["y"])
        deadline = time.monotonic() + 0.5
        while True:
            state = await self.ev(f"({locate})(false)")
            if (state.get("checked") == checked and not state.get('mixed')) or time.monotonic() >= deadline:
                return state
            await asyncio.sleep(0.05)

    async def tree_check(self, path, checked, *, scope=None, read_only=False):
        await self.ensure()
        wanted = ([scope] if scope else []) + path
        locate = r'''((path,position) => {
          const A=window.__ait, nodes=A.treeChecks(A.layer() || document);
          const hits=nodes.filter(n=>n.path.length===path.length && path.every((s,i)=>A.norm(s)===A.norm(n.path[i])));
          if(hits.length!==1) return {count:hits.length,candidates:nodes.filter(n=>A.norm(n.path.at(-1))===A.norm(path.at(-1))).slice(0,8).map(n=>n.path)};
          const {el,checked,disabled}=hits[0], state={count:1,checked,disabled,path:hits[0].path};
          if (!position) return state;
          const target=el.closest('label') || el;
          const {x,y}=A.rect(target);
          return {...state,x,y,ready:!A.animating(target) && A.within(A.hit(x,y),target)};
        })'''
        async def read(position=False):
            return await self.ev(f'{locate}({json.dumps(wanted)},{json.dumps(position)})')
        state = await read(not read_only)
        if read_only or state['count']!=1 or state['checked']==checked:
            return state
        if state['disabled'] or not state['ready']:
            raise RuntimeError('树节点禁用、动画中或被遮挡，未点击')
        await self._mouse(state['x'],state['y'])
        deadline = time.monotonic()+.8
        while True:
            state = await read()
            if state.get('checked')==checked or time.monotonic()>=deadline:
                return state
            await self.wait_change(.05)
