"""CDP 网络、路由和页面变化只唤醒等待者，断言始终重新检查证据。"""

import asyncio
import time


WATCH = r"""(() => {
  if (window.__aitWatch || !window.__aitWake) return;
  let pending = false;
  const wake = () => {
    if (pending) return;
    pending = true;
    setTimeout(() => { pending = false; window.__aitWake?.(''); }, 16);
  };
  const observer = new MutationObserver(wake);
  observer.observe(document, {subtree:true,childList:true,characterData:true,attributes:true,
    attributeFilter:['aria-busy','aria-expanded','disabled','hidden','class','aria-checked']});
  const events = ['hashchange','popstate','input','change','transitionend','animationend'];
  events.forEach(key => addEventListener(key, wake, true));
  window.__aitWatch = () => {
    observer.disconnect();
    events.forEach(key => removeEventListener(key, wake, true));
    delete window.__aitWatch;
  };
})()"""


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
