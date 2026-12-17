"""可选的 Chrome 画面流。保留一张关键帧，不写磁盘，不向模型主动发送图片。"""
import asyncio
import base64
import json
from io import BytesIO


REGION = r'''(() => {
  const A = window.__ait;
  if (!A || !innerWidth || !innerHeight) return null;
  const layer = A.layer();
  const visible = (root, selector) => [...root.querySelectorAll(selector)].filter(e => A.rendered(e)).pop();
  const popup = visible(document, '[role=listbox],.ant-select-dropdown,.el-select-dropdown,.ant-popconfirm');
  const error = visible(layer || document, '.ant-form-item-explain-error,.el-form-item__error,[aria-invalid=true],.el-message--error,.ant-message-error');
  const panel = layer && (visible(layer, '.ant-drawer-content-wrapper,.ant-modal-content,.el-dialog,.el-drawer') || layer);
  const el = popup || error?.closest('.ant-form-item,.el-form-item,.form-group') || error || panel;
  if (!el) return {reason:'no_target'};
  if (A.animating(el)) return {reason:'animating'};
  const r = el.getBoundingClientRect();
  const x = Math.max(0,r.left-16), y = Math.max(0,r.top-16);
  const right = Math.min(innerWidth,r.right+16), bottom = Math.min(innerHeight,r.bottom+16);
  if (right-x < 30 || bottom-y < 24) return {reason:'outside_viewport'};
  if (!el.contains(document.elementFromPoint((x+right)/2,(y+bottom)/2))) return {reason:'obscured'};
  return {kind:popup?'options':error?'validation':'layer', box:[x/innerWidth,y/innerHeight,right/innerWidth,bottom/innerHeight]};
})()'''


def difference(previous, data):
    from PIL import Image, ImageChops

    with Image.open(BytesIO(base64.b64decode(data))) as image:
        thumb = image.convert('RGB').resize((96, 64))
        box = (0, 0, *image.size)
        if previous and previous[0] == image.size:
            diff = ImageChops.difference(previous[1], thumb).convert('L')
            area = diff.point(lambda x: 255 if x > 12 else 0).getbbox()
            if not area:
                return previous, None
            left, top, right, bottom = area
            box = (max(0, left * image.width // 96 - 16), max(0, top * image.height // 64 - 16),
                   min(image.width, right * image.width // 96 + 16), min(image.height, bottom * image.height // 64 + 16))
        return (image.size, thumb), box


class Vision:
    def __init__(self, live):
        self.live = live
        self.active = False
        self.previous = self.frame = self.box = None
        self.task = None
        self.pending = None
        self.acks = []
        self.count = 0
        self.available = asyncio.Event()
        self.last_seen = None
        self.unseen_box = None
        self.last_region = None

    async def start(self, conn):
        if self.active:
            return
        self.available = asyncio.Event()
        self.active = True
        try:
            await conn.call('Page.startScreencast', {'format': 'jpeg', 'quality': 75, 'maxWidth': 1280,
                                                     'maxHeight': 960}, timeout=3)
        except BaseException:
            self.active = False
            self.available.set()
            raise

    async def stop(self, conn):
        if not self.active:
            return
        self.active = False
        self.available.set()
        self.live.visual = None
        self.last_region = None
        self.last_seen = self.unseen_box = None
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.previous = self.frame = self.box = self.pending = None
        self.acks.clear()
        await conn.call('Page.stopScreencast', timeout=2)

    def push(self, conn, params):
        if not self.active:
            return
        # 在处理完最新帧后再确认，利用 CDP 背压限制待处理画面。
        self.pending = params
        self.acks.append(params['sessionId'])
        if not self.task or self.task.done():
            self.task = asyncio.create_task(self._consume(conn))

    async def _consume(self, conn):
        while self.active and self.pending:
            current, self.pending = self.pending, None
            acks, self.acks = self.acks, []
            try:
                data = current['data']
                old = self.previous
                self.previous, box = await asyncio.to_thread(difference, old, data)
                if box:
                    self.frame, self.box = data, box
                    # 合并两次取图之间的变化，避免只看到动画的最后一小块。
                    if self.unseen_box and old and old[0] == self.previous[0]:
                        x, y, r, b = self.unseen_box
                        self.unseen_box = min(x, box[0]), min(y, box[1]), max(r, box[2]), max(b, box[3])
                    else:
                        self.unseen_box = box
                    self.count += 1
                    self.available.set()
                    self.live.emit('visual_change', frame=self.count, box=self.unseen_box, size=self.previous[0])
            except Exception as exc:
                self.live.emit('visual_error', detail=str(exc)[:160])
            try:
                for session in acks:
                    await conn.call('Page.screencastFrameAck', {'sessionId': session}, timeout=2)
            except (OSError, RuntimeError) as exc:
                self.live.emit('visual_error', detail=str(exc)[:160])
                return

    async def focus(self, engine, selector, scale=2, wait_ms=500, index=None):
        if not isinstance(selector,str) or not selector.strip() or len(selector)>300 or type(scale) is not int or not 1<=scale<=4:
            raise ValueError('selector 需要 1–300 字符，scale 需要 1–4 整数')
        # 对当前视口直接取局部图，避免用过期帧坐标或失败后回传整页。
        if type(wait_ms) is not int or not 0<=wait_ms<=8000 or (index is not None and (type(index) is not int or index<0)):
            raise ValueError('wait_ms 需要 0–8000，index 从 0 开始')
        expr = r'''((selector,index) => {
          const boxes = [...document.querySelectorAll(selector)].filter(e => {
            const r=e.getBoundingClientRect();
            return r.width && r.height && getComputedStyle(e).visibility==='visible' &&
              e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
          });
          if(!boxes.length) return null;
          if((boxes.length!==1 && index==null) || index>=boxes.length) return {
            reason:'choose_element',count:boxes.length,candidates:boxes.slice(0,12).map((el,index)=>{
              const {x,y,width,height}=el.getBoundingClientRect();
              return {index,tag:el.localName,x,y,width,height};
            })};
          const {x,y,width,height}=boxes[index??0].getBoundingClientRect();
          if(x<0||y<0||x+width>innerWidth||y+height>innerHeight) return null;
          return {x:x+scrollX,y:y+scrollY,width,height};
        })(''' + json.dumps(selector) + ',' + json.dumps(index) + ')'
        deadline = asyncio.get_running_loop().time()+wait_ms/1000
        while True:
            clip = await engine.ev(expr)
            left = deadline-asyncio.get_running_loop().time()
            if clip or left<=0:
                break
            await engine.wait_change(min(.1,left))
        if clip and clip.get('reason'):
            return clip
        if not clip or max(clip['width'],clip['height'])*scale>2048:
            raise ValueError('目标需要唯一、完整可见，放大后长边不超过 2048 像素')
        result = await engine.conn.call('Page.captureScreenshot', {'format':'jpeg','quality':90,
                                         'clip':{**clip,'scale':scale},'captureBeyondViewport':False},timeout=3)
        self.last_region = {'source':'selector','crop_source':'selector','mode':'region',
                            'reason':'focused','semantic_reason':'selected','clip':clip,'scale':scale,
                            'original_size':[round(clip['width']),round(clip['height'])],
                            'returned_size':[round(clip['width']*scale),round(clip['height']*scale)],
                            'candidate_index':index,'bytes':len(result['data'])}
        return result['data']

    async def read(self, crop=None, wait_ms=2000, mode=None, *, region=None, scale=1):
        if mode is not None:
            if crop is not None or mode not in ('auto', 'full', 'region'):
                raise ValueError('mode 支持 auto、full、region，不能与旧参数 crop 同传')
            crop = {'auto': None, 'full': False, 'region': True}[mode]
        if crop is not None and type(crop) is not bool:
            raise ValueError('crop 需要布尔值')
        if type(wait_ms) is not int or not 0 <= wait_ms <= 8000:
            raise ValueError('wait_ms 需要 0–8000 的整数')
        if type(scale) is not int or not 1 <= scale <= 4:
            raise ValueError('scale 需要 1–4 的整数')
        if not self.active:
            raise ValueError('请先用 live_state 的 vision=stream 开启画面流')
        available = self.available
        if not self.frame and wait_ms:
            try:
                await asyncio.wait_for(available.wait(), wait_ms / 1000)
            except asyncio.TimeoutError:
                raise ValueError(f'等待首帧超过 {wait_ms}ms，请检查页面可见性或稍后重试') from None
        if not self.active or available is not self.available:
            raise ValueError('画面流已关闭或重启')
        if not self.frame:
            raise ValueError('首帧尚未到达')
        auto = crop is None
        if auto and self.last_seen == self.count:
            return None, False, len(self.frame)
        box = self.box if crop is True else self.unseen_box or self.box
        width, height = self.previous[0]
        source = 'pixels'
        region_reason = (region or {}).get('reason', 'no_target')
        if auto and region and 'box' in region and self.last_seen is not None:
            x, y, r, b = region['box']
            if 0 <= x < r <= 1 and 0 <= y < b <= 1 and (r-x)*(b-y) < .75:
                box = round(x*width), round(y*height), round(r*width), round(b*height)
                source = region['kind']
                region_reason = 'selected'
            else:
                region_reason = 'region_too_large'
        area = (box[2] - box[0]) * (box[3] - box[1])
        if crop is None:
            crop = self.last_seen is not None and area < width * height * .75
        crop = crop and area < width * height
        reason = ('first_frame' if auto and self.last_seen is None else 'requested_full' if not auto and not crop
                  else 'cropped' if crop else 'change_too_large')
        data = self.image(crop, box, scale=scale)
        if auto and crop and len(data) >= len(self.frame):
            data, crop = self.frame, False
            reason = 'no_byte_savings'
        self.last_seen = self.count
        if not crop:
            returned = [width * scale, height * scale]
        else:
            returned = [(box[2] - box[0]) * scale, (box[3] - box[1]) * scale]
        self.last_region = {'frame': self.count, 'size': [width, height],
                            'source': source if crop else 'full',
                            'crop_source': ('semantic_target' if source in ('popup', 'error', 'panel') else source) if crop else 'full',
                            'mode': mode or 'auto', 'reason':reason, 'semantic_reason':region_reason,
                            'original_size':[width, height], 'returned_size':returned, 'scale':scale,
                            'candidate_index':None, 'bytes':len(data),
                            'box': list(box) if crop else [0, 0, width, height],
                            'layer': self.live.state.get('layer', ''), 'route': self.live.state.get('route', '')}
        self.unseen_box = None
        return data, crop, len(self.frame)

    def image(self, crop=False, box=None, scale=1):
        if not self.frame:
            raise ValueError('没有关键帧，请开启画面流并等待 visual_change')
        if not crop and scale == 1:
            return self.frame
        from PIL import Image
        out = BytesIO()
        with Image.open(BytesIO(base64.b64decode(self.frame))) as image:
            if crop:
                image = image.crop(box or self.box)
            if scale != 1:
                image = image.resize((image.width * scale, image.height * scale))
            image.save(out, format='JPEG', quality=80)
        return base64.b64encode(out.getvalue()).decode('ascii')
