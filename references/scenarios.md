## 从确认的规则生成回归

有已确认的需求和已验证的浏览器或 API 动作时，优先复用 `rules[].use` 指向已有 `actions`，把输入和预期写进 `cases` 或 `boundary`，用 `aitest generate <计划.yaml> --out <目录>` 生成普通场景。保留需求或契约引用 `source`，用 `covers` 关联实现路径。API 测边界和业务状态，页面测有用户价值的交互与提示。规则格式见 [采购草稿示例](examples/workflow/purchase-rules.yaml)。

合并前可用 `aitest run --suite <目录> --changed <基准> --list` 回读选测范围，再移除 `--list` 执行。只有测试数据和浏览器身份隔离过的独立场景才声明 `parallel: true`。用 `--workers <配置.yaml>` 接管已准备的独立浏览器，写场景通过 `worker_vars` 绑定各自的测试数据。断言失败时保留原期望和证据，定位失败时只重新探查出错的动作。

## 第二次测试：别重摸，只做增量

第一次摸底是一次性的。第二次按这个顺序，能省掉"重头摸一遍"：

```bash
aitest_run_id="$(date +%Y%m%d-%H%M%S)-suite"
aitest run --suite .aitest/scenarios \
  --report ".aitest/reports/$aitest_run_id/suite.md" \
  --shots ".aitest/shots/$aitest_run_id"
```

- 护栏**绿** → 结构没变 → 第一次的 `pages.json` / 场景直接续用，**不要重跑 `explore`**。
- 护栏**红** → 只有红的那几条要重新摸，别整页再来。

`explore` **默认就是增量**：按**结构签名**（页签+筛选+列+按钮）判断，
没变的路由会续用上次字段；结构变化时以当前页面的控件为准。
`pages.json` 是**合并**，本次没逛到的路由不会丢。只有确认要整页重摸时才加 `--fresh`。
签名**不含抽屉字段**，所以"抽屉里新增必填项"这条发现不了 —— 那种变更靠真正点开抽屉的场景兜。
深度走查可从已打开的页面直接发现候选，适合菜单不通用的站点。先用 `explore --current --deep`，
确认某个控件只打开弹层后，用 `explore --open-action <精确控件名>` 核验。默认用 Esc 关闭，
可用 `--close-action <关闭控件名>` 指定关闭入口。
后续深度走查沿用同一页面的记录。控件改名或变得不唯一时需重新确认。
`explore` 默认只记录当前页并列出导航候选。用 `--menu` 逐个指定要探索的菜单、同源导航链接或页签。


## 场景 YAML

遇到图片上传，用 `run_scenario` 的 `upload.image` 一次生成并选入本地测试图。用实际上传响应或预览作为 `wait_for` 条件。
如果选中文件就产生写请求，按写场景配置回滚或清理。

```yaml
- upload: {label: 凭证, image: {format: jpg, width: 800, height: 600}}
  wait_for: {response: {method: POST, path_exact: /api/files/upload, status: 200}}
```

纯前端站点常把状态放在 localStorage / sessionStorage：场景里可以加一步 `- js: localStorage.clear()` 复位，
再用 `no_text` 核对清理结果，回放就不受上一次残留数据影响。

三个针对"常见站点"的场景开关：

```yaml
- click: {text: 关闭, role: button, first: true}     # 同屏多个同名控件（文档站、卡片列表）取第一个
- click: {text: 搜索, role: link, required: false}   # 响应式/AB 入口：宽屏没有就跳过，不判失败
- click: {text: 保存, role: button, ready_timeout: 6} # 由 JS 后渲染的按钮，等久一点
```

埋点/统计请求（每次加载都会发的 POST）不代表业务写入，在场景里声明即可，只读回归不会被误判：

```yaml
ignore_writes:
  - {method: POST, path_contains: "ins-502b"}
```

只需本地文件时，直接用 MCP `fixture_image` 或 `aitest fixture-image`。默认是 640 × 640 PNG，临时路径可直接传给 `batch upload`。业务依赖图片内容时使用已经准备好的专用样本。

用 `wait_for` 把动作和预期结果写在一起，优先选择目标请求完成、路由切换、字段就绪等信号。异步请求用 `{response: {method: POST, path_exact: /api/orders, status: 200}}`，`timeout` 为等候上限，满足即继续。保存后可用 `capture: {order_id: id}` 取业务标识用于详情核对和清理。

`batch` 和场景默认首错即停。回放失败时先用现有请求和截图判断定位、时序或业务错误，再探索卡住的分支。带 `--journal` 的写场景通过 `resume_guard` 核对工作区。看到 `PAUSED` 时先核对已写入的数据，再以原参数加 `--resume`，避免重复提交。

```yaml
name: 列表-必填校验-只读回归
source: auto        # auto=观测 / contract=代码推导 / probe=黑盒实验（报告会显示）
mutates: false
steps:
  - goto: "#/orders"
  - expect: {columns: [编号, 名称], rows: 1}
  - filter:
      fields: {编号: ORD-001}
      apply: {text: 查询, role: button, scope: page}
  - expect: {rows: 0}
  - expect: {request: {method: GET, path: /api/v1/orders, query: keyword}}
  - open: {row: 张三, action: 编辑}
  - expect: {field: {备注: {required: true}}}
  - click: {text: 保存, role: button, scope: layer}
  - expect: {error: 请输入备注}
  - expect: {no_write: true}
  - click: {text: 取消, role: button, scope: layer}
```

改数据时：

```yaml
mutates: true
steps:
  - api: {method: PUT, path: /api/.../2, body: {...}, expect_status: 200}
    rollback:
      - api: {method: PUT, path: /api/.../2, body: {...原值}, expect_status: 200}
# 或场景级 cleanup: [ ... ]，跑完/失败后都会执行
```

行内编辑（非 antd Form 的自定义布局：标签 + 下拉 + 数字框）：

```yaml
- open: {row: 张三, action: 编辑}
- expect: {field: {折扣率: {value: "10.00"}}}      # 自定义行也会被 dump 出来
- select: {row: 折扣率, option: 自定义}
- fill: {row: 折扣率, value: 20}
- submit
- expect: {write: {method: PUT, path: /api/v1/users/1, status: 200}}
```

`fill` 默认走**真实键盘输入**（antd InputNumber 不认原生 setter），并回读校验；
行内有多个控件时，`row` 取第一个输入框、`option` 取该行的下拉。

复用前置、只跑增量（`_` 开头的片段不会被 `--suite` 当场景跑）：

```yaml
# scenarios/_po-list-ready.yaml
steps:
  - goto: "#/purchase-orders"
  - expect: {rows: 10}

# scenarios/po.create-button.yaml
includes: [_po-list-ready.yaml]
steps:
  - expect: {route: "#/purchase-orders"}   # 第一个 tag 之前：永远跑
  - tag: create                            # 开块，后面的步骤都归它
  - click: 新增
  - expect: {text: 新增采购订单}
```

```bash
aitest run po.create-button.yaml --only create    # 前置 + create 块，其余跳过
```

`--only` **按块**过滤（不是按行），块内断言跟着块一起跑或一起跳，不会出现
"跳了点击、断言还在等抽屉"的假失败；报告会写明跳过多少步。
