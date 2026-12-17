"""连接内的语义事件和最近状态。浏览器推送变化，读取游标不会消耗其他订阅者的事件。"""
import asyncio
from collections import deque
import json
import time
from urllib.parse import urlsplit
from uuid import uuid4

from .web_semantics import is_api_request


WATCH = r"""(() => {
  if (window !== top || window.__aitWatch || !window.__aitWake) return;
  const errors = '.ant-form-item-explain-error,.el-form-item__error,.ant-message-error,.el-message--error,.ant-notification-notice-error,[aria-invalid=true]';
  const notices = '[role=alert],[role=status],[aria-live=polite],.toast,.ant-message-notice-content,.ant-notification-notice,.el-notification,.el-message';
  const layers = 'dialog[open],[role=dialog],[role=alertdialog],.ant-drawer-open,.ant-modal-wrap,.el-drawer,.el-dialog,.el-overlay-dialog';
  const visible = e => !e.closest('[hidden],[aria-hidden=true]') && e.getClientRects().length && getComputedStyle(e).visibility === 'visible';
  const text = e => (e?.textContent || '').trim().replace(/\s+/g,' ').slice(0,160);
  const label = e => (e.getAttribute('aria-label') || e.placeholder || text(e.labels?.[0]) || e.name || e.tagName).slice(0,64);
  const pick = (root, selector, limit, map) => {
    const out = [];
    for (const e of root.querySelectorAll(selector)) {
      if (visible(e)) {
        const value = map(e);
        if (value) out.push(value);
      }
      if (out.length >= limit) break;
    }
    return out;
  };
  const problem = e => e.matches('[aria-invalid=true]') ? label(e) : text(e);
  let timer, previous = '', pending = [], dropped = false, edited = new Set(), revision = 0;
  const ids = new WeakMap();
  let nextId = 0;
  const layerId = el => {
    if (!ids.has(el)) ids.set(el, ++nextId);
    return ids.get(el);
  };
  const read = () => {
    const stack = Array.from(document.querySelectorAll(layers)).filter(visible);
    const layer = stack[stack.length-1];
    const root = layer || document;
    const title = layer && (layer.getAttribute('aria-label') || text(document.getElementById(layer.getAttribute('aria-labelledby')))
      || text(layer.querySelector('.ant-drawer-title,.ant-modal-title,.el-drawer__title,.el-dialog__title,[role=heading],h1,h2,h3')));
    return {
      origin: location.origin, route: (location.pathname + (location.hash.startsWith('#/') ? location.hash.split('?')[0] : '')).slice(0,256),
      url: location.href.slice(0,512), title: (document.title || '').slice(0,200),
      layer: (title || '').slice(0,100), layer_open: !!layer, layer_stack: stack.map(layerId),
      busy: !!pick(document,'[aria-busy=true],.ant-spin-spinning,.el-loading-mask',1,()=>true).length,
      errors: pick(document,errors,4,problem), notices: pick(document,notices,4,text),
      fields: pick(root,'input:not([type=hidden]),textarea,select,[role=combobox]',24,label),
      buttons: pick(root,'button,[role=button]',24,e => ({name:(text(e)||label(e)).slice(0,64),disabled:e.matches(':disabled,[aria-disabled=true]')}))
    };
  };
  const flush = (sync = false) => {
    clearTimeout(timer); timer = null;
    const state = read(), key = JSON.stringify(state);
    const payload = {signals:pending, dropped, edited:[...edited], revision};
    edited.clear();
    if (sync || previous !== key) payload.state = state;
    previous = key; pending = []; dropped = false;
    if (sync) return JSON.stringify(payload);
    window.__aitWake?.(JSON.stringify(payload));
  };
  const wake = () => { if (!timer) timer = setTimeout(flush,48); };
  const edit = event => {
    const e = event.target;
    if (e?.matches?.('input,textarea,select,[contenteditable=true]') && edited.size < 16) edited.add(label(e));
    wake();
  };
  // 同一帧内新增又移除的提示不会出现在下一次状态快照中。
  const remember = e => {
    if (!e || (e.isConnected && !visible(e))) return;
    const error = e.matches(errors) || !!e.querySelector(errors), value = error ? problem(e) : text(e);
    if (!value || pending.some(item => item.text === value && item.error === error)) return;
    if (pending.length < 16) pending.push({text:value,error}); else dropped = true;
  };
  const selector = errors + ',' + notices;
  const observer = new MutationObserver(records => {
    revision += records.length;
    for (const r of records) {
      const el = r.target.nodeType === 1 ? r.target : r.target.parentElement;
      remember(el?.closest(selector));
      for (const node of r.addedNodes) if (node.nodeType === 1) {
        if (node.matches(selector)) remember(node);
        else if (node.childElementCount) node.querySelectorAll(selector).forEach(remember);
      }
    }
    wake();
  });
  observer.observe(document,{subtree:true,childList:true,characterData:true,attributes:true,
    attributeFilter:['aria-busy','aria-expanded','disabled','hidden','class','aria-checked','aria-invalid','aria-hidden','open','style','role']});
  const events = ['hashchange','popstate','transitionend','animationend','pageshow','resize'];
  for (const name of ['input','change']) addEventListener(name, edit, true);
  events.forEach(key => addEventListener(key, wake, true));
  window.navigation?.addEventListener('currententrychange', wake);
  window.__aitWatch = () => {
    clearTimeout(timer); observer.disconnect();
    for (const name of ['input','change']) removeEventListener(name, edit, true);
    events.forEach(key => removeEventListener(key, wake, true));
    window.navigation?.removeEventListener('currententrychange', wake);
    delete window.__aitWatch;
  };
  window.__aitWatch.flush = () => flush(true);
  wake();
})()"""


class Live:
    def __init__(self):
        self.session = uuid4().hex[:12]
        self.seq = 0
        self.revision = 0
        self.epoch = 0
        self.history = deque(maxlen=256)
        self.state = {}
        self.changed = asyncio.Event()
        self.visual = None
        self.activity = asyncio.Event()

    def wake(self):
        self.activity.set()
        self.activity = asyncio.Event()

    @property
    def cursor(self):
        return f'{self.session}:{self.seq}'

    def emit(self, kind, **data):
        if kind in ('visual_change', 'visual_error'):
            self.visual = {'kind': kind, **data}
            self.wake()
            return
        self.seq += 1
        self.history.append({'id': self.seq, 'ts': round(time.time(), 3), 'kind': kind, **data})
        self.changed.set()
        self.changed = asyncio.Event()
        self.wake()

    def update(self, state):
        changes = {k: v for k, v in state.items() if self.state.get(k) != v}
        if changes:
            self.state = state
            self.emit('state', changes=changes)

    def receive(self, payload):
        if not isinstance(payload, str) or len(payload) > 32768:
            return
        data = json.loads(payload)
        if not isinstance(data, dict):
            return
        if type(data.get('revision')) is int:
            self.revision = max(self.revision, data['revision'])
        if data.get('dropped'):
            self.emit('overflow')
        if data.get('edited'):
            self.emit('input', fields=data['edited'][:16])
        for item in data.get('signals', [])[:16]:
            self.emit('validation_error' if item.get('error') else 'notice', text=str(item['text'])[:160])
        if isinstance(data.get('state'), dict):
            self.update(data['state'])

    def network(self, rec, *, done=False):
        if not is_api_request(rec):
            return
        kind = 'request'
        if done:
            kind = 'network_error' if rec.get('network_error') or (rec.get('status') or 0) >= 400 else 'response'
        self.emit(kind, method=rec['method'], path=urlsplit(rec['url']).path[:200], status=rec['status'],
                  id_ref=rec['id'], transport_error=bool(rec.get('network_error')))

    def after(self, seq):
        return [e for e in self.history if e['id'] > seq]

    async def read(self, since=None, wait_ms=0, *, visual_since=None):
        result = await self._read(since, wait_ms, visual_since)
        if self.visual and self.visual is not visual_since:
            result['visual'] = self.visual
        return result

    async def _read(self, since, wait_ms, visual_since):
        if type(wait_ms) is not int or not 0 <= wait_ms <= 8000:
            raise ValueError('wait_ms 需要 0–8000 的整数')
        seq = None
        if since is not None:
            if not isinstance(since, str) or not since.partition(':')[2].isdigit():
                raise ValueError('since 需要 live_state 返回的 cursor')
            session, _, number = since.partition(':')
            if session == self.session:
                seq = int(number)
        if seq == self.seq and wait_ms and (visual_since is None or not self.visual or self.visual is visual_since):
            try:
                signal = self.changed if visual_since is None else self.activity
                await asyncio.wait_for(signal.wait(), wait_ms / 1000)
            except asyncio.TimeoutError:
                pass
        if seq is None or not self.seq - len(self.history) <= seq <= self.seq:
            return {'cursor': self.cursor, 'state': self.state, 'reset': since is not None}
        events = self.after(seq)[:40]
        last = events[-1]['id'] if events else seq
        return {'cursor': f'{self.session}:{last}', 'events': events, 'more': last < self.seq}
