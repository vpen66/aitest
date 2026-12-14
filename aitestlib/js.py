"""注入页面的助手：优先按 ARIA/role + 可访问名定位，antd 作为适配器兜底。

设计原则：
1. 先通用（role / aria-label / label[for]），再框架（antd 的 .ant-* 类）。
2. 所有比较去掉空白，避免「保 存」「取 消」这类自动插空格。
3. 返回的结构可直接给模型读，不做像素猜测。
"""

from .js_views import VIEW_JS

PAGE_JS = r"""
(() => {
  window.__ait = {
    norm(s){ return (s || '').replace(/\s+/g, ''); },
    // 宽或高为 0 的元素点不动（rc-select 的隐藏无障碍列表就是这种）
    vis(e){
      if (!e) return false;
      const r = e.getBoundingClientRect();
      return r.width > 2 && r.height > 2;
    },
    txt(e){ return (e && (e.innerText || e.textContent) || '').replace(/\s+/g, ' ').trim(); },

    /** 报错用：给元素一个短描述（tag + 类名），说清楚"被谁挡住" */
    describe(e){
      if (!e) return 'null';
      const cls = String(e.className || '').trim().split(/\s+/).slice(0, 2).join('.');
      return e.tagName.toLowerCase() + (cls ? '.' + cls : '');
    },

    route(){
      // Preserve the replayable shorthand for hash routers and include search otherwise.
      return location.hash.startsWith('#/') && !location.search
        ? location.hash : location.pathname + location.search + location.hash;
    },

    query(root, selector){
      if (!root) return [];
      const found = [...root.querySelectorAll(selector)];
      for (const node of root.querySelectorAll('*')) {
        if (node.shadowRoot) found.push(...this.query(node.shadowRoot, selector));
        if (node.matches('iframe, frame') && node.contentDocument) {
          found.push(...this.query(node.contentDocument, selector));
        }
      }
      return found;
    },

    context(path){
      let root = document;
      for (const selector of path) {
        const nodes = [...root.querySelectorAll(selector)];
        if (nodes.length !== 1) return null;
        const node = nodes[0];
        root = node.matches('iframe, frame') ? node.contentDocument : (node.shadowRoot || node);
        if (!root) return null;
      }
      return root;
    },

    submitNames(){
      const root = this.layer() || document;
      return this.query(root, 'button, input[type=submit]').filter(el => el.type === 'submit' && el.form
        && this.rendered(el) && !this.closest(el, ':disabled, [aria-disabled=true], [inert]'))
        .map(el => this.acc(el));
    },

    parent(el){
      return el.parentElement || el.getRootNode().host || el.ownerDocument.defaultView?.frameElement;
    },

    closest(el, selector){
      for (let node = el; node; node = this.parent(node)) {
        if (node.matches(selector)) return node;
      }
      return null;
    },

    within(node, ancestor){
      for (; node; node = this.parent(node)) if (node === ancestor) return true;
      return false;
    },

    refs(el, attribute){
      const root = el.getRootNode();
      return (el.getAttribute(attribute) || '').split(/\s+/).filter(Boolean)
        .map(id => root.getElementById?.(id)).filter(Boolean);
    },

    acc(e){
      if (!e?.getAttribute) return '';
      const labelled = this.refs(e, 'aria-labelledby').map(node => this.txt(node)).filter(Boolean).join(' ');
      if (labelled) return labelled;
      const explicit = e.getAttribute('aria-label')?.trim();
      if (explicit) return explicit;
      const labels = [...(e.labels || [])].map(node => {
        const copy = node.cloneNode(true);
        for (const control of copy.querySelectorAll('input, select, textarea, button, [role=combobox]')) control.remove();
        return this.txt(copy);
      }).filter(Boolean).join(' ');
      if (labels) return labels;
      if (e.matches('input[type=submit], input[type=button], input[type=reset]')) return e.value;
      if (e.matches('input:not([type=image]), select, textarea')) return e.title || '';
      return this.txt(e) || e.getAttribute('alt') || e.title || '';
    },

    actionRole(el){
      for (const role of ['tab', 'menuitem', 'button', 'link']) {
        if (el.matches(this.ROLES[role])) return role;
      }
      return '';
    },

    ROLES: {
      button:   'button, [role=button], input[type=button], input[type=submit]',
      link:     'a, [role=link]',   // 无 href 的 <a> 也是常见"链接按钮"（SPA、CDX 组件）
      tab:      '[role=tab], .ant-tabs-tab',
      menuitem: '[role=menuitem], .ant-menu-item, .ant-dropdown-menu-item',
      option:   '[role=option], .ant-select-item-option, .el-select-dropdown__item',
      combobox: '[role=combobox], .ant-select, .el-select, select',
      textbox:  'input:not([type=checkbox]):not([type=radio]):not([type=hidden]), textarea, [role=textbox]',
      checkbox: 'input[type=checkbox], [role=checkbox]',
      radio:    'input[type=radio], [role=radio], .ant-radio-wrapper',
      row:      'tr, [role=row], .ant-table-row',
      switch:   '.ant-switch, [role=switch]'
    },

    cands(role){
      const sel = this.ROLES[role];
      if (!sel) return Array.from(document.querySelectorAll('*'));
      return Array.from(document.querySelectorAll(sel));
    },

    /** 顶层打开的抽屉/弹窗；没有就返回 null */
    layer(){
      const list = Array.from(this.query(document,
        'dialog[open], [role=dialog]:not(dialog), [role=alertdialog]:not(dialog), .ant-drawer-open, .ant-modal-wrap, .el-drawer, .el-dialog, .el-overlay-dialog'))
        .filter(e => this.rendered(e));
      return list.length ? list[list.length - 1] : null;
    },

    layerTitle(scope){
      const s = scope || this.layer();
      if (!s) return '';
      const t = s.querySelector('.ant-drawer-title, .ant-modal-title, .el-drawer__title, .el-dialog__title, [role=heading], h1, h2, h3');
      return this.refs(s, 'aria-labelledby').map(e => this.txt(e)).join(' ')
        || s.getAttribute('aria-label') || this.txt(t);
    },

    /** 在 scope 内按文本 + 可选 role 找元素；scope 可为 'layer' 或元素 */
    find(text, opts){
      opts = opts || {};
      const t = this.norm(text);
      let root = document;
      if ('root' in opts) root = opts.root;
      else if (opts.scope === 'auto') root = this.layer() || document;
      else if (opts.scope === 'layer') root = this.layer();
      if (!root) return opts.all ? [] : null;

      const selector = opts.role ? (this.ROLES[opts.role] || opts.role)
        : opts.selector || [...Object.values(this.ROLES), 'a', 'label, span, li, td, div'].join(',');
      const layer = ['page', 'layer'].includes(opts.scope) ? this.layer() : null;
      const pool = this.query(root, selector).filter(e => this.rendered(e)
        && (opts.scope !== 'page' || !this.within(e, layer)) && (!opts.selector || e.matches(opts.selector))
        && (opts.scope !== 'layer' || this.within(e, layer)));

      const hits = pool.filter(e => {
        const name = this.norm(this.acc(e));
        const body = opts.strict ? name : this.norm(this.txt(e));
        return opts.exact === false ? (name.includes(t) || body.includes(t)) : (name === t || body === t);
      });
      if (opts.all) {
        const interactiveHits = hits.filter(e => this.actionRole(e) || e.matches('input, [role=switch]'));
        const chosen = opts.role || opts.selector || !interactiveHits.length ? hits : interactiveHits;
        return chosen.filter(el => interactiveHits.includes(el)
          || !chosen.some(child => child !== el && this.within(child, el)));
      }
      if (!hits.length) return null;
      // 优先真正的可交互元素：容器 div 的文本常常和按钮一模一样（如表格底部操作区）
      const interactive = (e) => {
        const tag = e.tagName.toLowerCase();
        const role = (e.getAttribute && e.getAttribute('role')) || '';
        return tag === 'button' || tag === 'a' || tag === 'input' || tag === 'li'
          || ['button', 'tab', 'option', 'menuitem', 'switch'].includes(role)
          || (e.classList && e.classList.contains('ant-switch'));
      };
      hits.sort((a, b) => (interactive(b) - interactive(a)) || (this.txt(a).length - this.txt(b).length));
      return hits[0];
    },

    /** 命中元素可能是包装层，往上/往下找真正可点的那个 */
    clickTarget(el){
      if (!el) return el;
      const opt = el.closest('.ant-select-item-option, .ant-select-item');
      if (opt) return opt;
      return el;
    },

    animating(el){
      for (let parent = el; parent && parent !== document.body; parent = parent.parentElement) {
        if ([...parent.classList].some(cls => /-(enter|appear|leave)(?:-active|-prepare|-start)?$/.test(cls))) return true;
        if (parent.getAnimations?.().some(animation => animation.playState === 'running'
            && Number.isFinite(animation.effect?.getComputedTiming().endTime)
            && (parent !== el || animation.effect.getKeyframes().some(frame => 'transform' in frame)))) return true;
      }
      return false;
    },

    /** 点在元素中心（真实鼠标事件由调用方派发，这里只给坐标） */
    rect(el){
      el = this.clickTarget(el);
      el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
      const r = el.getBoundingClientRect();
      let x = r.left + r.width / 2, y = r.top + r.height / 2;
      let w = r.width, h = r.height;
      for (let win = el.ownerDocument.defaultView; win.frameElement; ) {
        const frame = win.frameElement;
        const box = frame.getBoundingClientRect();
        const sx = box.width / (frame.offsetWidth || box.width);
        const sy = box.height / (frame.offsetHeight || box.height);
        x = box.left + (x + frame.clientLeft) * sx;
        y = box.top + (y + frame.clientTop) * sy;
        w *= sx;
        h *= sy;
        win = frame.ownerDocument.defaultView;
      }
      return {x, y, w, h};
    },

    hit(x, y, root = document){
      const el = root.elementFromPoint(x, y);
      if (!el) return null;
      const shadowHit = el.shadowRoot?.elementFromPoint(x, y);
      if (shadowHit && shadowHit !== el && shadowHit.getRootNode() === el.shadowRoot) {
        return this.hit(x, y, el.shadowRoot) || shadowHit;
      }
      if (el.matches('iframe, frame') && el.contentDocument) {
        const r = el.getBoundingClientRect();
        const localX = (x - r.left) * el.offsetWidth / r.width - el.clientLeft;
        const localY = (y - r.top) * el.offsetHeight / r.height - el.clientTop;
        return this.hit(localX, localY, el.contentDocument) || el;
      }
      return el;
    },

    row(text, scope){
      const root = scope || document;
      const rows = Array.from(root.querySelectorAll('tr, [role=row], .ant-table-row')).filter(e => this.vis(e));
      return rows.find(r => this.txt(r).includes(text)) || null;
    },

    fieldSelector: 'input:not([type=hidden]):not([type=button]):not([type=submit]):not([type=reset]):not([type=image]), textarea, select, [role=combobox]',

    /** 结合组件适配和实时可访问名称定位字段。 */
    field(label, spec = {}){
      const L = this.norm(label).replace(/\*/g, '');
      const layer = this.layer();
      const scope = spec.context ? this.context(spec.context) : this.toolScope(spec.scope || 'auto');
      if (!scope) return null;
      const inScope = control => spec.scope === 'page' ? !this.within(control, layer)
        : spec.scope === 'layer' ? this.within(control, layer) : true;
      if (spec.selector) {
        const hits = this.query(scope, spec.selector).filter(control => control.matches(this.fieldSelector)
          && inScope(control) && (this.rendered(control) || control.type === 'file')
          && (!L || [this.acc(control), control.placeholder].some(name => this.norm(name).replace(/\*/g, '') === L)));
        if (hits.length !== 1) return null;
        return {control: hits[0], item: hits[0].parentElement};
      }
      if (!L) return null;
      const items = '.ant-form-item, .el-form-item';
      const adapted = this.query(scope, items).filter(it => inScope(it) && this.rendered(it)
        && this.norm(this.txt(it.querySelector('.ant-form-item-label label, .el-form-item__label')))
          .replace(/\*/g, '') === L);
      const controls = this.query(scope, this.fieldSelector).filter(c => inScope(c) && (this.rendered(c) || c.type === 'file')
        && this.norm(this.acc(c)).replace(/\*/g, '') === L);
      const matches = new Map(adapted.map(item => [item.querySelector('select, input:not([type=hidden]), textarea, .ant-select, .el-select'), item]));
      for (const control of controls) {
        const item = control.closest(items) || control.parentElement;
        if (!adapted.includes(item)) matches.set(control, item);
      }
      matches.delete(null);
      if (matches.size === 1) {
        const [control, item] = matches.entries().next().value;
        return {item, control};
      }
      if (matches.size > 1) return null;
      // 无 label 的弹窗表单可用唯一的占位文案定位。
      const placeholders = this.query(scope, 'input[placeholder], textarea[placeholder]')
        .filter(c => inScope(c) && this.rendered(c) && this.norm(c.getAttribute('placeholder')) === L);
      if (placeholders.length === 1) return {item: placeholders[0].parentElement, control: placeholders[0]};
      if (placeholders.length > 1) return null;
      // 兜底：非 antd Form 的自定义布局（如"默认年额度 [输入框]"的卡片式表单）
      const near = !spec.context && !spec.scope && this.fieldNear(label);
      if (near) return { item: near.closest('.ant-form-item') || near.parentElement, control: near };
      return null;
    },

    /** 找到与某段文本最近的可输入控件：从文本节点向上找 6 层 */
    fieldNear(label){
      const L = this.norm(label).replace(/\*/g, '');
      const scope = this.layer() || document;
      const leaves = Array.from(scope.querySelectorAll('span,div,label,td,th'))
        .filter(e => e.children.length === 0 && this.norm(this.txt(e)).replace(/\*/g, '') === L);
      for (const n of leaves) {
        let cur = n;
        for (let i = 0; i < 6 && cur; i++) {
          // 跳过 .ant-select 内部那个 0 宽的搜索框，否则会填到下拉的搜索输入里
          const cands = cur.querySelectorAll
            ? Array.from(cur.querySelectorAll('input:not([type=checkbox]), textarea')) : [];
          const inp = cands.find(e => !e.closest('.ant-select') && this.vis(e));
          if (inp) return inp;
          cur = cur.parentElement;
        }
      }
      return null;
    },

    setVal(el, v){
      const win = el.ownerDocument.defaultView;
      const proto = el.tagName === 'TEXTAREA' ? win.HTMLTextAreaElement.prototype : win.HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
      setter.call(el, v);
      el.dispatchEvent(new win.Event('input', {bubbles: true, composed: true}));
      el.dispatchEvent(new win.Event('change', {bubbles: true}));
    },

    /** 行级定位：按行首文字找到"标签 + 控件"的容器（支持非 antd Form 的自定义行） */
    rowScope(text){
      const t = this.norm(text);
      if (!t) return null;
      const root = this.layer() || document;
      const leaves = Array.from(root.querySelectorAll('span,div,label,td,th,dt,p,b,strong'))
        .filter(e => e.children.length === 0 && this.vis(e));
      const hit = leaves.find(e => this.norm(this.txt(e)) === t)
        || leaves.find(e => this.norm(this.txt(e)).includes(t));
      if (!hit) return null;
      let cur = hit;
      for (let i = 0; i < 8 && cur; i++) {
        cur = cur.parentElement;
        if (!cur) break;
        if (cur.querySelector('input, textarea, .ant-select')) return cur;
      }
      return hit.parentElement;
    },

    /** 行作用域内的控件：kind = 'input'（不进 .ant-select 的搜索框）或 'select' */
    controlIn(scope, kind){
      if (!scope) return null;
      if (kind === 'select') {
        return this.query(scope, 'select, .ant-select, .el-select').filter(e => this.rendered(e))[0] || null;
      }
      return Array.from(scope.querySelectorAll('input:not([type=checkbox]):not([type=radio]), textarea'))
        .filter(e => this.vis(e) && !e.closest('.ant-select'))[0] || null;
    },

    fieldInfo(el){
      const inputType = el.matches('select, [role=combobox]') ? 'select' : (el.type || el.localName);
      const invalid = !!(el.validity && !el.validity.valid);
      const invalidAria = el.getAttribute('aria-invalid') === 'true';
      const errorNodes = this.refs(el, 'aria-errormessage');
      if (invalidAria) errorNodes.push(...this.refs(el, 'aria-describedby'));
      return {
        label: this.acc(el) || el.placeholder || '', inputType,
        placeholder: el.placeholder || '',
        value: el.type === 'password' ? (el.value ? '***' : '')
          : (el.localName === 'select' ? this.txt(el.selectedOptions[0]) : el.value ?? ''),
        required: !!el.required || el.getAttribute('aria-required') === 'true',
        error: [...new Set(errorNodes.map(e => this.txt(e)).filter(Boolean))].join(' '),
        invalid: invalid || invalidAria,
        validationMessage: invalid ? el.validationMessage : '',
        disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
        readOnly: !!el.readOnly || el.getAttribute('aria-readonly') === 'true',
        constraints: Object.fromEntries(['min', 'max', 'step', 'maxlength', 'minlength', 'pattern', 'inputmode']
          .filter(name => el.hasAttribute(name)).map(name => [name, el.getAttribute(name)])),
      };
    },

    /** 组件结构特征：配方识别用（role/class 词元/aria/标签），不猜像素。 */
    componentInfo(el){
      if (!el) return null;
      const aria = {};
      for (const attr of Array.from(el.attributes || [])) {
        if (attr.name.startsWith('aria-')) aria[attr.name.slice(5)] = attr.value;
      }
      return {
        tag: el.tagName.toLowerCase(),
        role: (el.getAttribute('role') || '').toLowerCase(),
        classes: Array.from(el.classList || []).map(name => name.toLowerCase()),
        innerRoles: Array.from(new Set(Array.from(el.querySelectorAll('[role]')).slice(0, 20)
          .map(node => (node.getAttribute('role') || '').toLowerCase()).filter(Boolean))),
        aria, id: el.id || '', name: el.getAttribute('name') || '',
        text: this.acc(el).slice(0, 60),
      };
    },

    /** 控件及其最近的组件根候选：配方按结构特征就近匹配。 */
    componentChain(el){
      if (!el) return [];
      const out = [{index: 0, info: this.componentInfo(el)}];
      let node = el;
      for (let i = 1; node && i <= 4; i++) {
        node = node.parentElement;
        if (node && node.matches('[class*=select], [class*=picker], [class*=date-editor], [class*=tree], '
            + '[class*=cascader], [class*=dropdown], [class*=upload], [role=combobox]')) {
          out.push({index: i, info: this.componentInfo(node)});
        }
      }
      return out;
    },

    /** 组件里真正能输入的控件（日期/下拉搜索框都走这里）。 */
    componentInput(root){
      if (!root) return null;
      if (root.matches('input:not([type=hidden]), textarea')) return root;
      return this.query(root, 'input:not([type=hidden]):not([type=file]), textarea')
        .filter(el => this.rendered(el))[0] || null;
    },

    /** 当前组件展示的值：优先已选项文案，其次输入框内容。 */
    componentValue(root){
      if (!root) return '';
      const picked = root.querySelector(
        '.ant-select-selection-item, .el-select__selected-item:not(.el-select__input-wrapper), .el-select__placeholder');
      const text = this.txt(picked);
      if (text) return text;
      const input = this.componentInput(root);
      return (input && input.value) || this.txt(root).slice(0, 80);
    },

    /** 选项列表往下滚一屏：长列表里找不到目标时用。 */
    componentScroll(direction){
      const popper = [...document.querySelectorAll('.el-popper, .ant-select-dropdown, .el-select-dropdown')]
        .find(node => node.offsetWidth > 0);
      const box = popper && (popper.querySelector('.el-scrollbar__wrap') || popper.querySelector('.rc-virtual-list-holder')
        || popper.querySelector('[class*=scroll]') || popper);
      if (!box) return false;
      const before = box.scrollTop;
      box.scrollTop = before + (direction || 1) * 200;
      return box.scrollTop !== before;
    },

    /** 级联当前列的选项：取最后一个可见菜单列，避免把上一级兄弟节点当成下一级。 */
    componentCascaderOptions(){
      const menus = this.query(document, '.el-cascader-menu, .ant-cascader-menu').filter(el => this.rendered(el));
      const menu = menus[menus.length - 1];
      if (!menu) return [];
      return [...menu.querySelectorAll('.el-cascader-node, .ant-cascader-menu-item')]
        .filter(el => this.rendered(el))
        .map(el => ({text: this.txt(el).slice(0, 40),
                     disabled: el.matches('[aria-disabled=true], .is-disabled, .ant-cascader-menu-item-disabled')}));
    },

    /** 当前可见选项清单：lab 学习时拿它推导"能选什么"（按文本去重，保留最深节点）。 */
    componentOptionList(){
      const selector = '[role=option], [role=treeitem], [role=menuitem], .ant-select-item-option, '
        + '.el-select-dropdown__item, .ant-cascader-menu-item, .el-cascader-node, '
        + '.el-tree-node__content, .el-tree-node__label, '
        + '.ant-select-tree-node-content-wrapper, .ant-select-tree-title';
      const depthOf = el => { let depth = 0; for (let node = el; node; node = node.parentElement) depth++; return depth; };
      const byText = new Map();
      for (const el of this.query(document, selector)) {
        if (!this.rendered(el)) continue;
        const text = this.txt(el).slice(0, 60);
        if (!text) continue;
        const depth = depthOf(el);
        const current = byText.get(text);
        if (!current || depth > current.depth) {
          byText.set(text, {text, depth,
            disabled: el.matches('[aria-disabled=true], .is-disabled, .ant-select-item-option-disabled')});
        }
      }
      return [...byText.values()].map(item => ({text: item.text, disabled: item.disabled}));
    },

""" + VIEW_JS


def js_call(expr: str) -> str:
    """把一段 JS 表达式包成可直接 evaluate 的形式。"""
    return f"(() => {{ {expr} }})()"
