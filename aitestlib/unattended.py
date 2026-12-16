"""按用户配置延迟启动独立无头 Chrome，退出时只回收本进程创建的实例。"""
import asyncio
import os
import subprocess
import tempfile
import time

from . import browser
from .cdp import CDPUnavailable, list_targets, page_targets
from .cli_session import _connect
from .web_semantics import http_origin


HEADLESS_ARGS = ('--headless=new', '--window-size=1440,960', '--disable-background-timer-throttling',
                 '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding')


class ManagedChrome:
    def __init__(self, url):
        self.origin = http_origin(url)
        if not self.origin:
            raise ValueError('--auto-start-url 需要不含凭据的 HTTP(S) 地址')
        self.url = url
        self.temp = self.process = self.endpoint = self.target_id = None

    async def open(self):
        if not self.process:
            exe = browser.find_browser()
            if not exe:
                raise RuntimeError(browser.NOT_FOUND_HINT)
            self.temp = tempfile.TemporaryDirectory(prefix='aitest-headless-')
            profile = self.temp.name
            log = os.path.join(profile, 'chrome.log')
            cmd = browser.build_command(exe, 0, profile, self.url, HEADLESS_ARGS)
            try:
                self.process = browser.launch(cmd, log)
                self.endpoint = await asyncio.to_thread(browser.wait_active_endpoint, profile, None,
                                                        time.monotonic() + 7, self.process, log)
            except BaseException:
                await self.close()
                raise
        if self.process.poll() is not None:
            raise RuntimeError('托管浏览器已退出，原登录态已丢失，请重新启动 MCP')
        pages = page_targets(await asyncio.to_thread(list_targets, self.endpoint, timeout=1))
        choices = [p for p in pages if http_origin(p['url']) == self.origin and
                   (not self.target_id or p.get('id') == self.target_id)]
        if len(choices) != 1:
            raise CDPUnavailable('未找到唯一的托管目标页，请核对启动地址和重定向站点')
        self.target_id = choices[0]['id']
        eng = await _connect(self.endpoint, choices[0])
        try:
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                try:
                    origin = await eng.ev("document.readyState !== 'loading' && location.origin")
                    if origin == self.origin:
                        await eng.live_sync()
                        if eng.live.state.get('origin') == self.origin:
                            return eng
                except RuntimeError:
                    pass  # 初始空白文档的执行上下文在跳转时失效
                await eng.wait_change(.1)
            raise CDPUnavailable('托管页面尚未加载到配置的站点')
        except BaseException:
            await eng.close()
            raise

    async def close(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                await asyncio.to_thread(self.process.wait, timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                await asyncio.to_thread(self.process.wait, timeout=2)
        if self.temp:
            await asyncio.to_thread(self.temp.cleanup)
        self.temp = self.process = None
