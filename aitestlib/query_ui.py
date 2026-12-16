"""按需读取当前可见 UI。值在浏览器内筛选和脱敏，不写入实时事件记录。"""
import json


SECTIONS = ('fields', 'values', 'buttons', 'validation', 'dialogs', 'tabs', 'loading', 'options')

QUERY = r'''(({scope, include, query, limit}) => {
  const A = window.__ait, layer = A.layer();
  const root = scope === 'page' ? document : layer || (scope === 'active' ? document : null);
  const out = {scope: root === document ? 'page' : 'layer', truncated: []};
  const wants = key => include.includes(key);
  const matches = name => A.norm(name).toLowerCase().includes(A.norm(query).toLowerCase());
  const visible = (node, selector) => node ? A.query(node, selector).filter(e => A.rendered(e) &&
    !(scope === 'page' && layer && A.within(e,layer))) : [];
  const disabled = e => !!A.closest(e, ':disabled,[inert],[aria-disabled=true],.is-disabled,.ant-select-disabled');
  const name = e => A.acc(e).slice(0,100);
  const sensitive = /password|passcode|pwd|secret|token|api.?key|app.?key|access.?key|private.?key|sm[24].?key|authorization|credential|one-time-code|cc-number|cc-csc|密码|口令|密钥|秘钥|私钥|验证码|令牌|银行卡|身份证/i;
  const collect = (key, nodes, describe) => {
    const rows = out[key] = [];
    for (const el of nodes) {
      const row = describe(el);
      if (!matches(row.label || row.name || row.text || '')) continue;
      if (rows.length === limit) { out.truncated.push(key); break; }
      rows.push(row);
    }
  };
  if (wants('fields') || wants('values')) {
    const controls = visible(root, 'input:not([type=hidden],[type=button],[type=submit],[type=reset]),select,textarea,[role=combobox],[role=switch],[contenteditable=true]');
    collect('fields', controls.filter(e => !e.matches('[role=combobox]:not(input,select):has(input)')), e => {
      const item = e.closest('.ant-form-item,.el-form-item,.form-group');
      const captionNode = item?.querySelector('label,.el-form-item__label,.ant-form-item-label');
      const caption = captionNode?.contains(e) ? name(e) : A.txt(captionNode);
      const label = (e.getAttribute('aria-label') || caption || (e.matches('input,textarea,select') ? name(e) : '')
        || e.placeholder || e.name || e.id || e.tagName).slice(0,100);
      const type = e.getAttribute('role') || e.type || e.tagName.toLowerCase();
      const field = {label, type, disabled:disabled(e), readonly:!!e.readOnly || e.matches('[aria-readonly=true]'),
        required:!!e.required || e.matches('[aria-required=true]') || !!item?.matches('.is-required')
          || !!item?.querySelector('.ant-form-item-required'), invalid:e.matches(':invalid,[aria-invalid=true]') || !!item?.matches('.is-error,.ant-form-item-has-error')};
      if (wants('validation') && field.invalid) {
        const problem = item?.querySelector('.ant-form-item-explain-error,.el-form-item__error');
        field.error = (A.txt(problem) || A.txt(A.refs(e,'aria-errormessage')[0]) || e.validationMessage || '').slice(0,160);
      }
      if (wants('values')) {
        const mask = e.type === 'password' || e.type === 'file' || sensitive.test([label,caption,e.id,e.name,e.placeholder,e.autocomplete].join(' '));
        if (mask) field.redacted = true;
        else if (e.matches('[type=checkbox],[type=radio],[role=switch]')) field.value = e.checked ?? e.matches('[aria-checked=true]');
        else if (e.tagName === 'SELECT') field.value = Array.from(e.selectedOptions).map(o => o.text).join(', ').slice(0,160);
        else field.value = (e.value || A.txt(e.closest('.ant-select,.el-select')?.querySelector('.ant-select-selection-item,.el-select__selected-item'))
          || (e.isContentEditable ? e.innerText : '')).slice(0,160);
      }
      return field;
    });
  }
  if (wants('buttons')) collect('buttons',visible(root,A.ROLES.button),e => ({name:name(e), disabled:disabled(e)}));
  if (wants('tabs')) collect('tabs',visible(root,'[role=tab],.el-tabs__item,.ant-tabs-tab:not(:has([role=tab]))'),
    e => ({name:name(e), selected:e.matches('[aria-selected=true],.is-active,.ant-tabs-tab-active'), disabled:disabled(e)}));
  if (wants('options')) collect('options',visible(root,'[role=option],.ant-select-item-option,.el-select-dropdown__item'),
    e => ({name:name(e), selected:e.matches('[aria-selected=true],.is-selected,.ant-select-item-option-selected'), disabled:disabled(e)}));
  if (wants('validation')) collect('validation',visible(root,'.ant-form-item-explain-error,.el-form-item__error,.ant-message-error,.el-message--error,[role=alert]'),
    e => ({text:A.txt(e).slice(0,160)}));
  if (wants('dialogs')) collect('dialogs',A.query(document,'dialog[open],[role=dialog],[role=alertdialog],.ant-drawer-open,.ant-modal-wrap,.el-drawer,.el-dialog')
    .filter(e => A.rendered(e)),e => ({name:A.layerTitle(e).slice(0,100),active:e===layer}));
  if (wants('loading')) out.loading = visible(root,'[aria-busy=true],.ant-spin-spinning,.el-loading-mask').length > 0;
  return out;
})'''


def query_options(scope='active', include=None, query='', limit=24):
    if scope not in ('active', 'layer', 'page') or not isinstance(query, str):
        raise ValueError('scope 支持 active、layer、page，query 需要文本')
    if include is None:
        include = [s for s in SECTIONS if s not in ('values', 'options')]
    if not isinstance(include, list) or not include or any(s not in SECTIONS for s in include):
        raise ValueError(f'include 需要非空数组，支持 {SECTIONS}')
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError('limit 需要 1–50 的整数')
    return dict(scope=scope, include=include, query=query, limit=limit)


async def query_ui(eng, **args):
    options = query_options(**args)
    await eng.ensure()
    return await eng.ev(f'{QUERY}({json.dumps(options)})')
