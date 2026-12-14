"""P2' 探索：**AI 自己点一遍**，不需要人演示。

流程：从当前页或菜单出发 → 结构化回读 → （可选）核验已确认的弹层入口
产物与 record 相同：pages.json + 场景骨架，但全程零人工点击。

深度探索只尝试显式确认并在当前页面重新匹配的弹层入口。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from urllib.parse import urlsplit

import yaml

from .web_semantics import is_api_request, request_key

NAV_JS = r"""
(() => {
  const A = window.__ait;
  return A.query(document, 'a[href], [role=menuitem], .ant-menu-item, [role=tab]').filter(el => {
    if (!A.rendered(el) || A.closest(el, '[disabled], [aria-disabled=true], [inert]')) return false;
    if (el.matches('a[href]')) {
      return A.closest(el, 'nav, [role=navigation], [role=menu], .ant-menu') && el.origin === location.origin
        && !el.hasAttribute('download') && (!el.target || el.target === '_self');
    }
    return true;
  }).map(el => ({name: A.acc(el), role: A.actionRole(el),
    active: el.matches('[aria-current=page], [aria-selected=true], .ant-menu-item-selected')})).filter(item => item.name);
})()
"""

# 只读枚举可交互控件。各表只取第一条可见数据行，避免将同一行操作按条数重复列出。
# 候选和点击共用同一段定位，点击时再核对页面、控件和唯一性。
ENTRY_JS = r"""
({expectedUrl, entry, inLayer}) => {
  const ait = window.__ait;
  const layer = ait.layer();
  if (location.href !== expectedUrl || Boolean(layer) !== inLayer) return null;
  const root = layer || document;
  const rows = 'tbody tr, [role=row]';
  const firstRows = new Map();
  for (const row of ait.query(root, rows)) {
    if (!ait.rendered(row) || !row.querySelector('td,[role=cell],[role=gridcell]')) continue;
    const table = row.closest('table,[role=table],[role=grid],[role=treegrid]');
    if (table && !firstRows.has(table)) firstRows.set(table, row);
  }
  const candidates = [];
  for (const el of ait.query(root, `${ait.ROLES.button}, ${ait.ROLES.link}`)) {
    if (!ait.rendered(el) || el.closest(':disabled,[aria-disabled=true],[inert]')) continue;
    if ((el.form && ['submit', 'reset'].includes(el.type)) || el.hasAttribute('download')) continue;
    if (el.matches('a[href]')) {
      if (el.origin !== el.ownerDocument.location.origin || el.origin !== location.origin || (el.target && el.target !== '_self')) continue;
    }
    const row = el.closest(rows);
    const table = row?.closest('table,[role=table],[role=grid],[role=treegrid]');
    if (row && firstRows.get(table) !== row) continue;
    const name = ait.acc(el) || el.getAttribute('title') || el.value;
    if (typeof name !== 'string' || !name.trim()) continue;
    const info = {
      name: name.trim(),
      role: el.getAttribute('role') || (el.matches('a') ? 'link' : 'button'),
      tag: el.localName,
      scope: row ? 'row' : 'page',
      table: table?.getAttribute('aria-label') || ait.txt(table?.querySelector('caption')),
    };
    candidates.push({el, info});
  }
  if (!entry) return candidates.map(({info}) => info);
  const matches = candidates.filter(({info}) => info.name === entry.name);
  if (matches.length !== 1) return false;
  const {el, info} = matches[0];
  if (!Object.keys(info).every(key => info[key] === entry[key])) return false;
  const {ready, x, y} = ait.controlPoint(el);
  return ready ? {x, y} : false;
}
"""


class Explorer:
    def __init__(self, engine, out_dir: str, feature: str, deep: bool = False, max_pages: int = 20,
                 reuse: bool = False, open_action: str | None = None, close_action: str | None = None,
                 emit=print):
        self.eng = engine
        self.out_dir = out_dir
        self.feature = feature
        self.deep = deep
        self.max_pages = max_pages
        self.reuse = reuse
        self.open_action = open_action
        self.close_action = close_action
        self.emit = emit
        self.origin = ""
        self.routes: dict[str, dict] = {}
        self.api: list[dict] = []
        self._api_seen: set = set()
        self.steps: list[dict] = []
        self.old_routes: dict[str, dict] = {}
        self.old_api: list[dict] = []
        self.status: dict[str, str] = {}

    def load_old(self):
        """检查产物归属，增量模式下读入上次的页面记录。"""
        try:
            with open(os.path.join(self.out_dir, "pages.json"), encoding="utf-8") as f:
                old = json.load(f) or {}
        except (OSError, ValueError):
            return
        if not isinstance(old, dict):
            return
        if old.get("origin") not in (None, self.origin):
            raise ValueError("产物目录的 pages.json 属于其他站点，请为当前站点选用独立的 --out")
        if not self.reuse:
            return
        self.old_routes = old.get("routes") or {}
        self.old_api = old.get("api") or []

    def _snapshot_api(self, mark: int):
        for rec in self.eng.since(mark):
            if not is_api_request(rec):
                continue
            p = urlsplit(rec["url"])
            key = request_key(rec)
            if key in self._api_seen:
                continue
            self._api_seen.add(key)
            self.api.append({
                "method": rec["method"],
                "origin": key[0],
                "path": p.path,
                "query": [q.split("=")[0] for q in (p.query or "").split("&") if q],
                "status": rec.get("status"),
                "req_shape": _shape(rec.get("post")),
                "resp_shape": _shape(rec.get("resp")),
            })

    async def nav_items(self) -> list[str]:
        await self.eng.ensure()
        items = await self.eng.ev(NAV_JS)
        return list(dict.fromkeys(item["name"] for item in items))

    async def visit(self, item: str) -> tuple[bool, str]:
        await self.eng.ensure()
        choices = [entry for entry in await self.eng.ev(NAV_JS) if entry["name"] == item]
        if len(choices) != 1:
            return False, f"导航入口匹配 {len(choices)} 个"
        before = await self.eng.dump()
        mark = self.eng.mark()
        if choices[0]["active"]:
            await self._record(before["route"], mark)
            return True, before["route"]
        click = {"text": item, "role": choices[0]["role"], "scope": "page", "strict": True}
        await self.eng.click(**click)
        after = await self._await_view(before)
        if self.eng.writes_since(mark):
            raise ValueError(f"导航「{item}」后观测到疑似写请求，已停止遍历")
        if not after:
            return False, "点击后未观察到页面变化"
        if after.get("layer"):
            raise ValueError(f"导航「{item}」打开了弹层，请确认当前状态")
        key = after["route"]
        if after["url"] == before["url"]:
            key += f"::view:{item}"
            await self._record(key, mark, navigation={"from": before["url"], "url": after["url"], "click": click})
        else:
            await self._record(key, mark, navigation={"url": after["url"]})
        return True, key

    async def _await_view(self, before: dict) -> dict | None:
        prev = None
        for _ in range(24):
            await asyncio_sleep(0.15)
            try:
                now = await self.eng.dump()
            except (RuntimeError, asyncio.TimeoutError):
                continue
            if now["origin"] != self.origin:
                raise ValueError("导航已离开本次探索的站点")
            signature = _view(now)
            if signature != _view(before) and signature == prev:
                return now
            prev = signature
        return None

    async def _record(self, route: str, mark: int, navigation: dict | None = None):
        url = await self.eng.ev("location.href")
        if await self.eng.ev("location.origin") != self.origin:
            raise ValueError("页面已离开本次探索的站点")
        await self.eng.wait_idle(3.0, 0.35)
        d = await self._stable_dump()
        if await self.eng.ev("location.href") != url:
            raise ValueError("页面地址在读取期间发生变化，已停止探索")
        rec = {
            "title": d.get("title"),
            "tabs": [t for t in (d.get("tabs") or []) if t][:8],
            "filters": [{"label": f["label"], "type": f.get("type") or "input"}
                        for f in (d.get("filters") or [])],
            "columns": ((d.get("table") or {}).get("columns") or []),
            "buttons": [b for b in (d.get("buttons") or [])][:15],
            "layerTitles": [],
            "fields": [],
        }
        old = self.old_routes.get(route) or {}
        if navigation:
            rec["navigation"] = navigation
        page_key = hashlib.sha256((url + (route if "::view:" in route else "")).encode("utf-8")).hexdigest()
        if old.get("page_key") == page_key and old.get("confirmed_entry"):
            rec["confirmed_entry"] = old["confirmed_entry"]
            if old.get("confirmed_close"):
                rec["confirmed_close"] = old["confirmed_close"]
        rec["page_key"] = page_key
        rec["signature"] = route_signature(rec)
        if self.deep:
            await self._discover_entries(rec, url)
        elif old.get("page_key") == page_key and old.get("signature") == rec["signature"]:
            rec["entry_candidates"] = old.get("entry_candidates", [])
        rec["seen_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        same = (self.reuse and old.get("page_key") == page_key and self.open_action is None
                and old.get("signature") == rec["signature"]
                and old.get("entry_candidates", []) == rec.get("entry_candidates", []))
        if same:
            # 签名没变：沿用已确认的入口上次采集到的弹层信息
            if rec.get("confirmed_entry"):
                for k in ("fields", "layerTitles"):
                    rec[k] = old.get(k) or []
            self.status[route] = "reused"
        else:
            self.status[route] = "changed" if old else "new"
        rec["reused"] = same
        self.routes[route] = rec
        self._snapshot_api(mark)
        self.steps.append({"route": route, "rows": (d.get("table") or {}).get("rowCount", 0),
                           "columns": self.routes[route]["columns"], "navigation": navigation})
        if self.deep and not same and (self.open_action is not None or rec.get("confirmed_entry")):
            await self.probe_layer(rec, url)

    async def _stable_dump(self, tries: int = 4) -> dict:
        """连读到两次结构一样为止：冷启动时第一次 dump 常拿到"表格还没渲染"的空壳，
        那会把签名记错，下一轮 --reuse 就白重摸一遍。"""
        prev, d = None, {}
        for _ in range(tries):
            d = await self.eng.dump()
            cur = _structure(d)
            if cur == prev:
                return d
            prev = cur
            await asyncio_sleep(0.35)
        return d

    async def _entries(self, url: str, entry: dict | None = None, *, in_layer: bool = False):
        args = json.dumps({"expectedUrl": url, "entry": entry, "inLayer": in_layer})
        result = await self.eng.ev(f"({ENTRY_JS})({args})")
        if entry and isinstance(result, dict):
            await self.eng._mouse(result["x"], result["y"])
            return True
        return result

    async def _discover_entries(self, rec: dict, url: str):
        rec["entry_candidates"] = await self._entries(url) or []
        if not rec["entry_candidates"]:
            return
        names = list(dict.fromkeys(c["name"] for c in rec["entry_candidates"]))
        self.emit(f"· 控件候选：{' / '.join(names[:15])}（完整列表见 pages.json）")

    async def probe_layer(self, rec: dict, url: str):
        entry = rec.get("confirmed_entry")
        if self.open_action is not None:
            matches = [c for c in rec["entry_candidates"] if c["name"] == self.open_action]
            if len(matches) != 1:
                raise ValueError(f"入口 {self.open_action!r} 需要唯一可用控件，当前匹配 {len(matches)} 个")
            entry = matches[0]
        if not entry:
            return
        if sum(c["name"] == entry["name"] for c in rec["entry_candidates"]) != 1 or entry not in rec["entry_candidates"]:
            rec.pop("confirmed_entry", None)
            rec.pop("confirmed_close", None)
            self.emit(f"· 入口 {entry['name']!r} 已缺失、变化或不唯一，请重新确认")
            return

        # 本次核验成功后再恢复旧确认。中途停止时，下次只做候选发现。
        close = rec.pop("confirmed_close", None) if self.open_action is None else None
        rec.pop("confirmed_close", None)
        if rec.pop("confirmed_entry", None):
            self.write_pages()
        mark = self.eng.mark()
        if not await self._entries(url, entry):
            raise ValueError("点击前页面或入口发生变化，已停止探索")
        opened = await self.eng.wait_layer(2.5)
        if self.eng.writes_since(mark):
            raise ValueError(f"入口 {entry['name']!r} 后观测到疑似写请求，已停止探索，请核对数据")
        if not opened or await self.eng.ev("location.href") != url:
            raise ValueError(f"入口 {entry['name']!r} 未打开当前页面内的弹层，已停止探索")
        layer = (await self.eng.dump()).get("layer") or {}
        if not layer:
            raise ValueError("弹层在读取前消失，已停止探索")
        fields = layer.get("fields") or await self.eng.ev(r"""(() => {
          const ait = window.__ait;
          const layer = ait.layer();
          if (!layer) return [];
          return [...layer.querySelectorAll('input:not([type=hidden]), select, textarea')]
            .filter(el => ait.rendered(el))
            .map(el => ({
              label: ait.acc(el) || ait.txt(el.labels?.[0]),
              required: el.required || el.getAttribute('aria-required') === 'true'
            }))
            .filter(field => field.label);
        })()""")
        if self.eng.writes_since(mark):
            raise ValueError("读取弹层时观测到疑似写请求，已停止探索，请核对数据")
        if self.close_action is not None:
            candidates = await self._entries(url, in_layer=True) or []
            matches = [c for c in candidates if c["name"] == self.close_action]
            if len(matches) != 1:
                raise ValueError(f"弹层内的关闭控件 {self.close_action!r} 匹配 {len(matches)} 个，请手动检查")
            close = matches[0]
        if close:
            if not await self._entries(url, close, in_layer=True):
                raise ValueError(f"弹层关闭控件 {close['name']!r} 已变化，请手动检查")
        else:
            await self.eng.press("Escape")
        await self.eng.wait_idle(2.0, 0.35)
        if self.eng.writes_since(mark):
            raise ValueError("关闭弹层后观测到疑似写请求，已停止探索，请核对数据")
        if await self.eng.ev("!!window.__ait.layer()") or await self.eng.ev("location.href") != url:
            raise ValueError("尝试关闭弹层后未回到原页面状态，请手动检查弹层")
        rec["layerTitles"].append(layer.get("title") or entry["name"])
        rec["fields"] = [{"label": f["label"], "required": bool(f.get("required")), "via": entry["name"]}
                         for f in fields]
        rec["confirmed_entry"] = entry
        if close:
            rec["confirmed_close"] = close
        self._snapshot_api(mark)
        self.emit(f"· 已核验入口 {entry['name']!r}，记录 {len(rec['fields'])} 个字段")

    def build(self) -> dict:
        # 增量合并：本次没访问到的路由/接口保留上次的，不因为 --max-pages 或只逛一页就丢掉
        routes = dict(self.old_routes)
        routes.update(self.routes)
        api = {request_key(r): r for r in self.old_api}
        api.update({request_key(r): r for r in self.api})
        return {
            "feature": self.feature,
            "origin": self.origin,
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "mode": "explore(reuse)" if self.reuse else "explore(auto)",
            "auth_header": self.eng.auth[0] if self.eng.auth else None,
            "routes": routes,
            "api": list(api.values()),
        }

    def write_pages(self):
        from tempfile import NamedTemporaryFile

        os.makedirs(self.out_dir, exist_ok=True)
        pages_path = os.path.join(self.out_dir, "pages.json")
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.out_dir, delete=False) as f:
            tmp = f.name
            try:
                json.dump(self.build(), f, ensure_ascii=False, indent=1)
                f.close()
                os.replace(tmp, pages_path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        return pages_path

    def write(self):
        pages_path = self.write_pages()
        scen_dir = os.path.join(self.out_dir, "scenarios")
        os.makedirs(scen_dir, exist_ok=True)
        scen_path = os.path.join(scen_dir, f"{self.feature}.explored.yaml")
        steps = []
        for observation in self.steps:
            nav = observation.get("navigation") or {}
            target = nav.get("from") or nav.get("url") or observation["route"]
            if target.startswith("//"):
                target = self.origin + target
            steps.append({"goto": target})
            if nav.get("click"):
                steps.append({"click": nav["click"]})
            if observation["columns"]:
                steps.append({"expect": {"columns": observation["columns"][:8]}})
            if observation["rows"]:
                steps.append({"expect": {"rows": observation["rows"]}})
        with open(scen_path, "w", encoding="utf-8") as f:
            f.write("# 自动记录页面结构。业务期望由测试人员补充。\n")
            yaml.safe_dump({"name": self.feature, "source": "auto",
                            "mutates": any("click" in step for step in steps),
                            "steps": steps or ["dump"]}, f, allow_unicode=True, sort_keys=False)
        return pages_path, scen_path

async def asyncio_sleep(s: float):
    import asyncio

    await asyncio.sleep(s)


def route_signature(route: dict) -> str:
    """页面结构指纹：只由"看得见的结构"决定，用于判断要不要重新摸底。

    不包含抽屉字段（那要开抽屉才知道），所以 `--reuse` 不会发现"抽屉里多了一个必填项"；
    这类变更靠点开抽屉的场景去兜。也绝不用它驱动点击——定位永远实时解析。
    """
    parts = [
        "|".join(route.get("tabs") or []),
        "|".join(f"{f.get('label')}:{f.get('type')}" for f in route.get("filters") or []),
        "|".join(route.get("columns") or []),
        "|".join(route.get("buttons") or []),
    ]
    return hashlib.sha1("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def _structure(d: dict) -> tuple:
    """从一次 dump 里抽出"结构"，用来判断两次回读是否已经稳定。"""
    return (
        tuple(t for t in (d.get("tabs") or []) if t),
        tuple((f.get("label"), f.get("type") or "input")
              for f in (d.get("filters") or [])),
        tuple((d.get("table") or {}).get("columns") or []),
        tuple(d.get("buttons") or []),
    )


def _view(snapshot: dict) -> tuple:
    layer = snapshot.get("layer") or {}
    return (snapshot.get("url"), snapshot.get("title"), snapshot.get("activeTab"), layer.get("title"),
            bool(layer), _structure(snapshot), snapshot.get("headings"))


async def explore(engine, out_dir: str, feature: str, deep: bool, max_pages: int, emit=print,
                  reuse: bool = False, menu: list[str] | None = None, current: bool = False,
                  open_action: str | None = None, close_action: str | None = None):
    ex = Explorer(engine, out_dir, feature, deep=deep or open_action is not None, max_pages=max_pages,
                  reuse=reuse, open_action=open_action, close_action=close_action, emit=emit)
    ex.origin = await engine.ev("location.origin")
    ex.load_old()
    await engine.ensure()
    if await engine.ev("!!window.__ait.layer()"):
        raise ValueError("请先关闭当前弹层，再探索页面")
    items = []
    if current or open_action is not None:
        route = await engine.ev("window.__ait.route()")
        await ex._record(route, engine.mark())
    else:
        items = await ex.nav_items()
        emit(f"发现 {len(items)} 个导航候选：{' / '.join(items[:12])}")
        if menu:
            missing = set(menu) - set(items)
            if missing:
                raise ValueError(f"未发现导航入口：{'、'.join(sorted(missing))}")
            items = list(dict.fromkeys(menu))
        else:
            items = []
            await ex._record(await engine.ev("window.__ait.route()"), engine.mark())
    visited = 0
    for item in items:
        if visited >= max_pages:
            emit(f"到达 --max-pages={max_pages} 上限，停止")
            break
        ok, why = await ex.visit(item)
        if ok:
            visited += 1
            note = {"reused": "  ♻ 复用（签名未变）",
                    "changed": "  ~ 结构变了，重摸"}.get(ex.status.get(why, ""), "")
            emit(f"✓ {item}  → {why}{note}")
        else:
            emit(f"· {item}（跳过：{why}）")
    pages, scen = ex.write()
    merged = ex.build()
    tally = {k: sum(1 for v in ex.status.values() if v == k) for k in ("reused", "changed", "new")}
    emit(f"pages    {pages}  (本次 {len(ex.routes)}：复用 {tally['reused']} / 重摸 "
         f"{tally['changed'] + tally['new']}；累计 {len(merged['routes'])} 个路由 / "
         f"{len(merged['api'])} 个接口)")
    emit(f"scenario {scen}")
    return pages, scen


def _shape(resp: str | None):
    if not resp:
        return None
    try:
        data = json.loads(resp)
    except Exception:
        return "string"
    if isinstance(data, dict):
        if "data" in data and len(data) <= 3:
            return {"wrapper": list(data.keys())}
        return {"keys": list(data.keys())[:12]}
    if isinstance(data, list):
        first = data[0] if data else None
        return {f"array[{len(data)}]": list(first.keys())[:12] if isinstance(first, dict) else None}
    return type(data).__name__
