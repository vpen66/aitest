"""注入助手的选项定位和视图回读部分。"""
VIEW_JS = r"""    /** 精确点选目标选项：就地滚动到可见位置再回坐标，避免长列表/低视口漏掉目标。 */
    componentOption(text){
      const wanted = this.norm(text);
      const selector = '[role=option], [role=treeitem], [role=menuitem], .ant-select-item-option, '
        + '.el-select-dropdown__item, .ant-cascader-menu-item, .el-cascader-node, '
        + '.el-tree-node__content, .el-tree-node__label, '
        + '.ant-select-tree-node-content-wrapper, .ant-select-tree-title';
      const items = this.query(document, selector).filter(el => this.rendered(el));
      const depthOf = el => { let depth = 0; for (let node = el; node; node = node.parentElement) depth++; return depth; };
      const exact = items.filter(el => this.norm(this.txt(el)) === wanted);
      const names = items.map(el => this.txt(el)).filter(Boolean).slice(0, 8);
      if (!exact.length) return {found: false, names};
      const deepest = Math.max(...exact.map(depthOf));
      const pick = exact.filter(el => depthOf(el) === deepest);
      if (pick.length !== 1) return {found: false, ambiguous: pick.length, names};
      const el = pick[0];
      if (el.matches('[aria-disabled=true], .is-disabled, .ant-select-item-option-disabled')) {
        return {found: true, disabled: true, names};
      }
      el.scrollIntoView({block: 'nearest', inline: 'nearest'});
      const box = el.getBoundingClientRect();
      return {found: true, x: box.left + box.width / 2, y: box.top + box.height / 2};
    },

    /** 折叠树节点：返回可展开的图标坐标（没有就返回空）。 */
    componentExpand(){
      const boxes = [];
      for (const node of this.query(document, '.el-tree-node[aria-expanded=false]')) {
        if (!this.rendered(node)) continue;
        const icon = node.querySelector(':scope > .el-tree-node__content .el-tree-node__expand-icon')
          || node.querySelector('.el-tree-node__expand-icon');
        if (icon && this.rendered(icon)) boxes.push(this.rect(icon));
        if (boxes.length >= 6) return boxes;
      }
      for (const icon of this.query(document, '.ant-select-tree-switcher_close')) {
        if (this.rendered(icon)) boxes.push(this.rect(icon));
        if (boxes.length >= 6) break;
      }
      return boxes;
    },

    /** 可见的选项节点：下拉/树/级联通用，按文案精确匹配优先。 */
    componentOptions(text){
      const selector = '[role=option], [role=treeitem], [role=menuitem], .ant-select-item-option, '
        + '.el-select-dropdown__item, .ant-cascader-menu-item, .el-cascader-node, '
        + '.el-tree-node__content, .el-tree-node__label, '
        + '.ant-select-tree-node-content-wrapper, .ant-select-tree-title';
      const wanted = this.norm(text);
      const items = this.query(document, selector).filter(el => this.rendered(el));
      // 不要在这里调 A.rect()：它会把每个候选项都 scrollIntoView 一次，
      // 长选项列表因此互相滚动、坐标全错。只看当前视口内的项，需要时再由调用方滚动。
      const describe = el => {
        const box = el.getBoundingClientRect();
        let depth = 0;
        for (let node = el; node; node = node.parentElement) depth++;
        return {
          text: this.txt(el).slice(0, 60),
          disabled: el.matches('[aria-disabled=true], .is-disabled, .ant-select-item-option-disabled'),
          x: box.left + box.width / 2, y: box.top + box.height / 2, depth,
        };
      };
      const dedupe = list => {
        const seen = new Set();
        return list.filter(item => {
          const key = Math.round(item.x) + ',' + Math.round(item.y);
          if (seen.has(key)) return false;
          seen.add(key);
          return true;
        });
      };
      const all = dedupe(items.map(describe)
        .filter(item => item.text && item.y >= 0 && item.y <= innerHeight && item.x >= 0 && item.x <= innerWidth));
      // 只认精确文案：父节点（如"华东 上海 杭州"）包含子节点文案，模糊匹配会点错。
      const exact = all.filter(item => this.norm(item.text) === wanted);
      // 同一段文案可能同时落在节点容器和它的内容节点上：取最深的一层，否则会点两次同名项。
      const deepest = exact.length ? Math.max(...exact.map(item => item.depth)) : 0;
      const matched = exact.filter(item => item.depth === deepest);
      return {count: items.length, matched, names: all.slice(0, 8).map(item => item.text)};
    },

    /**
     * 通用"标签 → 控件"发现：给自定义布局（div 卡片式表单）兜底。
     * 只认"短文案 + 行内 1~6 个控件"的容器，避免把标题/整块区域误判成字段。
     */
    controls(root, excludeLayer){
      const layer = excludeLayer ? this.layer() : null;
      const inLayer = el => !!layer && this.within(el, layer);
      const out = [];
      const seen = new Set();
      for (const el of this.query(root, this.fieldSelector)) {
        if (!this.rendered(el) || inLayer(el) || el.closest('.ant-form-item, .el-form-item, .ant-select, .el-select')) continue;
        const info = this.fieldInfo(el);
        if (!info.label) continue;
        seen.add(el);
        out.push(info);
      }
      const push = (label, el, isSelect) => {
        if (!el || seen.has(el)) return;
        seen.add(el);
        const sel = isSelect ? el.querySelector('.ant-select-selection-item') : null;
        out.push({
          ...this.fieldInfo(el),
          label,
          inputType: isSelect ? 'select' : (el.closest('.ant-input-number') ? 'number' : this.fieldInfo(el).inputType),
          value: isSelect ? this.txt(sel || '') : (el.type === 'password' ? (el.value ? '***' : '') : (el.value || '')),
          placeholder: el.placeholder || '',
          inputType: isSelect ? 'select' : (el.closest('.ant-input-number') ? 'number' : (el.type || 'text'))
        });
      };
      const leaves = Array.from(root.querySelectorAll('span,div,label,td,th,dt,p,b,strong'))
        .filter(e => e.children.length === 0 && this.vis(e));
      for (const n of leaves) {
        if (excludeLayer && inLayer(n)) continue;
        // 按钮/链接/分页/下拉内部/表头 不是"字段标签"
        if (n.closest('button, a, [role=button], .ant-pagination, .ant-select, thead')) continue;
        const label = this.txt(n).trim().replace(/\*$/, '');
        if (!label || label.length > 24) continue;
        let scope = null;
        let cur = n;
        for (let i = 0; i < 6 && cur; i++) {
          cur = cur.parentElement;
          if (!cur) break;
          if (cur.querySelector('input, textarea, .ant-select')) { scope = cur; break; }
        }
        if (!scope) continue;
        if (this.norm(this.txt(scope)).length > 80) continue;
        if (scope.querySelector('.ant-pagination')) continue;
        const ctlCount = scope.querySelectorAll('input, textarea, .ant-select').length;
        if (ctlCount > 6) continue;
        const inputs = Array.from(scope.querySelectorAll('input:not([type=checkbox]):not([type=radio]), textarea'))
          .filter(e => this.vis(e) && !e.closest('.ant-select') && !e.closest('.ant-form-item, .el-form-item'));
        const sels = Array.from(scope.querySelectorAll('.ant-select'))
          .filter(e => this.vis(e) && !e.closest('.ant-form-item, .el-form-item'));
        if (!inputs.length && !sels.length) continue;
        inputs.forEach((el, i) => push(i ? `${label}·${i + 1}` : label, el, false));
        sels.forEach((el, i) => push(inputs.length ? `${label}·选项${i + 1}` : label, el, true));
        if (out.length >= 60) break;
      }
      return out;
    },

    notices(){
      const pick = sels => this.query(document, sels.join(',')).filter(e => this.rendered(e));
      return {
        notifications: [...new Set(pick(['.ant-notification-notice', '.ant-notification-notice-description',
                                          '.el-notification', '[role=alert]'])
          .map(e => this.txt(e)).filter(Boolean))],
        messages: [...new Set(pick(['.ant-message-notice-content', '.el-message', '[role=status]', '[aria-live=polite]', '.toast'])
          .map(e => this.txt(e)).filter(Boolean))]
      };
    },

    toolScope(scope){
      if (scope === 'page') return document;
      return this.layer() || (scope === 'layer' ? null : document);
    },

    rendered(el){
      return this.vis(el) && el.ownerDocument.defaultView.getComputedStyle(el).visibility === 'visible'
        && !this.closest(el, '[aria-hidden=true], [hidden]');
    },

    tooltips(){
      const nodes = document.querySelectorAll('[role=tooltip], .ant-tooltip-inner');
      return [...new Set([...nodes].filter(el => this.rendered(el)).map(el => this.txt(el)).filter(Boolean))].slice(0, 8);
    },

    /** 数据表判定：有表头；或没有表头但行宽一致且至少两列（老站点爱用 <table> 排版）。 */
    dataTable(part){
      if (part.querySelector('th, [role=columnheader], [role=rowheader]')) return true;
      const rows = [...part.querySelectorAll('tr, [role=row]')];
      if (rows.length < 2) return false;
      const widths = rows.map(row => row.children.length).filter(n => n > 0);
      if (!widths.length) return false;
      const counts = new Map();
      for (const n of widths) counts.set(n, (counts.get(n) || 0) + 1);
      const [mode, hits] = [...counts.entries()].sort((a, b) => b[1] - a[1])[0];
      return mode >= 2 && hits / widths.length >= 0.7;
    },

    // 查询、点击与回查共用同一条路径。优先使用复选框自己的标签，再读取外层分组。
    treeChecks(root){
      const boxes = this.ROLES.checkbox + ',[role=treeitem][aria-checked],.ant-tree-checkbox';
      const groups = 'fieldset,section,[role=tree],[role=group],[role=treeitem],li,.el-tree-node,.ant-tree-treenode';
      const label = e => {
        const own = e.closest('label') || e.labels?.[0];
        const title = e.closest('.el-tree-node__content,.ant-tree-treenode')?.querySelector('.el-tree-node__label,.ant-tree-title');
        return this.txt(own) || this.txt(title) || this.acc(e);
      };
      const nodes = this.query(root,boxes).filter(el => (el.matches('[role=treeitem][aria-checked]')
        ? !el.querySelector(':scope > input[type=checkbox],:scope > [role=checkbox],:scope > label input[type=checkbox]')
        : !el.querySelector(boxes)) &&
        this.rendered(el.closest('label') || el) && !this.closest(el,'[hidden],[aria-hidden=true]'));
      return nodes.map(el => {
        const name = label(el), path = [name];
        for (let g=el.parentElement; g && g!==root; g=g.parentElement) {
          if (!g.matches(groups) && !g.querySelector(':scope > :is(h1,h2,h3,h4,h5,h6,[role=heading])')) continue;
          const heading = g.querySelector(':scope > :is(legend,h1,h2,h3,h4,h5,h6,[role=heading]),:scope > header > :is(h1,h2,h3,h4,h5,h6,[role=heading])');
          const parent = g.querySelector(':scope > label input[type=checkbox],:scope > [role=checkbox],:scope > .el-tree-node__content input[type=checkbox]');
          const text = g.getAttribute('aria-label') || this.refs(g,'aria-labelledby').map(e=>this.txt(e)).join(' ')
            || this.txt(heading) || (g.matches('li,[role=treeitem],.el-tree-node') && parent && parent!==el && label(parent));
          if (text && this.norm(text)!==this.norm(path[0])) path.unshift(text);
        }
        const mixed = !!el.indeterminate || el.matches('[aria-checked=mixed],.ant-tree-checkbox-indeterminate,.is-indeterminate')
          || !!el.closest('.el-checkbox__input.is-indeterminate');
        return {el, path, checked:mixed?'mixed':(el.checked ?? el.matches('[aria-checked=true],.ant-tree-checkbox-checked')),
          disabled:!!this.closest(el,':disabled,[inert],[aria-disabled=true],.is-disabled,.ant-tree-checkbox-disabled')};
      }).filter(row=>row.path.at(-1));
    },

    tableRows(spec){
      const root = this.toolScope(spec.scope);
      const tableSelector = 'table, [role=table], [role=grid], [role=treegrid]';
      const wrappers = '.ant-table, .el-table';
      const roots = spec.selector ? [...(root?.querySelectorAll(spec.selector) || [])] : [root];
      const tables = new Map();
      const owner = table => table.closest(wrappers) || table;
      for (const node of roots.filter(Boolean)) {
        const parts = node.matches?.(tableSelector) ? [node] : [...node.querySelectorAll(tableSelector)];
        for (const part of parts) {
          if (!this.rendered(part)) continue;
          if (!this.dataTable(part)) continue;
          const group = owner(part);
          if (!tables.has(group)) tables.set(group, new Set());
          tables.get(group).add(part);
        }
      }
      if (tables.size !== 1) return {count: tables.size};
      const [table, parts] = tables.entries().next().value;
      const owned = el => parts.has(el.closest(tableSelector)) && this.rendered(el);
      const columns = [...table.querySelectorAll('thead tr:last-child th, [role=columnheader]')]
        .filter(owned).filter(el => !el.matches('.gutter')).map(el => this.txt(el));
      const rows = [...table.querySelectorAll('tbody tr, [role=row]')].filter(owned)
        .filter(el => !el.matches('.ant-table-placeholder, .ant-table-measure-row, .el-table__empty-row'))
        .map(row => [...row.children].filter(el => el.matches('th[scope=row], td, [role=cell], [role=gridcell], [role=rowheader]'))
          .map(el => this.txt(el))).filter(cells => cells.length > 0);
      const query = this.norm(spec.query).toLowerCase();
      const matches = query ? rows.filter(row => row.some(cell => this.norm(cell).toLowerCase().includes(query))) : rows;
      return {count: 1, columns, rowCount: rows.length, matched: matches.length,
              rows: matches.slice(0, spec.limit).map(row => row.map(cell => cell.slice(0, 240)))};
    },

    choiceControl(kind, spec, position){
      const root = this.toolScope(spec.scope);
      if (!root) return {count: 0};
      const label = this.norm(spec.label);
      const matches = (name, wanted) => !!name && this.norm(name).replace(/\*/g, '') === wanted;
      const containers = '.ant-form-item, .el-form-item, fieldset, [role=radiogroup]';
      const containerNames = el => {
        const names = [];
        for (let group = el.closest(containers); group && root.contains(group); group = group.parentElement?.closest(containers)) {
          const heading = group.querySelector('.ant-form-item-label label, .el-form-item__label, :scope > legend');
          if (heading) names.push(this.txt(heading));
          if (group.hasAttribute('aria-label') || group.hasAttribute('aria-labelledby')) names.push(this.acc(group));
        }
        return names;
      };
      const query = kind === 'radio' ? 'input[type=radio], [role=radio]' : '[role=switch], button.ant-switch';
      const candidates = [...root.querySelectorAll(query)].filter(el => !el.querySelector(query));
      const targetFor = el => el.closest('label') || [...(el.labels || [])].find(label => this.rendered(label)) || el;
      const hits = candidates.filter(el => {
        if (spec.selector && !el.matches(spec.selector) && !el.closest(spec.selector)) return false;
        const target = targetFor(el);
        if (!this.rendered(target)) return false;
        const names = [this.acc(el), this.txt(target)];
        const groups = label ? containerNames(el) : [];
        if (kind === 'switch') return !label || [...names, ...groups].some(name => matches(name, label));
        return (!label || groups.some(name => matches(name, label))) && names.some(name => matches(name, this.norm(spec.option)));
      });
      if (hits.length !== 1) return {count: hits.length};
      const el = hits[0];
      const checked = el.getAttribute('aria-checked');
      const state = checked !== null ? checked === 'true' : (el.checked ?? el.classList.contains('ant-switch-checked'));
      const result = {count: 1, checked: state, disabled: !!el.closest(':disabled, [aria-disabled=true], [inert], .is-disabled')};
      const wanted = kind === 'radio' || spec.checked;
      return position && !result.disabled && state !== wanted ? {...result, ...this.controlPoint(targetFor(el))} : result;
    },

    controlPoint(target){
      const {x, y} = this.rect(target);
      return {x, y, ready: this.within(this.hit(x, y), target)};
    },

    paginationControl(spec){
      const root = this.toolScope(spec.scope);
      if (!root) return {count: 0};
      const explicit = spec.action_selector && this.query(root, spec.action_selector).filter(el => this.rendered(el));
      if (explicit) {
        if (explicit.length !== 1) return {count: explicit.length};
        const target = explicit[0];
        if (this.closest(target, ':disabled, [aria-disabled=true], [inert]')) return {count: 1, disabled: true};
        if (target.matches('[aria-current=page]')) return {count: 1, current: true};
        return {count: 1, ...this.controlPoint(target)};
      }
      const relation = typeof spec.target === 'string' ? `[rel~=${spec.target}]` : null;
      const known = '.ant-pagination, .el-pagination';
      const pagers = [...root.querySelectorAll(spec.selector || known)].filter(el => this.rendered(el));
      if (!spec.selector && !pagers.length) {
        const navs = root.querySelectorAll('nav, [role=navigation]');
        pagers.push(...[...navs].filter(el => this.rendered(el)
          && /pagination|分页/i.test(el.getAttribute('aria-label') || this.acc(el))));
      }
      if (!spec.selector && !pagers.length && relation && this.query(root, relation).some(el => this.rendered(el))) {
        return this.paginationControl({...spec, action_selector: relation});
      }
      if (pagers.length !== 1) return {count: pagers.length, pager: true};
      const pager = pagers[0];
      const number = typeof spec.target === 'number';
      const ant = number ? '.ant-pagination-item' : `.ant-pagination-${spec.target}`;
      const element = number ? '.el-pager li' : `.btn-${spec.target}`;
      let hits = [...pager.querySelectorAll(`${ant}, ${element}`)].filter(el => this.rendered(el));
      if (number) hits = hits.filter(el => this.txt(el) === String(spec.target));
      if (!hits.length && relation) hits = this.query(pager, relation).filter(el => this.rendered(el));
      if (!hits.length) {
        const words = spec.target === 'next' ? /^(next( page)?|下一页)$/i : /^(prev(ious)?( page)?|上一页)$/i;
        hits = [...pager.querySelectorAll('button, a, [role=button]')].filter(el => this.rendered(el))
          .filter(el => number ? [String(spec.target), `Page ${spec.target}`, `第 ${spec.target} 页`]
            .includes(el.getAttribute('aria-label') || this.txt(el)) : words.test(this.acc(el)));
      }
      if (hits.length !== 1) return {count: hits.length};
      const item = hits[0];
      const target = item.querySelector('button, a, [role=button]') || item;
      if (number && (item.matches('.ant-pagination-item-active, .is-active, [aria-current=page]')
          || target.matches('[aria-current=page]'))) return {count: 1, current: true};
      if (target.closest(':disabled, [aria-disabled=true], [inert], .ant-pagination-disabled, .is-disabled')) {
        return {count: 1, disabled: true};
      }
      return {count: 1, ...this.controlPoint(target)};
    },

    matrixCheckboxes(root){
      const controls = [];
      for (const el of root.querySelectorAll('table input[type=checkbox], table [role=checkbox]')) {
        const cell = el.closest('td, th');
        const row = cell?.parentElement;
        const table = cell?.closest('table');
        const header = table?.tHead?.rows[0]?.cells[cell.cellIndex];
        if (!header || !row.cells[0] || !this.vis(el)) continue;
        const title = table.getAttribute('aria-label') || this.txt(table.caption)
          || (table.previousElementSibling?.innerText || '').trim().split('\n')[0];
        const group = (title || '').replace(/^\d+\s*[.、]\s*/, '').trim();
        const all = !!el.closest('thead');
        controls.push({el, group, row: all ? '全选' : this.txt(row.cells[0]),
                       column: this.txt(header) || el.getAttribute('aria-label') || '全选'});
      }
      return controls;
    },

    searchControls(query, limit){
      const layer = this.layer();
      const root = layer || document;
      const needle = this.norm(query).toLowerCase();
      const hits = new Map();
      const add = (type, label, details = {}) => {
        if (label && this.norm(label).toLowerCase().includes(needle)) {
          hits.set(type + ':' + label, {type, label, ...details});
        }
      };
      const visible = el => this.rendered(el);
      for (const el of this.query(root, [this.ROLES.button, this.ROLES.link, this.ROLES.tab, this.ROLES.menuitem].join(','))) {
        if (visible(el)) add(el.getAttribute('role') || (el.matches('a') ? 'link' : 'button'), this.acc(el));
      }
      const fields = '.ant-form-item, .el-form-item';
      for (const el of root.querySelectorAll(fields)) {
        if (!visible(el)) continue;
        const label = el.querySelector('.ant-form-item-label label, .el-form-item__label');
        const control = el.querySelector('.ant-select, .el-select, [role=combobox], select');
        add(control ? 'select' : 'field', this.txt(label));
      }
      for (const el of this.query(root, this.fieldSelector)) {
        if (!visible(el) || el.closest(fields)) continue;
        const label = this.acc(el) || el.getAttribute('placeholder');
        const type = el.matches('input[type=checkbox], [role=checkbox]') ? 'checkbox'
          : el.matches('select, [role=combobox]') ? 'select' : 'field';
        add(type, label);
      }
      for (const el of root.querySelectorAll('th, [role=columnheader]')) {
        if (visible(el)) add('column', this.txt(el));
      }
      for (const {el, group, row, column} of this.matrixCheckboxes(root)) {
        if (!visible(el)) continue;
        add('matrix-checkbox', [group, row, column].filter(Boolean).join(' / '), {
          group, row, column, scope: layer ? 'layer' : 'page',
          checked: el.checked ?? el.getAttribute('aria-checked') === 'true',
          disabled: el.matches(':disabled, [aria-disabled=true]'),
        });
      }
      return {route: this.route(), layer: layer ? this.layerTitle(layer) : '',
              total: hits.size, matches: [...hits.values()].slice(0, limit)};
    },

    dump(){
      const T = this.txt.bind(this);
      const layer = this.layer();
      const adaptedFields = root => this.query(root, '.ant-form-item, .el-form-item')
        .filter(it => this.rendered(it)).map(it => {
        const l = it.querySelector('.ant-form-item-label label, .el-form-item__label');
        if (!l) return null;
        const inp = it.querySelector('input, textarea, select');
        const sel = it.querySelector('.ant-select-selection-item, .el-select__selected-item');
        const sw = it.querySelector('.ant-switch');
        const isSelect = !!it.querySelector('.ant-select, .el-select, select, [role=combobox]');
        const radioOn = it.querySelector('.ant-radio-group .ant-radio-wrapper-checked');
        const multiItems = Array.from(it.querySelectorAll('.ant-select-multiple .ant-select-selection-item, .el-select__selected-item'))
          .map(T).filter(Boolean)
          .concat(Array.from(it.querySelectorAll('.ant-checkbox-group .ant-checkbox-wrapper-checked')).map(T).filter(Boolean));
        let v = '';
        if (sw) v = sw.classList.contains('ant-switch-checked') ? 'ON' : 'OFF';
        else if (multiItems.length) v = multiItems.join('、');
        else if (radioOn) v = T(radioOn);
        else if (sel) v = T(sel);
        else if (inp) v = this.fieldInfo(inp).value;
        const err = it.querySelector('.ant-form-item-explain-error, .el-form-item__error');
        const errorText = err ? T(err) : '';
        const info = inp ? this.fieldInfo(inp) : {};
        return {
          ...info,
          invalid: !!errorText || info.invalid || it.matches('.ant-form-item-has-error,.is-error'),
          label: T(l).replace('*', '').trim(),
          value: v,
          required: it.matches('.is-required') || !!it.querySelector('.ant-form-item-required, .is-required')
              || !!inp?.required || inp?.getAttribute('aria-required') === 'true',
          error: errorText || info.error || '',
          placeholder: inp ? (inp.placeholder || '') : '',
          inputType: isSelect ? 'select' : (inp?.closest('.ant-input-number, .el-input-number') ? 'number'
            : (sw ? 'switch' : info.inputType))
        };
      }).filter(Boolean);

      const inLayer = el => !!layer && this.within(el, layer);
      const readTable = (root, excludeLayer) => {
        const tables = this.query(root, 'table, [role=table], [role=grid], [role=treegrid]')
          .filter(t => (!excludeLayer || !inLayer(t)) && this.dataTable(t));
        const inDataTable = el => tables.some(t => t.contains(el));
        const cols = this.query(root, 'thead th, [role=columnheader]')
          .filter(th => inDataTable(th) && (!excludeLayer || !inLayer(th))).map(T).filter(Boolean);
        const rows = this.query(root, 'tbody tr, [role=row]')
          .filter(r => !r.className.toString().includes('ant-table-placeholder'))
          .filter(r => !excludeLayer || !inLayer(r))
          // 层内只算可见行：antd 的多个 tabpane 同时留在 DOM，隐藏页签的行不该计入
          .filter(r => this.rendered(r))
          .filter(r => inDataTable(r) && r.querySelector('td, [role=cell], [role=gridcell]'))
          .map(r => Array.from(r.querySelectorAll('td, [role=cell], [role=gridcell]')).map(T).join(' | '));
        return { cols, rows };
      };
      const page = readTable(document, true);
      const layerTable = layer ? readTable(layer, false) : { cols: [], rows: [] };
      const cols = page.cols, rows = page.rows;

      const pageFields = layer ? [] : adaptedFields(document).concat(this.controls(document, true));
      const layerFields = layer ? adaptedFields(layer).concat(this.controls(layer, false)) : [];
      const filters = pageFields.filter(f => !['password', 'file', 'checkbox', 'radio', 'switch'].includes(f.inputType))
        .map(({label, value, placeholder, inputType}) => ({label, value, placeholder,
          type: inputType === 'select' ? 'select' : 'input'}));

      const n = this.notices();
      return {
        url: location.href,
        route: this.route(),
        origin: location.origin,
        title: document.title,
        headings: this.query(layer || document, 'h1, h2, [role=heading]')
          .filter(e => this.rendered(e)).map(T).filter(Boolean).slice(0, 12),
        tabs: (() => {
          const out = [];
          for (const e of this.query(document, this.ROLES.tab).filter(e => this.rendered(e))) {
            const t = T(e);
            if (t && out[out.length - 1] !== t) out.push(t);
          }
          return out;
        })(),
        activeTab: this.acc(this.query(document, '.ant-tabs-tab-active, [role=tab][aria-selected=true]').find(e => this.rendered(e))),
        table: cols.length || rows.length ? {
          columns: cols,
          rowCount: rows.length,
          rows: rows.slice(0, 12),
          pager: T(document.querySelector('.ant-pagination, [role=navigation]')),
          empty: T(document.querySelector('.ant-empty-description, [class*=empty]'))
        } : null,
        filters,
        form: layer ? null : { fields: pageFields },
        layer: layer ? {
          title: this.layerTitle(layer),
          fields: layerFields,
          buttons: this.query(layer, this.ROLES.button).filter(e => this.rendered(e)).map(e => this.acc(e)).filter(Boolean),
          table: layerTable.rows.length ? {
            columns: layerTable.cols, rowCount: layerTable.rows.length, rows: layerTable.rows.slice(0, 12)
          } : null
        } : null,
        buttons: this.query(document, this.ROLES.button).filter(e => this.rendered(e) && !inLayer(e)).map(e => this.acc(e)).filter(Boolean),
        controlState: Array.from(document.querySelectorAll('.ant-switch')).map(e => ({
          on: e.classList.contains('ant-switch-checked'),
          checked: e.getAttribute('aria-checked')
        })),
        notifications: n.notifications,
        messages: n.messages,
        tooltips: this.tooltips(),
        errors: this.query(document, '.ant-form-item-explain-error, .el-form-item__error')
          .filter(e => this.rendered(e)).map(T).filter(Boolean),
        text: T(document.body).slice(0, 4000)
      };
    }
  };
  return 'ok';
})()
"""
