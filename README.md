# aitest

让 agent 像人一样**看页面、点页面**的浏览器测试 CLI。

它不要求改造被测应用，也不需要你先写选择器：通过 CDP 接管**已登录的真实浏览器**，
以「意图」为动作单位（`open 张三 编辑`），以「结构化文本」为回读单位（列/行/字段/提示语），
并把每一步产生的请求、响应、截图挂成常驻证据。

[下载发行版](https://github.com/vpen66/aitest/releases/latest) · [MCP 配置](#接入-mcp) · [测试计划](references/planning.md) · [反馈问题](https://github.com/vpen66/aitest/issues)

## 从 GitHub 安装

需要 Python 3.10 或以上版本，浏览器测试需要本地 Chrome、Chromium 或 Edge。安装了 [uv](https://docs.astral.sh/uv/getting-started/installation/) 的用户可以直接运行以下命令。

```bash
uv tool install https://github.com/vpen66/aitest/releases/download/v0.2.0/aitest-0.2.0-py3-none-any.whl
aitest --version
aitest doctor --offline
```

也可以用 `pipx install` 加同一个下载地址，或下载 wheel 后在本地安装。如果工具目录尚未加入 PATH，运行 `uv tool update-shell` 后打开新终端。

### 首次体验

```bash
aitest chrome --url https://example.com
aitest attach --match example.com
aitest dump --match example.com
```

第一次使用只需确认能读到示例页面。测试实际业务时请使用获授权的测试环境，在独立浏览器中手动登录。不要把浏览器调试端口暴露到公网。运行第三方计划前检查其写入、清理、JS 和文件访问步骤。

### 让 AI 客户端使用

1. 在客户端添加本地 stdio MCP 服务，命令使用 `aitest` 的绝对路径，参数为 `mcp-serve`。macOS/Linux 使用 `command -v aitest` 查看路径，Windows 使用 `where.exe aitest`。
2. 下载 [Agent Skill](https://github.com/vpen66/aitest/releases/download/v0.2.0/aitest-skill-v0.2.0.zip)，将其中的 `aitest` 目录及其 `references/` 一并放入客户端的 skills 目录。首次安装前 `doctor` 显示 `skill_status: missing` 属于正常情况。
3. 重新加载客户端，尝试让 AI 只读分析当前页面并列出候选测试点。只使用 CLI 时可以跳过客户端配置。

下文 `examples/` 下的命令在[源码仓库](https://github.com/vpen66/aitest)根目录执行。

## 0.2 测试计划与质量报告

已有 YAML 继续用 `run`。要检查功能是否测全，可以从 [计划示例](examples/workflow/quality-plan.yaml) 开始，先离线展开并检查预期来源。

```bash
aitest doctor --offline
aitest plan examples/workflow/quality-plan.yaml

# 已接管授权测试页时，只读生成候选点，文件已存在会拒绝覆盖
aitest draft --out .aitest/feature-draft.yaml
# 对照需求，把可执行点写成 scenarios、rules 或 graph，保留未测项
aitest plan .aitest/feature.yaml
aitest execute .aitest/feature.yaml --out .aitest/reports --model local-agent
aitest trend --reports .aitest/reports
```

`execute` 生成测试点报告 `quality.md`、机器可读的 `quality.json`、疑似缺陷列表 `defects.md` 和各场景的步骤证据。计划执行率、计划通过率和高风险覆盖分别计算。`review` 表示有未通过或待核对的点，检查报告后再决定如何处理。受控的对比实验要保持模型以外的条件一致。日志和截图可能包含业务数据，默认仅在本地使用。

`budget_seconds` 为计划的可选时间预算，取正整数秒。时间用完后停止启动新场景，已开始的场景保留完整的回读和清理流程。

完整参数见 [计划、断言与诊断](references/planning.md)。默认依赖支持精确查询参数、JSON 路径、十进制与跨字段断言。完整的 JSON Schema 校验按需安装 `python3 -m pip install '.[schema]'`。普通场景中的写 API 需要明确声明 `mutates` 和恢复方案，`cleanup` 的默认接口成功条件是 2xx。重要场景用 `verify_cleanup` 精确核对恢复结果。网络唯一性和数量断言会观察完整超时窗口，建议按业务指定窗口。

如果保存时可能出现通知类型不匹配等问题，可以在该步骤增加 `on_failure_verify`，参数与 `verify_persistence` 相同。工具只在该步骤已经捕获写入且未通过时，在清理前尝试一次 GET。回查结果记录为 `matched`、`mismatch` 或 `unknown`，原始断言仍保留失败，不重发保存操作。

### 本地验证

```bash
python3 -m unittest discover -s tests -q
python3 tests/benchmark/run.py
```

基准使用临时本地 HTTP 订单页、内存记录和隔离的无头 Chrome。运行正常和预置缺陷两组用例，检查失败动作和诊断、写入后清理、真实 stdio MCP、短引用、两套浏览器身份和错误身份拦截。计时对照使用同一版引擎分别指定旧的 1.2 秒等待和默认自适应等待。基准报告保存在 `.aitest/reports/benchmark/`。结果反映给定测试用例的检测能力，未衡量大模型自主发现缺陷的比例。

## 心智模型

```
测试 = 期望 × 观测 求差

期望  ← 写在 scenario.yaml 里（来自契约 / PRD / 版本 diff / 黑盒实验）
观测  ← aitest 常量采集（DOM 语义 + 请求响应体 + 截图）
执行  ← 意图级动作（点 / 填 / 选 / 开行 / 提交），不是坐标原语
```

三条设计原则：

1. **意图级动作**：`open 张三 编辑`，而不是「计算坐标 → mousedown → mouseup」。
2. **结构化回读**：返回列 / 行 / 表单值 / 错误 / 提示语文本，不靠截图猜。
3. **证据常驻**：每个动作自动挂上「本步产生的请求 + 提示语 + 失败截图」。

已知路径由执行器在一次 CDP 连接内跑完。Agent 用 `batch` 探索未覆盖的分支，用 `run` 或 MCP `run_scenario` 回放整条场景。执行器根据页面和请求证据判断成败，遇到首个失败时把步骤、路由和证据交回 Agent。
## 快速开始

前置：Python 3.10+；一个 Chromium 内核浏览器（Chrome / Edge / Chromium / Brave 均可）。
macOS、Windows、Linux 用同一套命令。

```bash
# 1. 安装，得到 `aitest` 命令（Windows 用 py -m pip）
python -m pip install -e .
# 或者隔离安装：pipx install .

# 2. 起浏览器并打开目标站点（自动定位可执行文件，独立 profile 持久保存登录态）
aitest chrome --url https://<目标站点>

# 3. 在里面手动登录一次，之后一直复用；验证接管
aitest attach
```

不安装也能直接跑：`python aitest --help`（Windows 用 `py aitest`）。

`aitest chrome` 默认 profile 在 `<AITEST_HOME>/chrome-profile`
（Windows 即 `%USERPROFILE%\.aitest\chrome-profile`）。启动默认端口为 9222，也可用 `aitest chrome --port 0` 让 Chromium 分配空闲端口。
多个项目想共用一份登录态，用 `AITEST_PROFILE` 把 profile 固定到全局目录（如 `~/.aitest/chrome-profile`），`AITEST_HOME` 仍可按项目分开。
也可以自己起浏览器，关键是这两个参数：

```bash
<浏览器可执行文件> --remote-debugging-port=9222 \
  --user-data-dir="<AITEST_HOME>/chrome-profile" \
  --no-first-run --no-default-browser-check
```

- macOS：`/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`
- Windows：`%ProgramFiles%\Google\Chrome\Application\chrome.exe`（Edge 为 `msedge.exe`）
- Linux：`google-chrome` / `chromium`

profile 用持久目录，不要放系统临时目录：清理临时目录会连带丢掉登录态。

`aitest chrome` 启动失败会先读 Chrome 自己的日志（`<AITEST_HOME>/logs/chrome-*.log`）：
profile 不可写、上次崩溃留下的 SingletonLock、端口占用、子进程沙箱起不来都会直接说明，
不再统一报“15 秒内没等到 CDP”。profile 在启动前会做可写探测并清理已退出进程的残留锁；
如果 Chrome 的子进程沙箱在宿主沙箱里初始化失败，会自动加 `--no-sandbox` 重试一次并提示。
显式指定 `--profile` / `AITEST_PROFILE` 时会标出它不是默认 profile（登录态不共用）。

### 复用浏览器与登录态

```bash
export AITEST_HOME="$PWD/.aitest/home"                    # 会话缓存目录（写进 shell 配置）
export AITEST_PROFILE="$HOME/.aitest/chrome-profile"      # 登录态全机共用一份，不随项目复制
aitest env --offline                                      # 只读本地元数据，列出端点候选和来源
```

`AITEST_HOME` 不固定时，换 shell 或换目录就可能读到另一份 session，表现为"明明登录过却要重登"。不设 `AITEST_PROFILE` 时 profile 跟着 `AITEST_HOME` 走，每个项目会各起一份登录态。

连接命令优先使用 `--endpoint` 或 `AITEST_ENDPOINT`。两者均未设置时，自动检查上次会话、profile 的 `DevToolsActivePort`、macOS/Linux 上 Chromium 主进程声明的调试端口，最后兼容旧版的 `127.0.0.1:9222`。`--match` 会从候选浏览器中查找目标标签页。多个自动发现的进程同时匹配时，用 `--endpoint` 指定其中一个。Windows 上手动启动且未被 aitest 记录的固定端口，用 `--endpoint` 指定。

`aitest env` 会实际验证连接。若显示当前进程没有权限访问调试端口，可直接让宿主放行最终那条 `aitest batch --file …` 或 `aitest run …`。连接和步骤会在同一次调用中完成。

**登录态只在浏览器进程活着时有效**：token 存在 `sessionStorage` 的应用（不少管理端），
浏览器一退出就丢，profile 里的 cookie 也救不回来。所以一个会话只起一次浏览器、别随手重启；
真崩了先 `aitest env` 看上次接管的标签页 URL，再用 `aitest open <同一个 URL>` 复原。

想直接让 agent 自己测，或接进 DSH / Claude Desktop / Cursor：见
[作为 Agent Skill 使用](#作为-agent-skill-使用) 与 [接入 MCP](#接入-mcp)。

## 命令一览

| 命令 | 用途 |
|---|---|
| `aitest attach` | 接管浏览器并打印当前页 |
| `aitest open <url>` | 开新标签页并接管（没有目标页时用） |
| `aitest chrome [--port 0] [--url ...] [--no-sandbox]` | 定位并启动带调试端口的浏览器（跨平台）；失败时打印 Chrome 日志与原因 |
| `aitest env` | 打印会话/登录态位置：HOME、endpoint、profile、上次接管的标签页 + 可复制的 export 行 |
| `aitest dump [--json]` | 结构化回读当前页面 |
| `aitest act <click\|fill\|select\|goto> ...` | 执行单个动作（**只用于调试**；一屏动作用 `batch`） |
| `aitest batch [--file <路径>]` | 从 UTF-8 文件或 stdin 读多行命令，一次连接连续执行 |
| `aitest env [--offline]` | 检查浏览器连接，或离线查看发现的候选与来源 |
| `aitest find <关键词>` | 查当前页面或弹层的可见控件，返回少量结构化命中 |
| `aitest options <字段> [--search 关键词]` | 打开下拉，查看当前渲染的候选项 |
| `aitest explore [--menu 菜单名 \| --current] [--deep] [--open-action 控件名]` | 走查指定菜单或当前页，发现控件并记录认可的弹层入口 |
| `aitest run <scenario.yaml> [--report r.md] [--shots 目录] [--only tag]` | 跑场景，出报告；`--only` 只跑某个 tag 块 |
| `aitest run --suite <场景目录> [--report 报告目录]` | 一次跑一目录，任何一条失败就非零退出 |
| `aitest generate <规则.yaml> --out <套件目录>` | 复用动作，生成带来源和覆盖路径的普通场景 |
| `aitest run --suite <目录> --changed <Git 基准> [--list]` | 按改动选测，`--list` 离线预览 |
| `aitest run --suite <目录> --workers <配置.yaml>` | 在独立浏览器与测试数据上并行回归 |
| `aitest suggest <scenario.yaml>` | 在现有场景上再生成一批候选断言 |
| `aitest probe [--matrix] [...]` | 黑盒探测：边界值矩阵反推字段规则 |
| `aitest contract --repo <后端仓库> [...]` | 从 Java/Spring 代码推导语义断言候选 |
| `aitest record --out .aitest/discovery/recordings/<名> --feature <名>` | 人演示一遍，生成可回放骨架 |
| `aitest api <METHOD> <path> [--body JSON]` | 指定或按精确路径解析来源后调用接口 |
| `aitest shot [路径] [--selector CSS]` | 截图（可只截某个元素） |
| `aitest clean [--older-than 天数 \| --run-id 编号] [--apply]` | 预览或清理项目的截图和临时文件 |
| `aitest mcp-serve` | 以 MCP server 方式运行（stdio） |

`--endpoint`（省略时自动发现）和 `--match`（按 url/title 子串选标签页）
是全局参数，写在子命令前后都行。

## 查控件并复用流程

遇到新页面时，可以在同一个 `batch` 或 MCP 会话里按字段名定位和操作。

```text
find 企业
options {"label":"企业","limit":5}
select 企业 示例企业
find 交货方式
checkbox {"group":"创建采购订单","row":"交货方式","column":"必填","checked":true}
expect {"checkbox":{"group":"创建采购订单","row":"交货方式","column":"必填","checked":true}}
```

`options` 展开下拉，随后可直接 `select`，或者用 `esc` 关闭。它只列出当前渲染的候选项。远程搜索或虚拟列表可用 `select {"企业":{"search":"关键词","option":"完整选项名"}}`。同名可点选项会报歧义。

把跑通的流程存入 `.aitest/workflows/`。YAML 用 `parameters: [company]` 声明输入，步骤用 `select: {企业: '${company}'}` 引用它。`checkbox` 写目标状态，`expect.checkbox` 查询目标状态。共用动作可用 `includes` 拆进 `_` 开头的片段。

```bash
aitest run --suite .aitest/workflows --list
aitest run .aitest/workflows/required-settings.add-prepare.yaml --param 'company=示例企业'
```

MCP 提供 `find`、`options`，`run_scenario` 的 `params` 为参数映射。写流程继续使用 `mutates`、`rollback` / `cleanup` 和原有的写入门禁。

### 常用页面工具

| 命令 | 作用 |
|---|---|
| `table 示例企业` | 搜索当前渲染的表格行，返回列名、总行数、命中行数和样本。多张表用 `table {"selector":"#companies","query":"示例企业"}`。 |
| `paginate next` / `paginate prev` / `paginate 2` | 翻页或点指定页码。支持 Ant Design、Element Plus 和有分页语义的导航。自定义分页器用 `paginate {"target":"next","selector":"#pager"}`。 |
| `radio {"label":"渠道","option":"线上"}` | 按组名和选项名选择单选项。 |
| `switch {"label":"启用","checked":true}` | 将开关设为目标状态。已达到目标状态时跳过点击。 |
| `hover {"text":"查看帮助","role":"button"}` | 将鼠标移到控件上，可接 `expect tooltip 由系统计算`。 |
| `press Escape` / `press ArrowDown` / `press Shift+Tab` | 将按键发给当前焦点。 |
| `network {"method":"GET","path":"/api/companies","status":200}` | 筛选已捕获的请求，返回路径、状态码、耗时和网络错误。`path` 精确匹配，不含查询参数。 |

表中的命令可直接写进 `batch`。单步可用 `aitest table 示例企业`、`aitest act paginate next`，其余控件动作也通过 `act` 调用。MCP 可直接调用 `table` 和 `network`，或把控件配置放进 `act.spec`。`network` 的采集范围从当前批次或 MCP 接管时开始。

保存为 YAML 后，可用状态条件等待翻页完成，也可用 `expect.radio`、`expect.switch` 或 `expect.tooltip` 验证交互结果。

```yaml
steps:
  - paginate: next
    wait_for: {table: {query: 示例企业, matches: 1}}
  - hover: {text: 查看帮助, role: button}
    expect: {tooltip: 由系统计算}
```

## 第二次测试：护栏 + 增量

第一次摸底后，日常迭代优先回放改动相关场景。跨功能回归时再跑整个套件。

```bash
aitest run .aitest/scenarios/po.create-button.yaml --only create # 只跑这次新增的块
aitest_run_id="$(date +%Y%m%d-%H%M%S)-suite"
aitest run --suite .aitest/scenarios \
  --report ".aitest/reports/$aitest_run_id/suite.md" \
  --shots ".aitest/shots/$aitest_run_id"
```

- **护栏绿** → 列/页签/筛选/字段都没变 → 第一次的 `pages.json` 和场景可直接续用，
  **不要重跑 `explore`**。
- **护栏红** → 只有红的那几条要重新摸，别整页再来。

真要重新摸时**默认就是增量**，只摸新增和变化的路由（不需要额外参数）：

```bash
aitest explore --out .aitest/discovery --feature purchase-orders --menu 采购订单
aitest explore --out .aitest/discovery --feature purchase-orders --menu 采购订单 --fresh
```

增量模式比较页签、筛选项、列、按钮和深度走查发现的控件。结构相同就续用上次记录，
本次没访问到的路由仍保留在 `pages.json`。`--fresh` 重新采集，并重置该目录的上次记录。
抽屉内部的变化需要实际打开抽屉才能看见。

### 在新站点发现和记住弹层入口

`explore` 默认记录当前页，并列出导航候选。用可重复的 `--menu` 指定要点的导航项，
支持菜单、同源导航链接和页签。路径、查询参数、Hash 路由以及可观察的同 URL 页签变化都可记录。

打开要测的页面。`--current` 直接从当前页开始，适合没有标准菜单的站点。
`--deep` 按可见按钮、链接、ARIA 名称和标题列出操作候选，每张表取第一条可见数据行。
例如在一个新站点发现 `Inspect record`，确认它打开一个弹层：

```bash
aitest explore --current --deep --out .aitest/discovery/example
aitest explore --open-action 'Inspect record' --out .aitest/discovery/example
```

入口在当前页唯一匹配时才尝试。成功打开、读回字段并关闭弹层后，将入口和字段写入 `pages.json`。
默认用 Esc 关闭，也可在确认入口时传 `--close-action 'Back to list'` 指定弹层内的关闭控件。后续 `--deep` 在同一页面沿用记录。页面结构变化时，通过实时控件匹配重新核验；
名称或控件信息变化、出现同名项时，提示重新确认。同一产物目录对应一个站点。

打开或关闭弹层期间观察到疑似写请求会停止走查。网络观察发生在操作之后，请在测试环境确认入口。
首次发现的候选由测试人员选择。自动生成的 YAML 用于验证页面结构，弹层字段可以在 `pages.json` 查阅。

## 从业务规则生成并运行回归

Agent 从已确认的需求或接口契约确定 `source` 与预期，把已验证的操作登记到 `actions`，每条 `rule` 用 `use` 选择动作。`with` 为 `{{参数名}}` 提供值，完整占位符会保留 YAML 类型，`${变量}` 则留给执行时的数据。`cases` 可覆盖每个用例的参数或动作。`boundary` 用 `param`、`operator`、`threshold`、`step` 和 `accept`／`reject` 参数生成边界下方、等于边界和上方三条用例。十进制边界以字符串传给动作。

[采购草稿示例](examples/workflow/purchase-rules.yaml)包含三条 API 边界场景和一条浏览器提示场景，里面的接口、数据与契约是演示值。用真实需求和授权测试环境的值替换后运行。

```bash
aitest generate examples/workflow/purchase-rules.yaml --out .aitest/generated/purchase
aitest run --suite .aitest/generated/purchase --changed HEAD --list
aitest run --suite .aitest/generated/purchase --report .aitest/reports/purchase
```

生成目录专用于一份规则套件。生成器可以更新带生成标记的同名文件，遇到手写文件或计划外旧场景会报错，防止覆盖和误跑。每条规则的 `covers` 声明它覆盖的 Git 仓库相对路径，可用 glob。`--changed` 从当前目录所在仓库比较 `HEAD` 与基准的共同祖先到当前工作树，也看未忽略的未跟踪文件。未声明 `covers` 的场景照跑，未映射改动或无效映射会回退全套件。共享配置和公共逻辑可留作全量触发，避免用一个宽泛通配符吞掉它们。支持叠加 `--only`。

### 为并行套件配置 worker

复制 [worker 配置示例](examples/workflow/workers.yaml)。为每个 worker 准备独立 Chrome profile 和调试端口，分别登录隔离测试账号或工作区，打开可唯一匹配的标签页。使用 `guard.text` 或精确 `guard.field` 指向页面上能区分身份的值。并行前会核对 Chrome 实例、匹配标签和账号或工作区标记。

```bash
aitest run --suite .aitest/generated/purchase --workers .aitest/workers.yaml --list
aitest run --suite .aitest/generated/purchase --workers .aitest/workers.yaml \
  --report .aitest/reports/purchase --shots .aitest/shots
```

- 仅 `parallel: true` 的场景进入 worker，并行场景之间应没有顺序依赖。其他场景在普通 `--endpoint`／`--match` 连接上按文件顺序串行执行，并在并行批次之间形成边界。
- 写场景声明 `mutates: true`、`cleanup` 或 `rollback`，并用 `worker_vars` 列出决定测试数据归属的变量。每个 worker 为这些变量提供不同的值，并覆盖场景默认变量。运行时还会注入每条用例独有的 `${aitest_run_id}`，可用于新建数据的标记。请让 worker 使用互不重叠的数据，并在一次套件运行期间独占这些标签页。
- 并行场景的截图按运行和场景分目录。出现回滚失败、清理失败或非预期写入时，对应 worker 停止领取新用例。输出包含运行编号、各场景结果和失败位置。

## batch：默认工作方式（一屏一次）

**一屏动作写成一个 batch 一次跑完**，而不是一个动作一次往返。原因很直接：一次往返 =
一次模型思考（10–20s），而工具执行一步只要 1–2s —— 往返次数才是总耗时的主因。
判据是"下一步要不要看结果才知道怎么点"：不要，就全塞进一个 batch；要，只在分叉点拆两个。

在需要审批的宿主中，把下面的意图写入 UTF-8 文件，用 `aitest batch --file <命令文件> --match <目标>` 运行。下方 stdin 示例适合人工终端。

```bash
aitest batch <<'EOF'
# 注释行以 # 开头，执行时跳过；不要把注释放到命令行尾
goto #/orders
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
shot step1.png ".ant-table"
js <表达式>
EOF
```

动作后确认靠 `expect`，不要"`act` 完再 `page_state`"逐个确认：整页回读在大列表页是 0.5s 级，
而 `expect error …` 通常只要几百毫秒，还能直接当断言复用。

逐行含义：

| 行 | 作用 |
|---|---|
| `goto #/orders` | 按路由或菜单/页签名跳转 |
| `select 所属部门 研发部` | 下拉，按 label 定位 |
| `fill 编号 ORD-001` | 输入框 |
| `open 张三 编辑` | 在含「张三」的行里点「编辑」 |
| `fillrow 折扣率 20` | 行内填：给「折扣率」所在行的第一个输入框赋值 |
| `selectrow 折扣率 自定义` | 行内选：给「折扣率」所在行的下拉选值 |
| `submit` | 点顶层抽屉/弹窗里的 保存/确定 |
| `expect error 请输入修改原因` | 断言行内红字 |
| `expect no_write` | 断言本批没有写请求 |
| `api PUT /api/xxx/2 {"a":1}` | 直连接口 |
| `requests` | 打印本批请求（`requests full` 打全量） |
| `shot step1.png ".ant-table"` | 只截某个元素；不给选择器就整屏 |
| `js <表达式>` | 逃生口 |

可用命令：`goto` `click` `fill` `fillrow` `select` `selectrow` `open` `submit` `cancel` `esc`
`sleep` `wait` `shot` `api` `requests` `js` `console` `expect` `dump` `files <scenario.yaml>`。
参数含空格时用引号包住（Windows 路径常见）：`shot "C:\shots\step 1.png" ".ant-table"`。

长输出不会静默丢失：`js` 超 1500 字、`api` 超 600 字时打印
`…(truncated 1500/3002；全文 <临时目录>/aitest-full/xxx.txt)`，需要细节直接读那个文件；
`AITEST_FULL=1` 关闭截断。

## 场景文件

```yaml
name: 列表-必填校验-只读回归
source: auto          # auto=观测 / contract=代码推导 / probe=黑盒实验（会显示在报告里）
mutates: false
steps:
  - goto: "#/orders"
  - expect: {columns: [编号, 名称], rows: 1}
  - filter: {编号: ORD-001}        # 批量填筛选条件后自动点「查询」
  - expect: {rows: 0}
  - expect: {request: {method: GET, path: /api/v1/orders, query: keyword}}
  - open: {row: 张三, action: 编辑}
  - expect: {field: {备注: {required: true}}}
  - submit
  - expect: {error: 请输入备注}
  - expect: {no_write: true}
  - cancel
```

```bash
aitest_run_id="$(date +%Y%m%d-%H%M%S)-purchase-orders-readonly"
aitest run .aitest/scenarios/purchase-orders.readonly.yaml \
  --report ".aitest/reports/$aitest_run_id/purchase-orders.readonly.md" \
  --shots ".aitest/shots/$aitest_run_id"
```

### 步骤

| 步骤 | 说明 |
|---|---|
| `goto` | `#/路由` 或菜单 / 页签名 |
| `click` | 按可访问名点；支持 `{text, role, row, scope}` |
| `open` | `{row, action}`：在指定行里点按钮 |
| `fill` / `select` | `{字段: 值}`，按 label 定位；行级用 `{row, value}` / `{row, option}` |
| `filter` | 批量填筛选条件后自动点「查询」 |
| `submit` / `cancel` / `esc` | 在顶层抽屉/弹窗里找按钮 |
| `api` | 直连接口，`{method, path, body, expect_status, expect_body}` |
| `wait` / `shot` / `dump` | 等待、截图、回读 |
| `expect` | 断言，见下表 |

### 断言

| 键 | 含义 |
|---|---|
| `columns` / `rows` | 页面表格的列（全包含）与行数 |
| `layer_rows` | 抽屉/弹窗里的表格行数（只算当前可见页签） |
| `route` / `text` | 路由或正文包含 |
| `no_text` | 正文不再包含（删除、清空后核对） |
| `field` | `{字段: {required: true, value: x, error: 文案}}` |
| `notification` / `message` / `error` | 右上角通知 / 轻提示 / 表单红字 |
| `request` | 匹配已观测到的请求，支持 `method`、`path`、`path_exact`、`query`、`body_contains` |
| `response` | 匹配已完成的请求，可加 `status` 和 `response_contains`。`path_exact` 只比较路径部分 |
| `write` / `no_write` | 本步是否产生了写请求 |

### 等到业务条件就继续

在动作旁声明 `wait_for`，执行器立即检查条件，未满足时短间隔回读，最长等 `timeout` 秒。多个条件都满足后进入下一步。`no_write: true` 则等待观察窗结束，以捕捉延迟发送的请求。

```yaml
- select: {供应商: {option: 测试供应商, search: 测试}}
- upload: {label: 凭证, file: .aitest/fixtures/receipt.png}
  wait_for: {response: {method: POST, path_exact: /api/files/upload, status: 200}}
- click: {text: 保存, role: button}
  wait_for: {response: {method: POST, path_exact: /api/orders, status: 200}}
  capture: {order_id: id, order_no: data.order_no}
  timeout: 8
- goto: '#/orders/detail?id=${order_id}'
  wait_for: {text: '${order_no}'}
```

上传路径相对当前工作目录，可选 `selector` 来消歧。`click.ready_timeout` 控制等待按钮可点击的上限。`capture` 从小于等于 3,000 字符的 JSON 响应中提取标量，点分隔嵌套字段，随后可用 `${变量}` 引用。静态输入放在场景 `vars`。报告区分动作和观测耗时。

`run` 和 `batch` 默认首错即停。`--keep-going` 适用于相互独立的动作。依赖 `wait_for` 的场景或带检查点的场景仍会在阻断步骤处停止。

### 上传测试图片

场景可以用 `upload.image` 在本地生成临时图片，再选入上传控件。按页面行为配置 `wait_for`，例如等待上传响应或附件预览出现。
页面如果选中文件就向服务端上传，场景要按写操作配置 `mutates: true` 和 `rollback` 或 `cleanup`。

```yaml
- upload: {label: 凭证, image: {format: jpg, width: 800, height: 600}}
  wait_for: {response: {method: POST, path_exact: /api/files/upload, status: 200}}
```

`image: {}` 默认生成 640 × 640 的 PNG。支持 `png`、`jpg`、`jpeg`，宽高各为 1–4096 像素。`file` 与 `image` 二选一。生成的图片保存在系统临时目录，供本机浏览器读取。

只需生成图片时，用 `aitest fixture-image --format jpg --width 800 --height 600` 获取绝对路径。MCP 的 `fixture_image` 同样支持这些参数，并返回带 `path` 和 `bytes` 的 JSON。可把返回的路径用于 `batch` 的 `upload "凭证" "绝对路径"`。

### 断点恢复

场景提供能够核对账号或工作区的 `resume_guard` 页面条件，然后使用 `--journal ".aitest/journals/$aitest_run_id.json"`。每次新运行使用新编号。连接中断后在同一站点和账号下以同一场景及参数加 `--resume`，已确认步骤会跳过。

- `pause: {reason: ..., resume_when: {text: '${order_no}'}}` 声明需要外部动作的关口，通过页面条件才能续跑。
- 上次动作是否完成不明确时，执行器留在 `PAUSED`。可用 `recover_when` 核对当前页面中的唯一业务标识，核对成功后跳过这条动作。对响应中才产生的业务标识，若中断前未能确认该步骤，执行器继续暂停，避免重复提交。
- 正常结束执行 `cleanup`。回滚或清理过程中断后需核对测试数据状态并开始新运行。CLI 退出码 `0` 为通过，`1` 为失败，`3` 为暂停。MCP 可直接传结构化 `scenario`，失败带 `isError`，暂停返回 `paused` 和检查点。

隐藏标签页默认启用 CDP 焦点模拟以改善交互响应。测试本身依赖隐藏状态时设置 `AITEST_EMULATE_FOCUS=0`。

### 回滚门禁

```yaml
mutates: true
steps:
  - api: {method: PUT, path: /api/.../2, body: {...}, expect_status: 200}
    rollback:
      - api: {method: PUT, path: /api/.../2, body: {...原值}}
# 或者场景级：
cleanup:
  - api: {method: POST, path: /api/.../2/status, body: {status: ENABLED}}
```

`mutates: true` 但既没有 `rollback` 也没有 `cleanup` → **拒绝执行**；
`--allow-irreversible` 可强制，报告里会标出「不可回滚残留」。

### includes：把"已经跑通的前置"抽成片段

```yaml
# .aitest/scenarios/_po-list-ready.yaml   —— 一开头就是 _ 不会被 --suite 当场景跑
steps:
  - goto: "#/purchase-orders"
  - wait: 1.5
  - expect: {columns: [订单号, 供应商, 订单金额], rows: 10}
```

```yaml
# .aitest/scenarios/purchase-orders.create-button.yaml
name: 采购订单-新增按钮
includes: [_po-list-ready.yaml]      # 相对本文件；可多层嵌套，循环引用会直接报错
steps:
  - click: 新增
  - ...
```

`mutates` 取并集，被引用片段的 `cleanup` 会一起带上；展开后的步骤就是一份普通场景。

### tag 与 --only：只跑这次新增的那一块

```yaml
steps:
  - expect: {route: "#/purchase-orders"}   # 第一个 tag 之前：不论 --only 什么都跑
  - tag: create                            # 开一个块，后续步骤都归它
  - click: 新增
  - expect: {text: 新增采购订单}
  - tag: export
  - click: 导出
```

```bash
aitest run purchase-orders.create-button.yaml --only create   # 前置 + create 块
```

`--only` 是**按块**过滤，不是按行：块里的断言会跟着块一起跑或一起跳过，不会出现
"跳过了点击、断言却还在等抽屉"的假失败。报告里会写明跳过了多少步。

## 从零到一条回归

两条路都从同一个起点（接管浏览器）开始，第 2 步起分叉：

```bash
# 0. 接管已登录的浏览器
aitest attach

# 1. 先让工具自己走一遍：页面结构 + 真实接口 + 页面级回归
aitest explore --current --out .aitest/discovery --feature purchase-orders --deep

# ── A. 有代码（白盒）：从仓库里读「应该是什么」
aitest contract --repo <后端仓库> --out .aitest/contract/purchase-orders \
                --filter "(order|account)/" \
                --pages .aitest/discovery/pages.json

# ── B. 没代码（黑盒）：靠实验反推「实际拦了什么」
aitest probe --matrix --open 新增 --submit 保存 --feature <功能名> --route "#/<路由>"

# 2. 按「测试产物目录约定」试跑候选场景，确认后保存进 .aitest/scenarios/
```

| 情况 | 命令 |
|---|---|
| 新功能、没测过 | `explore` 先摸清结构 |
| 浏览器没开目标页 | `open <url>` |
| 想知道「页面有没有变」 | `run` 回放 `explored.yaml` |
| 有代码：验证业务规则 | `contract` 挖规则 → 补 body → `run` |
| 没代码：验证规则 | `probe --matrix` 实验反推 → `run` |
| 一次性临时操作 | `batch` 手打几行 |
| 操作组件（下拉/日期/树） | `component {kind, label, value}`，走组件配方；`inspect` 看命中了哪份配方 |
| 给新组件学一份配方 | `lab --label 控件 --component select --draft` 出草案 → 补 steps → `lab ... --component library/name --value 值` 验证 |
| 批量学组件库文档 | `lab --learn --url <文档页> --component select,cascader,date-picker --limit 2 --out .aitest/learned` |
| 看哪些组件没适配 | 场景失败时看 `.aitest/learn-queue/`（自动记录 miss 的结构和原因） |
| 单步动一下 / 截一张图 | `act` / `shot` |
| 需要绕过前端验证后端 | `api` 直连（复用页面 token） |
| 拖拽/画布等 AI 探不到的交互 | `record`（人演示一遍） |
| 换别的客户端 / IDE | `mcp-serve` |

组件配方放在 `aitestlib/components/recipes/<库>/<组件>.yaml`：识别特征（role/class/aria）+ 语义步骤
（open/expand/type/pick/press/close）+ 校验（verify）；加一个组件不用改 Python，加一份 YAML 即可。
用户目录 `~/.aitest/components/recipes/` 可以覆盖基线配方。

`contract` 只解析 **Java/Spring**（校验注解、`throw new XxxException`、`*_MESSAGE` 常量、路由常量类）；
其它语言走黑盒 `probe`。`contract` 的路径补全**必须带 `--pages`**——只靠静态路由常量类，很多路径拼不出来。

### 期望从哪来

| 类型 | 例子 | 来源 | 自动？ |
|---|---|---|---|
| **观测型** | 列名、行数、必填标记、请求参数、提示语原文 | 当前实测值 | ✅ `explore` / `suggest`，带 `# [auto]` |
| **语义型** | 提醒 < 阻塞、处理方式唯一、编辑不改归属 | 有代码：后端代码/文档/diff；没代码：黑盒探测 | ✅ `contract` 挖候选 / `probe` 反推 |

`[auto]` 只证明「和刚才一样」，**不证明业务对错**——从现状反推期望，会把 bug 冻结成期望。

语义断言优先用**负向请求**：期望被拒 ⇒ 零写入，所以唯一性、金额区间、长度上限、枚举合法性
这些「只能在服务端证明」的规则，既安全又可重复。

## 黑盒探测（probe）

```bash
aitest probe --matrix --open 新增 --dry-run
aitest probe --matrix --open 新增 --submit 保存 --feature order --route "#/orders"
aitest probe --field 金额 --open 新增 --submit 保存 --values ",0,-1,1.234,abc"
```

候选值由控件类型和 HTML 约束产生。提交使用显式指定的 `--submit`。浏览器对目标字段发出
`invalid` 事件时记录浏览器校验。HTTP 状态、字段报错、提示文案和弹层关闭分别记录。
看到请求或结果不明时暂停整轮。候选值可能被站点接受并产生写入，执行提交请使用授权测试环境。
矩阵输出 `*.probe.json` 保存观察证据。有明确的浏览器校验证据时，`*.probe.yaml` 给出字段校验草稿。

## 精确回放与接口来源

录制保留按钮原名、角色和作用域，同名时也可以用 `selector`、`row` 或 `context` 缩小范围。
`context` 依次指定同源 iframe、开放 Shadow DOM 宿主或页面内的容器。录制遇到点击时将草稿
标记为可能写入，适用 `run` 现有的回滚检查。筛选步骤可以指定实际按钮，省略 `apply` 时只填写字段。

```yaml
steps:
  - filter:
      fields: {Region: South}
      apply: {text: Appliquer, role: button, scope: page}
  - click: {text: Inspect, role: button, context: ['#embedded'], strict: true}
```

`api` 按已抓到的 XHR/Fetch 精确路径解析唯一的 HTTP(S) 来源，也可明确提供 `--base`。
每次调用只发一次请求，返回实际响应，浏览器凭据限同源。需要应用自定义鉴权的流程可走登录后的页面动作。

## 定位策略与支持边界

优先级：**ARIA/role + 可访问名** → `label[for]` → 框架适配器（antd 的 `.ant-*`）。
所以同一套命令在 antd / Element Plus / 自研组件上大体都能用；antd 只是「更准一点」。

| 层 | 支持到什么程度 |
|---|---|
| DOM 定位 | 先走 ARIA（`role` / `aria-label` / `label[for]`），再退框架类名 |
| 组件库 | **antd** 一等（抽屉/弹窗/表格/表单/下拉/消息）；**Element Plus** 已并入同一套选择器 |
| 控件文案 | 回放按实际名称或用户指定的定位符。旧版裸 `submit`、`cancel` 和平铺 `filter` 仍有兼容词表 |
| 嵌入式 UI | 点击、字段发现与常见输入支持同源 iframe 和开放 Shadow DOM。跨域 iframe、封闭 Shadow DOM 和纯 Canvas 需要独立适配 |
| 后端代码推导（`contract`） | 只解析 Java/Spring；其它语言走黑盒 `probe` |
| 私有组件库 | 不保证；先 `dump` 看有没有暴露 role，再靠行级 `{row, value}` 兜底 |

**不适用**：像素级视觉回归（用截图 diff 工具）、压测、需要多用户并发的场景。

## 产物与本地状态

项目内的路径和命名以 [aitest skill 的测试产物目录约定](references/environment.md#测试产物目录约定) 为准。CLI 从被测项目根目录运行。MCP 的 `run_scenario` 支持 `report`、`shots` 和 `journal`，分别指定报告文件、截图目录和检查点文件。

| 路径 | 内容 |
|---|---|
| `<AITEST_HOME>/session.json` | 上次接管的标签页（`--endpoint` / `--match` 覆盖） |
| `<AITEST_PROFILE>`（默认 `<AITEST_HOME>/chrome-profile/`） | 持久浏览器 profile（登录态在这里） |
| `<系统临时目录>/aitest-full/` | 被截断长输出的全文（`tempfile.gettempdir()`） |

先验是**可读可改的 JSON/YAML**，不是黑盒快照；换项目时「点一遍」就能拿到同等速度。

### 多站点：每个网站一个产物目录

在同一个项目目录里测多个网站时，产物默认都落在 `.aitest/`，`pages.json` 和同名场景会互相覆盖。登记站点后，每个网站有自己的 `.aitest/sites/<站点>/`：

```bash
aitest site add b2b-enterprise --origin https://enterprise.example.com
aitest site add b2b-admin      --origin https://admin.example.com
aitest site use b2b-enterprise     # 设为默认站点（写进 .aitest/aitest.json）
aitest site current                # 打印当前产物根，可直接 $(aitest site current)
aitest site list                   # 各站点的 origin、产物数量、旧布局残留
```

产物根按这个顺序确定：

1. `--site <站点>`（或 `AITEST_SITE` 环境变量）
2. 当前接管页面的 origin 命中 `aitest.json` 里登记的站点
3. `aitest.json` 的 `default_site`
4. 都没有 → 沿用 `.aitest/`，老行为不变

显式指定站点、而页面 origin 与该站点登记的不一致时直接报错，避免把 B 站的产物写进 A 站；确实要写就加 `--allow-site-mismatch`。`.aitest/aitest.json` 由 `site add` / `site use` 维护：

```json
{
 "default_site": "b2b-enterprise",
 "sites": {
  "b2b-enterprise": {"origin": "https://enterprise.example.com"},
  "b2b-admin": {"origin": "https://admin.example.com"}
 }
}
```

已经存在的扁平 `.aitest/` 不会自动搬动：`aitest site migrate <站点名>` 先预览，加 `--apply` 才移动，`home/` 与浏览器 profile 不在迁移范围。登录态不分站点：`AITEST_HOME` / `AITEST_PROFILE` 仍是全机一份，不同域名在 Chrome 里天然隔离。

### 清理测试产物

在被测项目根目录运行 `aitest clean`，或传 `--project` 指定项目根目录。默认预览修改时间满 7 天的 `.aitest/shots/` 图片和 `.aitest/tmp/` 文件。列表会显示各文件路径、大小和合计。

```bash
aitest clean
aitest clean --older-than 14 --apply
aitest clean --run-id 20261119-102543-purchase-orders-readonly
aitest clean --run-id 20261119-102543-purchase-orders-readonly --apply
```

`--run-id` 按目录名精确匹配已结束的一轮，适合用完就清理。`--older-than 0` 可预览所有符合范围的文件。确认后加 `--apply` 删除。`--include-evidence` 可把 `.aitest/reports/<运行编号>/evidence/` 纳入同一范围。清理默认覆盖 `.aitest/` 和 `.aitest/sites/*/`，`--site <站点>` 可只清一个站点。清理会保留报告正文、可回放场景、固定样本、检查点和浏览器登录态。需要长期留作问题证据的截图可另存到报告下的 `evidence/`，默认会保留。

## 环境变量

| 变量 | 作用 |
|---|---|
| `AITEST_HOME` | 会话缓存目录，默认 `~/.aitest`（Windows：`%USERPROFILE%\.aitest`）；只读 HOME/沙箱下设为可写目录 |
| `AITEST_PROFILE` | Chrome profile 目录，默认 `<AITEST_HOME>/chrome-profile`；指向 `~/.aitest/chrome-profile` 可让所有项目共用登录态 |
| `AITEST_ENDPOINT` | 固定 CDP 端点，命令行 `--endpoint` 优先 |
| `AITEST_SITE` | 产物站点名，等价于 `--site`；未设置时看 `.aitest/aitest.json` 和页面 origin |
| `AITEST_BROWSER` | 浏览器可执行文件路径，`aitest chrome` 会用它，跳过自动查找 |
| `AITEST_FULL` | 设为非空关闭长输出截断（CI/本地调试用） |
| `AITEST_DEBUG` | 打开场景执行的额外调试输出 |

`AITEST_HOME` / `AITEST_PROFILE` / `AITEST_ENDPOINT` 建议写进 shell 配置固定下来（`aitest env` 会直接打印这三行）：
换 shell 或换目录时若指向不同 HOME，会读到另一份 session，表现为"明明登录过却要重登"。

## 三种用法：CLI / Skill / MCP

| 用法 | 谁在驱动 | 入口 | 适合 |
|---|---|---|---|
| **CLI** | 人 | `aitest attach` / `batch` / `run` | 手动排查、脚本、CI |
| **Skill** | agent 按手册自主操作 | 把 `SKILL.md` 和 `references/` 一起安装 | 「帮我测一下这个页面」 |
| **MCP** | 客户端把动作当工具调 | `aitest mcp-serve`（stdio） | 在 DSH / Claude Desktop / Cursor 里直接点页面 |

三者共用同一个浏览器会话和同一份实现。Skill 不提供新能力，只是把「先 dump 一次、
一屏一个 batch、写操作要回滚、断言标来源」教给 agent；MCP 则把动作包装成工具。

## 作为 Agent Skill 使用

`SKILL.md` 是给 agent 的操作手册：判断走白盒 `contract` 还是黑盒 `probe`、什么时候用
`explore`、断言从哪来、踩过的坑。装了它，用户只要说「测一下订单页的必填校验」，
agent 就会自己按流程调用 CLI。

### DSH

DSH 扫描 `~/.agents/skills/<name>/SKILL.md`。软链安装（`git pull` 后自动更新）：

```bash
mkdir -p ~/.agents/skills/aitest
ln -sf "$(pwd)/SKILL.md" ~/.agents/skills/aitest/SKILL.md
ln -sfn "$(pwd)/references" ~/.agents/skills/aitest/references
```

Windows 没有开发者模式时软链需要管理员权限，直接复制即可：

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.agents\skills\aitest" | Out-Null
Copy-Item .\SKILL.md "$env:USERPROFILE\.agents\skills\aitest\SKILL.md" -Force
Copy-Item .\references "$env:USERPROFILE\.agents\skills\aitest\" -Recurse -Force
```

### Claude Code

```bash
mkdir -p ~/.claude/skills/aitest
ln -sf "$(pwd)/SKILL.md" ~/.claude/skills/aitest/SKILL.md
ln -sfn "$(pwd)/references" ~/.claude/skills/aitest/references
```

也可以只装到当前项目：`.claude/skills/aitest/SKILL.md`。

### 其它客户端

支持 Agent Skills 的客户端都按同一约定：把 `SKILL.md` 和 `references/` 一起放进它的 skills 目录，
目录名用 `aitest`。装完开新会话，技能列表里会出现 `aitest`。

### 验证与触发

- 新会话里问「当前浏览器在哪个页面」或「用 aitest 测一下登录页」，agent 应先 `dump` 再动作。
- 没触发时，直接说「用 aitest 这个 skill」；或先 `aitest attach` 确认浏览器已接管。
- Skill 只是说明书：CLI / MCP 没配好时，它一样会卡在 `aitest attach`。

装好之后的典型对话：

```text
你：用 aitest 测一下订单页——备注必填，折扣率只能两位小数
agent：aitest attach → dump → explore/probe/contract → 生成场景 → run → 报告
```

走白盒 `contract` 还是黑盒 `probe`，见 [业务测试](references/business-testing.md)；
两条路都会产出可回放的 YAML，而不是一次性操作。

## 接入 MCP

MCP 把同一套能力暴露成工具，客户端可以直接调用，不用让模型敲命令行。
前提是浏览器已经带调试端口在跑（`aitest chrome`）：MCP 只负责接管，不负责启动浏览器。

```bash
aitest mcp-serve          # stdio，行分隔 JSON-RPC
```

| 工具 | 作用 |
|---|---|
| `batch` | **首选**：一次执行多条意图命令（一屏一次），返回自带一行状态 |
| `act` | 单个意图动作（**调试/兜底**；返回同样自带一行状态，不必再补 `page_state`） |
| `page_state` | 结构化回读当前页（路由/表格/表单/提示语）；只在要字段明细/表格内容时调 |
| `run_scenario` | 跑 YAML 场景（断言、回滚门禁、报告）；稳定场景用它，别用 `batch` 重放 |
| `api` | 指定或按精确路径解析来源后调用接口 |
| `shot` | 截图 |
| `inspect_feature` | 获取短引用、快照或 `since` 之后的变化 |
| `plan_tests` | 传最近的 `snapshot_id` 只生成候选点，或用 `path` / `plan` 预检计划 |
| `execute_plan` | 一次调用执行已确认的步骤，输出独立报告目录 |
| `verify_persistence` | 只读 GET 核对指定业务字段或已删除状态 |
| `diagnose_failure` / `get_evidence` | 查询最近一次场景或计划的失败分类和步骤证据 |
| `coverage` / `metrics` | 查询最近计划覆盖、服务端调用次数、字节数和耗时 |
| `layout` | 检查视口内的遮挡和截断风险 |

接好后先调一次 `page_state`：能返回当前路由/表格，就说明浏览器和 MCP 都通了。
之后按铁律走：**一屏一个 `batch`**，`act` 只用于单步调试——两者都会回带
`route / layer / 提示 / 写请求`，所以别在动作后再补一次 `page_state`。

`mcp-serve` 也认 `--endpoint` / `--match` 和 `AITEST_ENDPOINT`。
MCP 的 `batch` 默认有 45 秒总预算，可用 `timeout_seconds` 设为 1–150 秒。超时会返回停在哪一行和最近的输出。`wait 0.5` 表示等待 0.5 秒；单位是秒，单次上限 60 秒，超过会直接拒绝（要等更久用 YAML 的 `wait_for`）。等待页面状态优先用 `expect`，稳定流程用 YAML 的 `wait_for`。

同一标签页的浏览器操作串行执行。`page_state` 等读取工具最多等待 10 秒，`network` 可以在批次执行期间查询已捕获的记录。若包含保存的批次超时或被取消，先核对请求记录和页面状态，再决定是否重跑。

### DSH

在 `~/.dsh/profiles/<profile>/cordis.patch.yml`（常见是 `desktop`）的顶部列表里加一个
`insert` 项；文件里已有 `insert` 时，把下面的 `mcp-aitest` 追加进那个列表：

```yaml
- insert:
    - id: mcp-aitest
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: aitest
        transport: stdio
        command: /absolute/path/to/aitest
        args: ["mcp-serve"]
        toolCallTimeoutMs: 180000
```

`command` 要写绝对路径：GUI 启动的 DSH 往往拿不到你 shell 里的 PATH。
用 `which aitest`（Windows：`where aitest`）取；Windows 上是 `...\Scripts\aitest.exe`，
YAML 里写成 `C:/Users/<你>/.../aitest.exe`（正斜杠或加引号，避免反斜杠转义）。
保存后重启 DSH（或重载 profile），工具名会是 `mcp__aitest__page_state` 这一组。
要固定调试端点时，在 `config` 里加 `env: { AITEST_ENDPOINT: "http://127.0.0.1:9333" }`。

`toolCallTimeoutMs` 应大于 aitest 的 `batch.timeout_seconds`。若 YAML 场景本身需要更长时间，可为客户端预留执行与清理时间，或用 CLI `aitest run` 回放。

### Claude Desktop

配置文件：

- macOS：`~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows：`%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "aitest": {
      "command": "/absolute/path/to/aitest",
      "args": ["mcp-serve"]
    }
  }
}
```

Windows 的 `command` 写 `aitest.exe` 的绝对路径；只写 `aitest` 时，客户端可能因为
PATH 不同找不到。JSON 里的反斜杠要转义成 `\\`（如 `C:\\Users\\me\\...\\aitest.exe`）。
改完重启客户端。

### Cursor

全局 `~/.cursor/mcp.json`，或项目内 `.cursor/mcp.json`：

```json
{
  "mcpServers": {
    "aitest": {
      "command": "/absolute/path/to/aitest",
      "args": ["mcp-serve"]
    }
  }
}
```

需要固定浏览器调试端点时，把环境变量一起写进去：

```json
{
  "mcpServers": {
    "aitest": {
      "command": "/absolute/path/to/aitest",
      "args": ["mcp-serve"],
      "env": { "AITEST_ENDPOINT": "http://127.0.0.1:9333" }
    }
  }
}
```

### 安全边界

MCP 能对**已登录的真实浏览器**执行点击和提交：`run_scenario` 仍会执行 `mutates`
的回滚门禁，但 `batch` / `act` 里的写操作不会被拦。只把 MCP 接给你信任的客户端，
写操作前先确认有回滚手段。

## 项目结构

```
aitest                    入口脚本（源码直跑用；安装后由 console script 提供）
aitestlib/cli*.py         参数解析、会话、各子命令
aitestlib/planning.py     测试点、依赖和批次
aitestlib/strategies.py   决策表、两两组合和状态图
aitestlib/contracts.py    请求选择、精确 JSON 和接口断言
aitestlib/quality.py      计划执行、覆盖率与质量报告
aitestlib/history.py      知识复用与运行趋势
aitestlib/paths.py        站点解析：--site / origin / default_site → 产物根
aitestlib/browser.py      跨平台定位 / 启动 Chrome、Chromium、Edge、Brave
aitestlib/cdp.py          CDP 端点、标签页发现/新建、WebSocket 连接
aitestlib/engine.py       动作与观测核心：click / fill / open_row / submit / api / shot
aitestlib/js.py           注入页面执行的采集与动作脚本
aitestlib/scenario.py     YAML → 步骤 → 断言 → 报告，含回滚门禁
aitestlib/rules.py        规则和动作模板 → 可执行 YAML
aitestlib/suite.py        Git 改动选测 + 独立浏览器 worker 调度
aitestlib/report.py       dump 与请求证据的文本渲染
aitestlib/ops.py          batch 命令实现（CLI 与 MCP 共用）
aitestlib/explore.py      自动走查，产出 pages.json + 场景骨架
aitestlib/record.py       人工演示录制
aitestlib/probe.py        黑盒边界值探测
aitestlib/contract.py     Java/Spring 规则抽取
aitestlib/suggest.py      候选断言生成
aitestlib/mcpsrv.py       MCP server
examples/                 场景模板（只读回归、负向契约断言）
pyproject.toml            打包信息与 `aitest` 命令入口
SKILL.md                  agent 操作手册（判断路径、踩坑、铁律）
```

## 已知约束

- Chrome 136+ 起，默认 profile 不允许开调试端口，必须 `--user-data-dir` 指定独立目录。
- agent 沙箱（只允许写工作区）会同时挡住两件事：Chrome 写不了 `~/.aitest/chrome-profile`
  的 SingletonLock，Chrome 自己的子进程沙箱也起不来。前者用更宽文件权限，或把
  `--profile` 指到可写目录（登录态独立）；后者加 `--no-sandbox`（`aitest chrome` 会自动重试一次）。
  不要为了绕过它悄悄换 profile。
- 同一个 profile 已有浏览器在运行时，新实例会复用旧进程，调试端口不会重新打开：
  先完全退出，或 `aitest chrome --profile <另一个目录>`。
- Windows：控制台与重定向输出已统一为 UTF-8，`✓/✗/📷` 不会编码失败；
  `aitest batch` 从文件喂可用 `Get-Content batch.txt -Encoding UTF8 | aitest batch`。
- 窗口被遮挡时浏览器不产帧，截图会重复/不更新；DOM 语义与请求证据不受影响。
- `api` 通过页面 fetch 发一次请求，凭据仅同源发送，不自动复用应用自定义鉴权头。
- 行内校验不是 notification：表单校验走 `.ant-form-item-explain-error`（`expect error`），
  notification 只用于服务端错误。
- `open` 后要等层稳定：抽屉动画期间点按钮会落空（工具内已 `wait_layer`）。
- rc-select 的 `role=option` 是隐藏无障碍列表；真选项是 `.ant-select-item-option`。
- 抽屉会劫持表格：`rows` 只统计页面表，层内表用 `layer_rows`。
- antd `InputNumber` 不认原生 setter：`fill` 走真实键盘输入并回读校验。
- 参数校验(400) 先于唯一性(409)：验证「已存在」必须带完整合法字段，先从 `GET 详情` 取。

**排查失败顺序**：先看该步 `requests`（发了什么、回什么）→ 再看 `errors/notifications`
（前端提示）→ 最后看截图。先分清是**产品问题**还是**探针问题**（元素没找到、时序没等够）。

## 相关文档

- [SKILL.md](SKILL.md)：给 agent 的操作手册——四条铁律、命令选择、踩坑清单、不要做的事。
- [examples/form-required.yaml](examples/form-required.yaml)：表单必填 + 列表筛选的只读回归模板。
- [examples/api-negative.yaml](examples/api-negative.yaml)：负向语义断言模板（零写入验证后端契约）。

## 修复记录（真实项目跑出来的）

| # | 问题 | 现在 |
|---|---|---|
| 1 | 会话文件写 `<AITEST_HOME>` 失败时整条命令崩溃 | 只 warn 一次；`AITEST_HOME=<可写目录>` 可指定位置 |
| 2 | 浏览器没开目标页时 `attach` 直接失败 | 新增 `aitest open <url>`；失败信息会列出可选页面 |
| 3 | `js` 1500 字 / `api` 600 字**静默截断** | 打印 `…(truncated 1500/3002；全文 <path>)`，全文落盘；`AITEST_FULL=1` 关闭 |
| 4 | `fill` 用原生 setter，antd `InputNumber` 不更新组件状态 | 默认走真实键盘输入并回读校验，失败才退回 setter |
| 5 | 自定义布局（div 卡片式表单）dump 读不到字段 | `dump` 按「短标签 + 行内控件」配对；行内下拉显示为 `<标签>·选项1` |
| 6 | 行内编辑无法用 YAML 表达 | 场景/batch 支持行级 `{row, value}` / `{row, option}`、`fillrow` / `selectrow` |
| 7 | `layer_rows` 把隐藏 tabpane 的行也算进来 | 只统计可见页签，断言值=肉眼行数 |
| 8 | `api` 冷启动可能打到前端域，拿到 index.html 还当 200 | 多候选域逐个试、只认 JSON；全 HTML 时明确报错并提示 `--base` |
