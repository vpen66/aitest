"""页面结构增量、短引用和布局风险。"""

import json
from urllib.parse import urlsplit


async def layout(engine, selector="button,input,select,textarea,[role=button],th,td", limit=20):
    if type(limit) is not int or not 1 <= limit <= 100 or not isinstance(selector, str):
        raise ValueError("layout 需要有效 selector 和 1–100 的 limit")
    return await engine.ev(
        """((selector,limit) => {
      const out = [];
      if(document.documentElement.scrollWidth > innerWidth + 1) out.push({issue:'horizontal-scroll'});
      for (const e of document.querySelectorAll(selector)) {
        if(out.length >= limit) break;
        const r=e.getBoundingClientRect(), style=getComputedStyle(e);
        if(!r.width || !r.height || r.bottom<=0 || r.top>=innerHeight || style.visibility==='hidden') continue;
        const name=(e.getAttribute('aria-label')||e.innerText||e.placeholder||e.tagName).slice(0,50);
        const x=r.left+r.width/2, y=r.top+r.height/2;
        if(r.left < -1 || r.right > innerWidth+1) out.push({issue:'outside-viewport',name});
        else if(e.scrollWidth > e.clientWidth+2 && /hidden|clip/.test(style.overflowX)) out.push({issue:'clipped', name});
        else if(y>0 && y<innerHeight && !e.disabled && e.matches('input,button,select,[role=button]') &&
            !e.contains(document.elementFromPoint(x,y))) out.push({issue:'obscured',name});
      }
      return out;
    })("""
        + json.dumps(selector)
        + ","
        + str(limit)
        + ")"
    )


def compact(dump):
    items = {}
    layer = dump.get("layer") or {}
    buttons = layer.get("buttons") if layer else dump.get("buttons")
    fields = layer.get("fields") if layer else (dump.get("form") or {}).get("fields") or dump.get("filters")
    for i, name in enumerate(buttons or [], 1):
        items[f"b{i}"] = {"text": name, "role": "button", "scope": "layer" if layer else "page"}
    for i, field in enumerate(fields or [], 1):
        items[f"f{i}"] = {key: field.get(key) for key in ("label", "value", "required", "error")}
    return {
        "route": dump.get("route"),
        "title": dump.get("title"),
        "layer": layer.get("title"),
        "controls": items,
        "table": dump.get("table"),
        "messages": dump.get("messages"),
        "notifications": dump.get("notifications"),
        "errors": dump.get("errors"),
    }


class Snapshots:
    def __init__(self):
        self.seq = 0
        self.last = None

    async def read(self, eng, since=None):
        snap = compact(await eng.dump())
        identity = (eng, await eng.ev("[location.href,performance.timeOrigin]"))
        delta = self.last and self.last[0] == identity and since == self.seq
        self.seq += 1
        if delta:
            before = self.last[1]
            changed = {k: v for k, v in snap.items() if k != "controls" and before.get(k) != v}
            old, new = before["controls"], snap["controls"]
            changed["controls"] = {k: new.get(k) for k in old.keys() | new.keys() if old.get(k) != new.get(k)}
            result = {"changes": changed, "since": since}
        else:
            result = {
                "snapshot": snap,
                "apis": sorted(
                    {
                        r["method"] + " " + urlsplit(r["url"]).path
                        for r in eng.since(0)
                        if r.get("resource_type") in ("XHR", "Fetch")
                    }
                )[:40],
            }
        self.last = (identity, snap)
        return {"snapshot_id": self.seq, **result}

    async def resolve(self, eng, args):
        if not self.last or self.seq != args.get("snapshot_id"):
            raise ValueError("引用已过期，请重新 inspect_feature")
        previous = self.last
        await self.read(eng, self.seq)
        if self.last != previous:
            raise ValueError("页面已变化，请重新 inspect_feature")
        ref = args["ref"]
        control = previous[1]["controls"].get(ref)
        if control and ref.startswith("b") and args["action"] == "click":
            return {**control, "strict": True}
        if control and ref.startswith("f") and args["action"] in ("fill", "select"):
            label = control["label"]
            if label and sum(v.get("label") == label for v in previous[1]["controls"].values()) == 1:
                return {label: args["value"]}
        raise ValueError("引用不唯一、动作不匹配或控件不存在")


async def page_inventory(eng, *, tabs=None, all_tabs=False, include_values=False, limit=20):
    """一次采集当前页（可选依次切换页签）的紧凑页面清单，并尽量恢复原页签。"""
    from .actions import execute_action
    from .query_ui import query_ui

    if type(all_tabs) is not bool or type(include_values) is not bool:
        raise ValueError('all_tabs 和 include_values 需要布尔值')
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError('limit 需要 1–50 整数')
    if tabs is not None and (not isinstance(tabs, list) or not 1 <= len(tabs) <= 12 or
                             any(not isinstance(name, str) or not name.strip() for name in tabs)):
        raise ValueError('tabs 需要 1–12 个非空页签名称')
    if tabs is not None and all_tabs:
        raise ValueError('tabs 和 all_tabs 不能同时使用')

    include = ['tabs', 'fields', 'buttons', 'validation', 'dialogs', 'loading']
    if include_values:
        include.append('values')

    async def snapshot():
        ui = await query_ui(eng, scope='page', include=include, limit=limit)
        table = None
        try:
            value = await eng.table(scope='page', limit=min(limit, 5))
            if isinstance(value, dict) and value.get('count') == 1:
                table = {'columns': value.get('columns', []), 'rowCount': value.get('rowCount', 0),
                         'rows': value.get('rows', [])[:3], 'pager': value.get('pager', '')}
        except (AttributeError, RuntimeError, OSError):
            pass
        tabs_now = ui.get('tabs') or []
        active = next((item.get('name') for item in tabs_now if item.get('selected')), '')
        state = getattr(eng, 'live', None)
        state = getattr(state, 'state', {}) or {}
        return {'url': state.get('url') or '', 'route': state.get('route') or '',
                'title': state.get('title') or '', 'active_tab': active,
                'tabs': tabs_now, 'fields': ui.get('fields', []), 'buttons': ui.get('buttons', []),
                'validation': ui.get('validation', []), 'dialogs': ui.get('dialogs', []),
                'loading': ui.get('loading', False), 'table': table}

    first = await snapshot()
    available = first.get('tabs') or []
    if all_tabs:
        targets = [item.get('name') for item in available if not item.get('disabled') and item.get('name')]
    elif tabs is not None:
        names = []
        for name in tabs:
            item = next((row for row in available if row.get('name') == name), None)
            if not item:
                raise ValueError(f'找不到页签「{name}」；可用页签：{[row.get("name") for row in available]}')
            if item.get('disabled'):
                raise ValueError(f'页签「{name}」当前禁用')
            names.append(name)
        targets = names
    else:
        targets = []

    original = first.get('active_tab') or ''
    collected = [first]
    current = original
    truncated = False
    if len(targets) > 12:
        targets = targets[:12]
        truncated = True
    try:
        for name in targets:
            if name == current:
                continue
            await execute_action(eng, 'click', {'text': name, 'role': 'tab', 'exact': True})
            try:
                await eng.wait_idle(3.0, .1, dom=True)
            except (TypeError, AttributeError):
                pass
            if hasattr(eng, 'live_sync'):
                await eng.live_sync()
            state = await snapshot()
            collected.append(state)
            current = state.get('active_tab') or name
    finally:
        if original and current != original:
            try:
                await execute_action(eng, 'click', {'text': original, 'role': 'tab', 'exact': True})
                await eng.wait_idle(3.0, .1, dom=True)
                if hasattr(eng, 'live_sync'):
                    await eng.live_sync()
                current = original
            except (RuntimeError, OSError, AttributeError):
                pass
    return {'status': 'partial' if truncated else 'completed',
            'tabs_total': len(available), 'tabs_collected': len(collected),
            'original_tab': original, 'restored': not original or current == original,
            'truncated': truncated, 'pages': collected}
