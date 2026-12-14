"""把 dump 结果渲染成人能扫的文本（也是模型最省的读法）。"""
from __future__ import annotations


def format_dump(d: dict) -> str:
    out = [f"route  {d.get('route', '')}   ({d.get('title', '')})"]
    tabs = [t for t in (d.get("tabs") or []) if t]
    if tabs:
        out.append(f"tabs   {' | '.join(tabs[:8])}")

    tbl = d.get("table")
    if tbl:
        cols = tbl.get("columns") or []
        out.append(f"table  {len(cols)} 列 · {tbl.get('rowCount', 0)} 行: {' | '.join(cols[:10])}")
        for row in (tbl.get("rows") or [])[:8]:
            if row.strip():
                out.append(f"       {row[:160]}")
        if tbl.get("pager"):
            out.append(f"pager  {tbl['pager']}")
        if tbl.get("empty"):
            out.append(f"empty  {tbl['empty']}")

    form = (d.get("form") or {}).get("fields") or []
    if form:
        out.append("form   （整页表单）")
        for f in form:
            req = " *" if f.get("required") else ""
            err = f"  ⚠ {f['error']}" if f.get("error") else ""
            out.append(f"       {f['label']}{req} = {f.get('value') or '(空)'}{err}")

    form_labels = {f["label"] for f in form}
    for f in (d.get("filters") or []):
        if f["label"] in form_labels:
            continue
        out.append(f"filter {f['label']} = {f.get('value') or '(空)'}")

    layer = d.get("layer")
    if layer:
        out.append(f"layer  {layer.get('title', '')}")
        for f in layer.get("fields") or []:
            req = " *" if f.get("required") else ""
            err = f"  ⚠ {f['error']}" if f.get("error") else ""
            out.append(f"       {f['label']}{req} = {f.get('value') or '(空)'}{err}")
        if layer.get("buttons"):
            out.append(f"buttons {' | '.join(layer['buttons'][:10])}")

    for key in ("notifications", "messages", "errors"):
        vals = [v for v in (d.get(key) or []) if v]
        if vals:
            out.append(f"{key[:9]:9}{' ; '.join(vals[:5])}")

    btns = [b for b in (d.get("buttons") or []) if b]
    if btns and not layer:
        out.append(f"buttons {' | '.join(btns[:12])}")
    return "\n".join(out)


def format_state(d: dict) -> str:
    """动作后的一行状态，替代"动作完再调一次 page_state"。"""
    bits = [f"route={d.get('route') or '/'}"]
    if d.get("layer"):
        bits.append(f"layer={d['layer']}")
    for key, label in (("errors", "错误"), ("notifications", "提示"), ("messages", "消息")):
        vals = [v for v in (d.get(key) or []) if v]
        if vals:
            bits.append(f"{label}={' / '.join(str(v)[:50] for v in vals[:2])}")
    writes = d.get("writes") or []
    if writes:
        bits.append(f"写={','.join(writes[:2])}")
    return " · ".join(bits)


def format_requests(reqs: list[dict], limit: int = 12,
                    post_width: int = 160, resp_width: int = 160) -> str:
    if not reqs:
        return "requests (无)"
    lines = [f"requests {len(reqs)} 条"]
    for r in reqs[-limit:]:
        st = r.get("status") if r.get("status") is not None else "..."
        path = r["url"]
        lines.append(f"  {st} {r['method']:6} {path[:110]}")
        if r.get("post"):
            lines.append(f"       REQ  {r['post'][:post_width]}")
        if r.get("resp"):
            lines.append(f"       RESP {r['resp'][:resp_width]}")
    return "\n".join(lines)
