"""浏览器会话管理限于已接管端点和原始站点，不接受外部调试地址。"""
import asyncio
from urllib.parse import urlsplit

from .cdp import list_targets, page_targets
from .cli_session import _connect
from .web_semantics import http_origin


def info(eng):
    if eng is None:
        return {'connected':False, 'next':'browser_reconnect'}
    connected = bool(eng.conn and not eng.conn.closed)
    return {'connected':connected, 'target_id':eng.target.get('id'), 'origin':http_origin(eng.target.get('url','')),
            'route':eng.live.state.get('route'), 'streaming':eng.vision.active,
            'next':'live_state' if connected else 'browser_reconnect'}


async def targets(eng, origin):
    if not origin:
        raise ValueError('需要已接管的 HTTP(S) 站点')
    pages = page_targets(await asyncio.to_thread(list_targets, eng.endpoint, timeout=2))
    return [p for p in pages if p.get('id') and http_origin(p['url']) == origin
            and urlsplit(p['webSocketDebuggerUrl']).hostname == urlsplit(eng.endpoint).hostname]


async def manage(server, name, args):
    if name == 'browser_status':
        return {**info(server.engine), 'busy':server.page_lock.locked()}
    if server.page_lock.locked():
        raise ValueError('页面操作进行中，不能切换接管目标')
    async with server.page_lock:
        old = server.engine
        if name == 'browser_reconnect':
            from .unattended import ManagedChrome
            managed = getattr(server.open_browser,'__self__',None)
            if isinstance(managed, ManagedChrome) and await managed.restart_if_exited():
                if old:
                    await old.close()
                server.engine = server.live_cursor = server.quality.snapshots.last = None
                server.retry_after = 0.0
                new = await asyncio.wait_for(server.eng(),30)
                server.quality.recoveries += 1
                return {**info(new),'session_reset':True,'next':'重新核对账号和数据，未重放原操作'}
        if old is None:
            if name == 'browser_attach':
                raise ValueError('请先用 browser_targets 确认目标')
            old = await asyncio.wait_for(server.eng(), 30 if server.workspace else 10)
            if name == 'browser_reconnect':
                return info(old)
        origin = server.workspace.origin if server.workspace else http_origin(old.target.get('url',''))
        pages = await targets(old, origin)
        if name == 'browser_targets':
            return {'origin':origin, 'targets':[{'target_id':p['id'], 'path':urlsplit(p['url']).path[:160],
                    'title':str(p.get('title',''))[:80], 'current':p['id']==old.target.get('id')} for p in pages]}
        wanted = old.target.get('id') if name == 'browser_reconnect' else args.get('target_id')
        page = next((p for p in pages if p['id']==wanted), None)
        if not page:
            raise ValueError('目标已失效或来源不符，请用 browser_targets 核对已授权标签页')
        if old.conn and not old.conn.closed and wanted == old.target.get('id'):
            return info(old)
        new = await _connect(old.endpoint, page)
        try:
            new.acceptance = server.acceptance
            if await new.ev('location.origin') != origin:
                raise ValueError('目标站点已改变，接管已取消')
            await new.live_sync()
            await old.close()
        except BaseException:
            await new.close()
            raise
        new.conn.on_timing = server.quality.cdp_timing
        server.engine = new
        server.live_cursor = None
        server.quality.snapshots.last = None
        server.retry_after = 0.0
        server.quality.recoveries += 1
        return info(new)
