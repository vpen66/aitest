"""CDP 网络、路由和页面变化只唤醒等待者，断言始终重新检查证据。"""

import asyncio
import time


class Events:
    def __init__(self):
        self.changed = asyncio.Event()
        self.network_at = 0.0
        self.dom_at = 0.0

    def notify(self, *, network=False):
        if network:
            self.network_at = time.monotonic()
        else:
            self.dom_at = time.monotonic()
        self.changed.set()

    async def wait(self, seconds):
        try:
            await asyncio.wait_for(self.changed.wait(), seconds)
        except asyncio.TimeoutError:
            pass
        self.changed.clear()
