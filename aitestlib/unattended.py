"""按会话选择可见或无头 Chrome。复用已有浏览器时只管理本次创建的标签页。"""
import asyncio
import os
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

from . import browser
from .cdp import CDPUnavailable, list_targets, new_target, page_targets
from .cli_session import _connect, PROFILE, HEADLESS_PROFILE, HOME
from .discovery import chromium_ports, loopback_endpoint
from .web_semantics import http_origin


HEADLESS_ARGS = ('--headless=new', '--window-size=1440,960', '--disable-background-timer-throttling',
                 '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding')
HEADED_ARGS = ('--new-window', *HEADLESS_ARGS[2:])


def open_options(args, chrome):
    if args.keys()-{'url','headless'} or not args:
        raise ValueError('browser_open 只接受 url 和可选的 headless 布尔值')
    headless = args.get('headless',chrome.headless if chrome else False)
    if type(headless) is not bool:
        raise ValueError('headless 需要 true 或 false')
    url = args.get('url',chrome.url if chrome else None)
    if not url:
        raise ValueError('首次打开需要用户提供的 url')
    return url,headless


def close_tab(endpoint, target_id):
    try:
        with urlopen(f'{endpoint}/json/close/{target_id}',timeout=2):
            pass
    except OSError:
        pass  # 标签页或浏览器已被用户关闭


class ManagedChrome:
    def __init__(self, url, *, acceptance=None, headless=False, persistent=True):
        if type(headless) is not bool:
            raise ValueError('headless 需要布尔值')
        self.headless = headless
        self.persistent = persistent
        self.reused = False
        self.acceptance = acceptance
        self.origin = http_origin(url)
        if not self.origin:
            raise ValueError('--auto-start-url 需要不含凭据的 HTTP(S) 地址')
        self.url = url
        self.temp = self.process = self.endpoint = self.target_id = None

    def display(self):
        return {'headless':self.headless, 'profile_kind':'persistent' if self.persistent else 'temporary',
                'reused_browser':self.reused}

    async def restart_if_exited(self):
        if self.process is None or self.process.poll() is None:
            return False
        await self.close()
        self.endpoint = self.target_id = None
        return True

    async def new_tab(self, endpoint):
        page = await asyncio.to_thread(new_target,endpoint)
        if not page.get('id') or urlsplit(page.get('webSocketDebuggerUrl','')).hostname != '127.0.0.1':
            raise RuntimeError('新建标签页的调试端点不符')
        return page['id']

    async def switch_site(self, url, *, acceptance=None):
        """先新建空白页再释放旧测试页，避免关掉最后一个标签导致 Chrome 退出。"""
        origin = http_origin(url)
        if not origin or (acceptance and acceptance.origin != origin):
            raise ValueError('目标地址与验收站点不一致')
        if not self.endpoint or (self.process and self.process.poll() is not None):
            raise RuntimeError('浏览器已断开，请重新接管')
        previous = self.target_id
        self.target_id = await self.new_tab(self.endpoint)
        self.origin, self.url, self.acceptance = origin, url, acceptance
        self.reused = True
        if previous:
            await asyncio.to_thread(close_tab,self.endpoint,previous)

    async def start(self):
        if self.persistent:
            selected = HEADLESS_PROFILE if self.headless else PROFILE
            profile = str(Path(os.path.expandvars(selected)).expanduser().resolve())
            selector = 'headless_profile' if self.headless else 'headed_profile'
            ports = await asyncio.to_thread(chromium_ports,**{selector:profile})
            if len(ports)>1:
                raise RuntimeError('该 profile 有多个调试端点，未接管')
            if ports:
                endpoint = loopback_endpoint(ports[0])
                self.target_id = await self.new_tab(endpoint)
                self.endpoint, self.reused = endpoint, True
                return
            await asyncio.to_thread(browser.prepare_profile,profile)
            log = browser.new_log_path(HOME)
        else:
            self.temp = tempfile.TemporaryDirectory(prefix='aitest-chrome-')
            profile = self.temp.name
            log = os.path.join(profile, 'chrome.log')
        exe = browser.find_browser()
        if not exe:
            raise RuntimeError(browser.NOT_FOUND_HINT)
        marker = browser.active_port_stamp(profile)
        cmd = browser.build_command(exe, 0, profile, 'about:blank',HEADLESS_ARGS if self.headless else HEADED_ARGS)
        self.process = browser.launch(cmd, log)
        self.endpoint = await asyncio.to_thread(browser.wait_active_endpoint,profile,marker,
                                                time.monotonic()+7,self.process,log)

    async def open(self):
        if not self.endpoint:
            try:
                await self.start()
            except BaseException:
                await self.close()
                raise
        if self.process and self.process.poll() is not None:
            raise RuntimeError('托管浏览器已退出，请用 browser_reconnect 重新接管并核对身份')
        pages = await asyncio.to_thread(list_targets, self.endpoint, timeout=1)
        blank = [p for p in pages if p.get('type')=='page' and p.get('url')=='about:blank'
                 and p.get('webSocketDebuggerUrl') and (not self.target_id or p.get('id') == self.target_id)]
        choices = blank if blank else [p for p in page_targets(pages)
                    if http_origin(p['url']) == self.origin and (not self.target_id or p.get('id') == self.target_id)]
        if len(choices) != 1:
            raise CDPUnavailable('未找到唯一的托管目标页，请核对启动地址和重定向站点')
        self.target_id = choices[0]['id']
        eng = await _connect(self.endpoint, choices[0])
        try:
            eng.acceptance = self.acceptance
            if not self.headless:
                await eng.conn.call('Page.bringToFront',timeout=3)
            if choices[0]['url']=='about:blank':
                return await self.navigate(eng,self.url)
            return await self.ready(eng)
        except BaseException:
            await eng.close()
            raise

    async def navigate(self, eng, url):
        if http_origin(url) != self.origin or eng.acceptance is not self.acceptance:
            raise ValueError('只允许在当前会话的同源页面导航')
        navigation = await eng.conn.call('Page.navigate', {'url':url}, timeout=15)
        if navigation.get('errorText') or navigation.get('isDownload'):
            raise RuntimeError('目标页面加载失败，请核对站点及跨站跳转')
        await self.ready(eng,navigation.get('loaderId'))
        self.url = url
        eng.target = {**eng.target,'url':url}
        return eng

    async def ready(self, eng, loader=None):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            try:
                if loader:
                    tree = await eng.conn.call('Page.getFrameTree',timeout=2)
                    if tree['frameTree']['frame'].get('loaderId') != loader:
                        await eng.wait_change(.1)
                        continue
                origin = await eng.ev("document.readyState !== 'loading' && location.origin")
                if origin == self.origin:
                    await eng.live_sync()
                    if eng.live.state.get('origin') == self.origin:
                        return eng
            except RuntimeError:
                pass  # 初始空白文档的执行上下文在跳转时失效
            await eng.wait_change(.1)
        raise CDPUnavailable('托管页面尚未加载到配置的站点')

    async def close(self):
        if self.persistent and self.endpoint and self.target_id:
            # 保留外部 Chrome 以及用户后来打开的其他标签页。
            keep_browser = self.process is None
            if not keep_browser:
                try:
                    pages = await asyncio.to_thread(list_targets,self.endpoint,timeout=1)
                    keep_browser = any(p['type']=='page' and p.get('id')!=self.target_id for p in pages)
                except RuntimeError:
                    keep_browser = True
            if keep_browser:
                await asyncio.to_thread(close_tab,self.endpoint,self.target_id)
                self.process = None
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                await asyncio.to_thread(self.process.wait, timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                await asyncio.to_thread(self.process.wait, timeout=2)
        if self.temp:
            await asyncio.to_thread(self.temp.cleanup)
        self.temp = self.process = self.endpoint = self.target_id = None
        self.reused = False
