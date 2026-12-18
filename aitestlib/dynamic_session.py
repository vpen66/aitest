"""同一显示模式共享 Chrome，每个来源重新接管标签页、游标和验收报告。"""
import asyncio
import json

from .acceptance import Acceptance, plan_catalog
from .blackbox import Workspace
from .mcp_policy import PolicyError
from .mcp_schema import BROWSER_OPEN
from .mcpsrv import Server, ToolFailure
from .unattended import ManagedChrome, open_options


class DynamicSession:
    def __init__(self, workspace):
        self.workspace = workspace
        self.plans = plan_catalog(workspace)
        self.idle = Server(None, workspace=workspace)
        self.tools = [BROWSER_OPEN, *self.idle.tools]
        self.idle.tools = self.tools
        self.policy = self.idle.policy
        self.current = self.idle
        self.chrome = None
        self.switching = False
        self.active = 0
        self.executed = {}

    @property
    def engine(self):
        return self.current.engine

    def cancel(self, task):
        self.current.cancel(task)

    async def call(self, name, args):
        if self.switching:
            raise ToolFailure('正在切换测试地址，请等待 browser_open 返回')
        if self.current is self.idle and getattr(self.workspace, 'auto_resolve', False):
            try:
                self._refresh_workspace()
            except (OSError, ValueError):
                self.workspace.auto_resolve = False
        if name == 'browser_open':
            if self.active:
                raise ToolFailure('还有操作未结束，未切换站点')
            url,headless = open_options(args,self.chrome)
            if self.current is not self.idle and self.engine and getattr(self.engine, 'conn', None):
                current_url = ((getattr(self.engine, 'live', None) and self.engine.live.state.get('url'))
                               or self.engine.target.get('url', ''))
                from urllib.parse import urlsplit
                old, wanted = urlsplit(current_url), urlsplit(url)
                if (self.chrome and headless == self.chrome.headless
                        and old.scheme == wanted.scheme and old.netloc == wanted.netloc
                        and old.path == wanted.path):
                    raise ToolFailure(
                        '已经在同源页面，站内路由不要用 browser_open 重复打开；'
                        '需要重置页面请在 run_suite 内使用 goto 动作')
            self.switching = True
            try:
                return await self.open(url,headless)
            finally:
                self.switching = False
        if self.current is self.idle:
            if name in ('quality_report','browser_status','metrics'):
                data = json.loads(await self.idle.call(name,args))
                data.update(next='browser_open',origin=None,headless=False)
                return json.dumps(data,ensure_ascii=False)
            if name not in ('tool_help','blackbox_files'):
                raise PolicyError('尚未选站，请用 browser_open 打开用户明确提供的测试地址')
        self.active += 1
        try:
            return await self.current.call(name,args)
        finally:
            self.active -= 1

    async def open(self, url, headless=False):
        self._refresh_workspace()
        bound = self.workspace.bind(url)
        previous = self.chrome.origin if self.chrome else None
        restart = previous != bound.origin or self.chrome.headless != headless
        if restart:
            initial = self.plans.get(bound.origin)
            gate = Acceptance(bound,plan_file=initial.plan_file if initial else None)
            if (initial and (getattr(gate,'plan_digest',None) != initial.plan_digest
                             or gate.requirements != initial.requirements)) or (not initial and gate.plan):
                raise PolicyError('授权或需求已变化，请核对后重启 MCP')
            if self.chrome and self.chrome.headless == headless:
                try:
                    await self.chrome.switch_site(url,acceptance=gate)
                    await self.finish_site()
                except BaseException:
                    await self.close()
                    raise
            else:
                await self.close()
                self.chrome = ManagedChrome(url,acceptance=gate,headless=headless)
            for key, row in gate.rows.items():
                prior = self.executed.get((bound.origin,key))
                if prior:
                    row.update(status='previous_run',previous_run=prior)
            bound.acceptance = gate
            self.current = Server(self.chrome.open,workspace=bound)
            self.current.tools = self.tools
        try:
            if not restart:
                eng = self.engine
                if not eng or not eng.conn or eng.conn.closed:
                    raise ToolFailure('浏览器断开，请先 browser_reconnect 并核对身份')
                await asyncio.wait_for(self.chrome.navigate(eng,url),25)
                self.current.live_cursor = self.current.quality.snapshots.last = None
                self.current.query_cache.clear()
            result = json.loads(await self.current.call('live_state',{}))
            if result['state'].get('origin') != bound.origin:
                raise PolicyError('站点不匹配，已停止')
            result.update(origin=bound.origin,session_reset=bool(previous and restart),
                          run_id=self.current.acceptance.id,case_ids=list(self.current.acceptance.rows))
            try:
                inventory = json.loads(await asyncio.wait_for(
                    self.current._dispatch('page_inventory', {'limit':20}), 8))
                result['inventory'] = inventory
            except Exception as exc:
                result['inventory_error'] = str(exc)[:160]
            return json.dumps(result,ensure_ascii=False)
        except BaseException:
            # 导航失败后不能让随后的操作落到上一次打开的站点。
            await self.close()
            raise

    def _refresh_workspace(self):
        """DSH 的 MCP 进程可能先于当前会话启动，首次选站时再解析一次工作区。"""
        if not getattr(self.workspace, 'auto_resolve', False):
            return
        fresh = Workspace.default()
        self.workspace.auto_resolve = False
        if fresh.root != self.workspace.root:
            self.workspace.__dict__.update(fresh.__dict__)
            self.workspace.auto_resolve = False
            self.plans = plan_catalog(self.workspace)
        else:
            self.workspace.source = fresh.source
            self.workspace.session_file = fresh.session_file
            self.workspace.ambiguous = fresh.ambiguous
            self.workspace.warning = fresh.warning

    async def finish_site(self):
        current, self.current = self.current, self.idle
        if current is self.idle:
            return
        gate = current.acceptance
        for key, row in gate.rows.items():
            if row['status']!='pending':
                self.executed.setdefault((gate.origin,key),gate.id)
        await current.close()

    async def close(self):
        if not self.chrome:
            return
        chrome, self.chrome = self.chrome, None
        try:
            await self.finish_site()
        finally:
            await chrome.close()
