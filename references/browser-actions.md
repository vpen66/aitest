### 框架/语言支持（诚实版）

| 层 | 支持到什么程度 |
|---|---|
| DOM 定位 | 先走 ARIA（`role`/`aria-label`/`label[for]`），再退框架类名；所以自研组件只要语义没丢就能用 |
| 组件库 | **antd** 一等（抽屉/弹窗/表格/表单/下拉/消息）；**Element Plus** 已把抽屉/弹窗/表格/表单/下拉/消息并入同一套选择器 |
| 中文/英文 UI | 提交=保存/确定/提交/Save/Submit…，取消=取消/关闭/Cancel/Close…，查询=查询/搜索/Search/Filter…，按顺序尝试 |
| 后端代码推导（`contract`） | 只解析 **Java/Spring**（校验注解、`throw new XxxException`、`*_MESSAGE` 常量、路由常量类）；其它语言走黑盒 `probe` |
| 私有组件库 | 不保证；用 `dump` 先看框架有没有暴露 role，再靠行级 `{row, value}` / `{row, option}` 兜底 |

## 先查可回放流程

- 先查 `.aitest/workflows/` 和 `.aitest/scenarios/`。`aitest run --suite .aitest/workflows --list` 会离线列出流程及其参数。命中后用 `run 路径 --param 名称=值` 或 MCP `run_scenario` 的 `params` 回放。
- 探索新页面时用 `find 关键词` 查可见控件。用 `options 字段` 看下拉候选，然后用 `select 字段 选项`；搜索式下拉用 `select {"字段":{"search":"关键词","option":"完整选项名"}}`。矩阵用 `find 行名` 获取 `group`、`row`、`column`，用 `checkbox` 设置明确的 `checked` 值。
- 表格用 `table 关键词` 查看当前渲染的匹配行，多表用 `table {"selector":"#companies","query":"关键词"}`。用 `paginate next`、`paginate prev` 或 `paginate 2` 翻页，然后用 `expect {"table":{"query":"关键词","matches":1}}` 验证。YAML 的异步翻页可直接设 `wait_for.table`。
- 常用控件用 `radio {"label":"渠道","option":"线上"}`、`switch {"label":"启用","checked":true}`、`hover {"text":"查看帮助","role":"button"}` 和 `press Escape`。用 `expect.radio`、`expect.switch`、`expect.tooltip` 验证。抓请求用 `network {"method":"GET","path":"/api/companies","status":200}` 筛选当前批次或 MCP 会话捕获的请求。
- 将已验证、值得重跑的动作和断言保存为 YAML。用 `parameters` 和 `${变量}` 替换企业、名称等测试数据。通用控件优先调用这些内置动作。只有内置定位失败时才考虑临时脚本，并保留失败原因。


## 什么时候用哪个命令

| 情况 | 命令 |
|---|---|
| 探索页面或表单 | MCP 用 `live_state` 获取状态，再用 `execute_until` 执行可预测的动作。CLI 用 `live --file <计划.yaml>` |
| 新功能、没测过 | `explore --menu <菜单名>` 定向观察，再按页面状态制定短计划 |
| **第二次测同一块功能** | `run <场景>` 或 `run --only <tag>` 直接回放受影响的路径 |
| 只看当前页或指定导航 | `explore --current` 或重复传 `--menu <实际名称>`。默认复用 `pages.json`，需要重采集时加 `--fresh` |
| 浏览器没起来 | `chrome`（自动定位并启动） |
| 浏览器没开目标页 | `open <url>`（开新页并接管） |
| 登录态/会话位置不清楚 | `env`（HOME / endpoint / profile / 上次接管的标签页） |
| 想知道"页面有没有变" | `run` 回放 `explored.yaml` |
| 获准白盒验证业务规则 | `contract` 挖规则 → 补 body → `run` |
| 黑盒验证规则 | `probe --matrix` 实验反推 → `run` |
| 稳定场景反复跑 | `run` 或 MCP `run_scenario` 一次执行整条路径，跨功能回归用 `run --suite` |
| 单步调试 | `act`。仅需保存图片证据时用 `shot` |
| 要看得更细的断言 | `suggest` 在现有场景上再生成一遍 |
| 需要绕过前端验证后端 | 获准接口测试时使用 `api`，不自动复用自定义鉴权头 |
| 拖拽/画布等 AI 探不到的交互 | `record`（人演示一遍，生成可回放骨架） |
| 换别的客户端/IDE | `mcp-serve` |

**排查失败顺序**：先看 report 里该步的 `requests`（发了什么、回什么）→ 再看 `errors/notifications`（前端提示）→ 最后看截图。
先分清是**产品问题**还是**探针问题**（元素没找到、时序没等够），别急着报 bug。


## batch 兼容已有脚本与混合命令

需要组合专用工具未覆盖的命令时用 `batch`。下一步取决于当前结果时，在分叉点结束本批次。

把下面的意图写入命令文件，再运行 `aitest batch --file <命令文件> --match <目标>`。

```text
# 注释只能独占一行；行尾注释会被当成参数
goto #/required-settings
select 所属部门 研发部
fill 编号 ORD-001
click 查询
open 张三 编辑
fillrow 折扣率 20
selectrow 折扣率 自定义
submit
expect error 请输入修改原因
expect no_write
cancel
api PUT /api/xxx/2 {"a":1}
requests
shot ".aitest/shots/20261119-102543-purchase-orders-readonly/step1.png" ".ant-table"
js <表达式>
```

**动作后怎么确认**：`expect` 就是确认手段。别用"act 完再 page_state"逐个确认——
一条 `expect error 请输入修改原因` 比整页回读便宜两个数量级；`batch` 的返回还会自带
一行状态（route / layer / 提示 / 写请求），够判断"这屏做完了没有"。

**长输出不再"悄悄截断"**：`js` 超 1500 字、`api` 超 600 字时打印
`…(truncated 1500/3002；全文 <临时目录>/aitest-full/xxx.txt)`，需要细节直接读那个文件；
`AITEST_FULL=1` 可关闭截断。


## 已知坑（都踩过）

- **行内校验不是 notification**：form 校验走 `.ant-form-item-explain-error`（`expect error`）；notification 只用于服务端错误。
- **`open` 后要等层稳定**：抽屉动画期间点按钮会落空（工具内已 `wait_layer`，自己写 JS 时要注意）。
- **rc-select 的 `role=option` 是隐藏无障碍列表**（宽 0、文本是索引）；按可见性过滤，真选项是 `.ant-select-item-option`。
- **抽屉会劫持表格**：`rows` 只统计页面表，层内表用 `layer_rows`；且只算**可见页签**。
- **自定义行布局（div 卡片式表单）也能读**：`dump` 会按"短标签 + 行内控件"配对，额外给出 `<标签>·选项1`（该行的下拉）；
  `probe --matrix` 同样能识别，不用再手写 JS 取字段。
- **antd `InputNumber` 不认 `element.value=` + `input` 事件**：必须真实键盘输入（`fill` 已内置，并回读校验）。
- `api` 按已观察到的 XHR/Fetch 精确路径匹配唯一来源。缺少唯一来源时，在 CLI 传 `--base`，在 YAML 或 MCP 传 `base`。每次调用发送一次请求并返回实际响应，浏览器凭据限同源。需要应用自定义鉴权时，优先走登录后的页面操作。
- **参数校验(400) 先于唯一性(409)**：验证"已存在"必须带完整合法字段，先从 `GET 详情` 取。
- **请求/响应形状常不对称**：创建传 `fields[]`，详情返回 `groups[].fields[]`。
- **窗口被遮挡时截图不更新**：DOM 与请求证据不受影响，视觉核对要把窗口放前台。
- **修改记录/操作日志删不掉**：这类写会永久留痕，先在预发确认可以接受。


## MCP

默认 `standard` 模式会在执行首行之前拒绝包含 `js` 的批次。`strict` 还限制批次命令并禁止独立写 API。客户端不能在工具参数中更改服务策略。检查 `metrics.policy` 核对模式、被拒次数和实际开始的 JS 命令数。

- 收到 401 或 403 时核对登录与角色。`network` 支持 `path`、`method`、`status`、`request_id` 和 `fields`，仅从已捕获响应获取指定 JSON 标量。`pending` 表示尚未完成读取，`not_captured` 说明没有匹配证据。不要把旧请求当成本次操作结果。
- 查询布局时用 `query_ui` 的 `selector` 配合 `include` 中的 `styles`、`bounds`、`attributes`、`text`。临时记录用有 `cleanup` 和 `verify_cleanup` 的场景，`test_data.recovery` 可选 `restore`、`delete` 或 `disable`。

授权的即时字段校验用 `field_validation {"field":"名称","cases":[{"value":"","expect":"required"},{"length":30,"expect":"valid"},{"length":31,"expect":"invalid"}],"restore":true}`。核对 `restore` 和实际写请求。`execute_until` 支持独立 `wait_for` 和 `route_not`。动态页面用默认 `live_frame {}` 优先看下拉、错误字段或弹窗区域，核对整页布局再取全图。

```bash
aitest mcp-serve     # stdio
```

MCP 探索先调用 `live_state {}`，再将已知动作合并到 `execute_until`。结果已有 `state` 和 `events`。后续传 `{"delta":true}` 或 `{"wait_ms":1500}`，自动续读。独立回放历史时才指定 `since`。`paused` 时先核对已执行的动作与写请求，避免重放。

- 用 `query_ui {"include":["fields","buttons","tabs","validation"]}` 直接查可见控件。需要值时把 `values` 加入 `include`，可传 `query` 按字段名过滤。默认选顶层弹窗或页面。
- 计划内 `check` 等待条件，`query_ui` 收集明细，从 `observations` 读取，合并可预测步骤。把多个字段写进一次 `fill` 或 `select`，按字段展开。`radio`、`switch`、`paginate` 可一起执行。预期触发校验时写 `{"click":"检查","wait_for":{"error":"金额无效"}}`，预期 HTTP 400 可在同一个 `wait_for` 里附 `response: {method: PUT, path_exact: /validate, status: 400}`。只有本步唯一请求和提示都匹配才通过。
- 点同名按钮时，先用 `table` 确定唯一行，再传 `{"actions":[{"click":{"text":"查看","row":"示例企业"},"wait_for":{"layer":true}}]}`。同名入口可用 `role`、`scope`、`context` 或整行 `row_exact` 限定。仍不唯一时停下核对。
- 只有页面需要视觉判断时才开启 `live_state {"vision":"stream"}`，直接调用 `live_frame {}` 自动等首帧，后续优先返回变化区域。`visual` 单独报告变化区域，`unchanged=true` 表示画面未变。仅在核对整页布局时传 `mode=full`，结束传 `vision=off`。只检查遮挡时先用 `layout`。
- 查请求用 `network`，别用 JS 猜接口或读取凭据。已有命令脚本或混合控件才用 `batch`。

- `act` 只在单步调试时用；它和 `batch` 的返回都**自带一行状态**（`route / layer / 提示 / 写请求`），
  所以**不要再 `act` 完跟一个 `page_state`**——那就是把 1 次往返变成 2 次。
- `page_state` 留给"需要表格内容 / 字段明细"的时候（它是整页 dump，大列表页 0.5s 级）。
- 稳定场景用 `run_scenario` 一次跑完，别用 `batch` 逐条重放。

接法见 README 的「接入 MCP」：DSH / Claude Desktop / Cursor 都用 stdio 启动 `aitest mcp-serve`；
DSH 里工具名是 `mcp__aitest__*`，批次动作建议把工具超时调到 180000ms 以上。
