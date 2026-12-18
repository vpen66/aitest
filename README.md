# aitest

**aitest 是面向 AI Agent 的事件驱动浏览器测试工具**，提供 Python CLI、MCP 服务和 Agent Skill。

通过 Chrome DevTools Protocol（CDP）接管已登录的浏览器，或启动可见或无头的 Chrome。用页面上的字段名和按钮文字安排操作，aitest 在本地连续执行，监听弹窗、校验提示、路由和请求变化。常规交互默认不截图，遇到意外状态会暂停并返回现场。

[安装](#从-github-安装) · [实时感知](#实时感知与短计划) · [无人值守](#无人值守浏览器与回归检查) · [MCP 配置](#接入-mcp) · [测试计划](references/planning.md) · [反馈问题](https://github.com/vpen66/aitest/issues)

| 要完成的任务 | 推荐入口 |
|---|---|
| 观察页面变化、定位控件 | `aitest live` 或 MCP `live_state`、`query_ui` |
| 一批业务用例连续执行并检查 | MCP `run_suite`；单用例用 `run_flow`，CLI 短计划用 `aitest live --file` |
| 验证多个字段的必填、长度和非法字符 | MCP `field_validation_batch`，一次 2–8 组并恢复原值 |
| 检查弹窗、下拉框或图表 | 开启画面流后调用 `live_frame`，自动选择变化区域 |
| 回放场景、核对历史漏测 | `aitest run`、`aitest execute` 或 MCP `regression_check` |

## 从 GitHub 安装

需要 Python 3.10 或以上版本和本地 Chrome、Chromium 或 Edge。

### 使用 main 分支的新功能

实时感知、成组字段校验和托管无头浏览器需要本仓库的源码版。请在虚拟环境中安装，并让 MCP 客户端使用该环境里的 `aitest` 可执行文件。

```bash
git clone --branch main https://github.com/vpen66/aitest.git
cd aitest
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
aitest doctor --offline
aitest live --help
```

Windows PowerShell 可用 `py -m venv .venv` 创建环境，再用 `.\.venv\Scripts\Activate.ps1` 激活。已有源码目录时从创建环境或安装这一步开始。`doctor --offline` 的 `tools` 应包含 `live_state`、`execute_until`、`field_validation` 和 `regression_check`。

### 安装 v0.3.0 发行版

使用 v0.3.0 发行版时，可使用 [uv](https://docs.astral.sh/uv/getting-started/installation/) 安装对应的 wheel。该发行包不含上面的实时工具。

```bash
uv tool install https://github.com/vpen66/aitest/releases/download/v0.3.0/aitest-0.3.0-py3-none-any.whl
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
2. 源码版按 [Agent Skill 安装说明](#作为-agent-skill-使用) 链接同一份 `SKILL.md` 和 `references/`。v0.3.0 用户可下载[对应的 Skill 压缩包](https://github.com/vpen66/aitest/releases/download/v0.3.0/aitest-skill-v0.3.0.zip)。首次安装前 `doctor` 显示 `skill_status: missing` 属于正常情况。
3. 重新加载客户端，直接告诉 AI 测试地址和测试范围。默认使用黑盒，首次运行自动准备工作区。只使用 CLI 时可以跳过客户端配置。

MCP 黑盒报告默认写入当前项目的 `.aitest/blackbox/`。优先级为 `--blackbox-root`、`AITEST_PROJECT`、显式工作目录、DSH 当前 `DSH_SESSION_ID` 的精确项目记录，最后才是最近 DSH 会话的兼容回退。普通 CLI 使用当前工作目录。`metrics.workspace`／`quality_report.workspace` 返回 `root`、`source`、`session_file`、`ambiguous` 和 `warning`；多个项目近期同时活跃而无法唯一判断时不会静默选择另一项目，会回退并给出 warning，此时应显式设置 `AITEST_PROJECT`。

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
python3 tests/benchmark/blackbox.py
python3 tests/benchmark/acceptance.py
python3 tests/benchmark/unattended.py
python3 tests/benchmark/run.py
python3 tests/benchmark/roundtrip.py
```

安装 DSH 后可运行 `python3 tests/benchmark/dsh_blackbox.py`。该测试使用临时 DSH 配置、本机模拟模型端点和真实 Chrome，检查工具清单、文档读取、页面操作及报告写入。可用 `DSH_BIN` 指定 CLI 绝对路径，不调用外部模型。

基准使用临时本地 HTTP 订单页、内存记录和隔离的无头 Chrome。运行正常和预置缺陷两组用例，检查失败动作和诊断、写入后清理、真实 stdio MCP、短引用、两套浏览器身份和错误身份拦截。计时对照使用同一版引擎分别指定旧的 1.2 秒等待和默认自适应等待。基准报告保存在 `.aitest/reports/benchmark/`。结果反映给定测试用例的检测能力，未衡量大模型自主发现缺陷的比例。

`roundtrip.py` 在同一临时页面和真实 stdio MCP 下比较“逐动作调用并补观察”的旧编排与“一次 `run_flow` 携带预期、回读断言和自动取证”的新编排，输出工具调用数、工具/动作/检查耗时、暂停、断言、写入/回读和证据数。该脚本不调用真实模型，因此 `estimated_model_wait_ms` 只是按上表命令所列的真实 DSH 基线平均等待推算，不能冒充模型实测；真实基线仍以 DSH 会话的 `metrics.timing` 为准。

`unattended.py` 通过真实 stdio MCP 启动临时无头 Chrome，验证语义裁剪、字段边界、原值恢复和进程清理。两套浏览器基准都只使用本机回环地址。

## 工作原理

```
测试 = 期望 × 观测 求差

期望  ← 写在 scenario.yaml 里（来自契约 / PRD / 版本 diff / 黑盒实验）
观测  ← 持续采集 DOM 语义和请求响应，按需读取画面
执行  ← 意图级动作（点 / 填 / 选 / 开行 / 提交），不是坐标原语
```

日常操作围绕三个原则展开。

1. **按意图操作**。用 `open 张三 编辑` 指定业务对象和操作。
2. **按需回读**。优先读取控件、表格和提示语，视觉检查时再取图。
3. **保留证据**。场景报告关联本步请求、提示语和失败截图。

探索时先用 `live_state` 确认当前页面，再用 `execute_until` 执行一组可预测的动作。稳定流程可保存为 YAML，用 `run` 或 MCP `run_scenario` 回放。遇到暂停或超时，先回查已经发送的请求，避免重复提交。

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
| `aitest chrome [--headless] [--port 0] [--url ...]` | 启动带调试端口的浏览器，可选无头模式 |
| `aitest env` | 打印会话/登录态位置：HOME、endpoint、profile、上次接管的标签页 + 可复制的 export 行 |
| `aitest dump [--json]` | 结构化回读当前页面 |
| `aitest act <click\|fill\|select\|goto> ...` | 执行单个动作（**只用于调试**；探索用 `live`） |
| `aitest batch [--file <路径>]` | 从 UTF-8 文件或 stdin 读多行命令，一次连接连续执行 |
| `aitest live [--seconds 30] [--vision]` | 输出初始状态和变化事件，`--vision` 额外检测画面变化 |
| `aitest live --file <计划.yaml>` | 执行短计划，出现异常即暂停并返回现场 |
| `aitest env [--offline]` | 检查浏览器连接，或离线查看发现的候选与来源 |
| `aitest find <关键词>` | 查当前页面或弹层的可见控件，返回少量结构化命中 |
| `aitest options <字段> [--search 关键词]` | 打开下拉，查看当前渲染的候选项 |
| `aitest explore [--menu 菜单名 \| --current] [--deep] [--open-action 控件名]` | 走查指定菜单或当前页，发现控件并记录认可的弹层入口 |
| `aitest run <scenario.yaml> [--report r.md] [--shots 目录] [--only tag]` | 跑场景，出报告；`--only` 只跑某个 tag 块 |
| `aitest run --suite <场景目录> [--report 报告目录]` | 一次跑一目录，任何一条失败就非零退出 |
| `aitest generate <规则.yaml> --out <套件目录>` | 复用动作，生成带来源和覆盖路径的普通场景 |
| `aitest run --suite <目录> --changed <Git 基准> [--list]` | 按改动选测，`--list` 离线预览 |
| `aitest run --suite <目录> --workers <配置.yaml>` | 在独立浏览器与测试数据上并行回归 |
| `aitest replay-suite <scenarios/suite-*.json> --allow-writes` | 不经过模型，直接回放 `run_suite` 固化的安全套件 |
| `aitest suggest <scenario.yaml>` | 在现有场景上再生成一批候选断言 |
| `aitest probe [--matrix] [...]` | 黑盒探测：边界值矩阵反推字段规则 |
| `aitest contract --repo <后端仓库> [...]` | 从 Java/Spring 代码推导语义断言候选 |
| `aitest record --out .aitest/discovery/recordings/<名> --feature <名>` | 人演示一遍，生成可回放骨架 |
| `aitest api <METHOD> <path> [--body JSON]` | 指定或按精确路径解析来源后调用接口 |
| `aitest shot [路径] [--selector CSS]` | 截图（可只截某个元素） |
| `aitest clean [--older-than 天数 \| --run-id 编号] [--apply]` | 预览或清理项目的截图和临时文件 |
| `aitest mcp-serve [--auto-start-url <URL>]` | 启动 stdio MCP 服务，默认显示 Chrome 窗口 |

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

## 无人值守浏览器与回归检查

已有浏览器可以继续接管。希望独立运行时，可选用以下两种启动方式。

```bash
./aitest chrome --headless --port 0 --url https://example.com
./aitest mcp-serve --auto-start-url https://example.com --headless
```

第一条使用 CLI 配置的 profile，关闭浏览器后可复用登录态。两条命令默认使用同一个无头目录 `~/.aitest/chrome-profile-headless`。MCP 正常退出后仍保留 Profile。也可以在 MCP 客户端配置 `AITEST_AUTO_START_URL`。自动启动与 `--endpoint`、`AITEST_ENDPOINT`、`--match` 互斥。使用授权 HTTP(S) 测试地址，首次登录或登录过期时需要重新验证身份。无头模式减少窗口和后台节流依赖，无法保证系统休眠时继续执行。`render_blocked` 提示检查动画和遮挡。

### 一次验证多个字段边界

在已经打开的表单中调用 MCP `field_validation`。输入可能触发页面自动保存，请确认测试范围。

```json
{
  "field": "产品名称",
  "cases": [
    {"value": "", "expect": "required"},
    {"length": 1, "expect": "invalid"},
    {"length": 30, "expect": "valid"},
    {"length": 31, "expect": "invalid"},
    {"value": "<b>测试</b>", "expect": "invalid", "error": "不能包含 HTML"}
  ],
  "restore": true
}
```

每组针对一个可编辑文本字段，最多 30 个用例。`length` 生成指定数量的 A，最大 4096。用真实输入和回读检查即时校验，默认额外观察 300ms，可用 `settle_ms` 调整。`required` 只接受空白输入，判定依据是字段无效状态。需要区分错误原因时加 `error` 匹配文案。回读值不同时 `input_matched=false`，`classification` 会标记截断 `truncated`、未改变 `unchanged`、清空 `rejected`、疑似格式化 `formatted` 或其他变化 `transformed`。前四种可作为明确预期，默认不会计作校验报错通过。工具不会主动提交表单，默认恢复并回读原字段值。发生意外写请求、页面切换或目标丢失时暂停，`restore=blocked` 需回查。`verified` 仅证明页面字段值恢复。提交、持久化验证和服务端清理使用 `run_scenario` 或 `execute_plan`。

### 回归记忆

`regression_check` 离线读取 `folder` 下的 `*/quality.json`，按 `site`、`feature` 和稳定用例 ID 汇总尚未通过复测的失败。`case_ids` 传入本轮计划的 ID。`missing` 标出遗漏项。`reports` 可额外传入目录内的 Markdown 相对路径，支持 `### D1 标题` 和缺陷表格。`manual_review` 按文件和编号去重，跨报告同号不会自动合并。`unreadable` 表示无法读取的文件。

```json
{"folder":".aitest/reports","site":"test","feature":"系统设置","case_ids":["brand-limit"],"reports":["previous/report.md"]}
```

`execute_plan` 和 CLI `execute` 指定 `site`、`feature` 后自动检查同一输出目录中的结构化历史。遗漏的历史失败计为 `pending`，结论为 `review`。同一测试点后续复测通过，才从未解决记录中移除。手写报告只提供复查线索。

## 实时感知与短计划

接管后，观察器持续记录主文档里的弹层、可见控件、加载状态、输入、提示和 XHR/Fetch 事件。默认不截图。MCP 会话在工具调用之间继续观察，CLI 在命令退出后停止。重启旧版 MCP 服务即可加载新工具。

```bash
./aitest live --match '商品管理' --seconds 30
./aitest live --match '商品管理' --file .aitest/live.yaml
```

将以下示例保存为 `.aitest/live.yaml`，根据实际页面调整。MCP `execute_until` 接受相同结构的 JSON 对象。

```yaml
actions:
  - click: 新增
    wait_for: {layer: 新增商品}
  - fill: {商品名称: 示例商品, 数量: 1}
  - select: {商品分类: 水果}
  - click: 取消
    wait_for: {layer: false}
```

每次 1–50 步，每步一个 `click`、`hover`、`fill`、`select`、`press`、`esc`、`submit`、`cancel`、`radio`、`switch`、`paginate`、`check` 或 `query_ui`。`fill` 和 `select` 可一次传多个字段。按输入顺序展开后最多 50 步，每个字段都检查异常，整组条件在最后一个字段之后检查。`planned` 和 `completed` 均按展开后的步数统计。`wait_for` 等条件，`expect` 在页面稳定后核对结果。`timeout` 默认 3 秒，分别限制条件等待和稳定等待，MCP 整体 `timeout_seconds` 默认 45 秒。遇到异步加载要写清就绪条件，短暂安静不能证明业务完成。

计划中用 `check` 等待只读条件，用 `query_ui` 收集页面信息。结果 `observations` 标注展开后的步骤号。查询不会自动读取字段值。选择同名目标时，`click` 和 `hover` 支持 `text`、`role`、`scope`、`context`、`selector`、`row`、`row_exact` 和 `exact`。`context` 是逐层定位的 CSS 数组，`row_exact` 匹配整行文字。嵌套的同名包装元素（如 `.ant-tabs-tab` 与其 `[role=tab]` 子节点）只保留最内层候选，不算歧义；目标仍不唯一时暂停，不任取第一项。

目标仍不唯一时，ambiguous 错误会返回候选的 `candidate_id`、tag、role、text、bounds、context；下一次 `click` 可传 `{"click":{"candidate_id":"<token>:<index>"}}` 明确选择，候选失效返回 `candidate_stale`，不会静默点击旧元素。同一页面 route/text/role 下成功选过候选后，页面内的 `window.__aitLocatorMemory` 会记录其结构签名；下次歧义若签名唯一匹配会多返回 `learned_candidate_id`，仅作为建议，仍由调用方确认。该记忆随页面重载失效，不会跨站或持久化为自动规则。

```yaml
actions:
  - click: {text: 查看, role: button, scope: page, row: 示例企业}
    wait_for: {layer: 企业详情}
  - check: {text: 企业名称}
  - query_ui: {include: [fields, validation, buttons]}
  - click: {text: 关闭, scope: layer, role: button}
    wait_for: {layer: false}
```

独立的 `{"wait_for":{"route_not":"/login"}}` 会合并进前一条尚无等待条件的操作，否则按只读 `check` 执行。`route_not` 要求路由非空且不含指定文本。

负向测试可写 `{"click":"检查","wait_for":{"error":"金额无效"}}`。也可把 `error` 写在 `response` 内部，文案冲突时会在执行前拒绝。站内哈希导航用 `{"goto":"#/orders","wait_for":{"route":"#/orders"}}`；`goto` 到当前同一 URL 为 no-op，需要真实重载用 `{"reload":true,"wait_for":{"route":"/same"}}`。`wait_for.error` 等待本步提示，`expect.error` 在稳定后核对本步事件，两者都支持非空文本或列表，按子串匹配。瞬时提示也能判定，旧提示无法证明本次操作成功。额外出现的校验错误仍会暂停。表单仍有校验错误时，除填选修正外还允许安全恢复：`cancel`/`esc`、`press: Escape`、站内 `goto`，以及点击文字为取消、放弃修改、确认放弃、继续编辑、关闭、返回、重置的按钮；保存等非恢复写操作仍会被拦截。

若预期后端拒绝，需在触发动作的同一步声明 `response.method`、具体的 4xx 状态与 `error` 文案。建议指定 `path_exact`，多来源时加 `origin`。本步只能有一个匹配的请求，接口和文案都要满足。其他请求失败、传输错误、5xx 以及意外写入仍会中止。下面的 PUT 示例仅适用于已授权的测试环境，需另行开启写入许可。

```yaml
actions:
  - click: 检查
    wait_for:
      response: {method: PUT, path_exact: /validate, status: 400}
      error: 金额无效
```

新弹层和站内路由变化需要显式声明 `layer` 或 `route` 条件。整页跳转、意外弹层、未声明的校验错误、非预期 HTTP 4xx/5xx 或网络失败会暂停计划。`status=paused` 时先看 `reason`、`events` 和 `state`，`completed` 只统计通过检查的步骤，当前动作可能已执行。CLI 完成返回 0，暂停返回 1。HTTP 200 的业务错误仍需显式断言。

**写操作需要事先授权。** `submit` 需要 `--allow-writes` 或 MCP 的 `allow_writes=true`。普通点击、按键和输入也可能写入。默认检测到非 GET/HEAD/OPTIONS 的 XHR/Fetch 后停止后续动作，无法撤销已发出的请求。暂停或超时后先只读回查，切勿直接重跑。需要回滚或清理的场景用 `run_scenario`。

### MCP 增量读取和视觉模式

- 首次 `live_state {}` 返回完整状态与 `cursor`；之后同一会话的 `live_state {}` 自动按游标返回增量，无变化时是 `changed=false`，不再重复 `state`。需要重新拿完整状态时传 `{"full":true}`；也可 `{"delta":true}`、只传 `{"wait_ms":1500}` 等下一批事件（最长 8 秒）。显式传 `since` 独立读取历史，不移动自动游标。每次最多返回 40 条，`more=true` 时继续读取。连接内保留最近 256 条业务事件。视觉变化单独合并在 `visual`，不会占用业务队列、推进业务游标或打断业务等待。游标过期或重连时返回 `reset=true` 和当前状态。计划结果只附最近 16 条，可从它的 `since` 读取过程。
- `query_ui {}` 获取可见字段、按钮、页签、弹层、加载与校验状态。`scope` 默认 `active`，也可传 `page` 或 `layer`。`query` 按名称或提示文本过滤，`limit` 默认每类 24 条，最多 50 条。`include` 可选 `fields`、`values`、`buttons`、`tabs`、`dialogs`、`options`、`validation`、`loading`。例如 `{"query":"商品","include":["values","validation"]}`。默认不返回输入值。显式读取时按类型、名称和标签等特征遮蔽密码、密钥等字段，标记 `redacted`。自定义命名可能漏识别，按需选择范围。
- `execute_until` 默认 `vision=off`。显式传 `"vision":"auto"` 后，仅在未知状态、意外页面弹层或未就绪时尝试附一张 JPEG。截图可能包含页面敏感数据。
- 对 Canvas 或动画，调用 `live_state {"vision":"stream"}` 开启本地画面检测。直接调用 `live_frame {}`，首帧最长等待 2 秒，`wait_ms` 可调至 0–8000 毫秒。首张返回全图，后续合并上次取图以来的变化区域。覆盖面积达到 75% 或裁剪后数据没有变小时返回全图。`mode=full` 可配 `scale` 缩放整图；局部用 `selector`（可配 `index`、`scale`、`mode=region`），`mode=region` 不带 `selector` 会明确报错。返回的元数据包含 `mode`、`crop_source`、`original_size`、`returned_size`、`bytes`、`frame`、`box` 和 crop 原因。默认模式重复读取相同帧仅返回 `unchanged=true` 和元数据。旧参数 `crop` 仍可使用，不能与 `mode` 同传。调用 `live_state {"vision":"off"}` 停止并释放缓存。CLI `--vision` 仅输出变化范围，不保存图片。
- 画面流只缓存最近的关键帧，缩略图比较可能忽略细小变化。页面事件会合并，提示文本和按钮名可能包含业务信息。观察器不读取输入值，不在事件流里记录请求体、请求头或查询参数。精确检查表格、嵌套组件或业务数据时使用 `inspect_feature`、`table` 和场景断言。

### 紧凑结果、预期分支和证据关联

`execute_until` 和 `run_flow` 在保留原字段的同时返回统一摘要：`page`（URL、标题、是否变化）、`ui_delta`（提示、校验、弹层、字段标签变化）、`network_delta`（按 `request_id` 去重的请求、路径、状态和 `outcome`）、`table_diff`、`assertions`、`readback`、`evidence` 和 `pause`。默认只含状态、路径和脱敏摘要，不返回完整响应体或页面树；传入 `include` 可裁剪扩展字段，但 `page/ui_delta/network_delta/assertions/readback/evidence` 这些紧凑核心始终保留，避免模型看不到验证状态而重复查询。`run_flow` 的 stages 同样携带这些字段，顶层合并去重。动作成功后先使用返回摘要，只有缺失关键字段才补调观察工具。黑盒 MCP 的工具清单默认只暴露 `run_suite` 作为页面动作入口，`run_flow` 和 `execute_until` 是隐藏兼容入口；`run_flow` 至少需要一个 `expect`、`check`、`wait_for`、`open_dialog` 或 `tree_check` 条件。

### 批量业务套件：默认省掉逐动作往返

`run_suite` 默认一次接收 8–24 个相对独立的业务用例，每个用例有 `id`、`name`、`stages`（含义同 `run_flow`，也支持顶层 `expect`/`expect_dialog`）。工具在服务端连续执行整批：用例内合并连续动作、等待、校验、网络断言、回读和证据；默认 `on_pause=stop`，遇到未预期状态立即停下并返回已完成结果，避免后续用例级联误判。每个用例都带显式断言，单个用例的完整链路建议 3–6 个动作，一次 `run_suite` 调用通常能覆盖整批或整组有关联的测试点。结果含 `cases_total/cases_completed`、各用例明细、`assertions_total/assertions_passed` 和 `actions_total/actions_completed`；`metrics.suites` 记录套件调用次数、提交用例数和完成数。

`plan_compiler` 是接触页面之前的薄编译层：每个 `run_suite` 至少 8 个 case（且至少 3 个非 probe 完整 case），每个 case 至少两个动作，并带至少一个流程条件；只有纯只读单步（`check`/`query_ui`）可显式 `probe=true`，每个套件最多 2 个 probe，不能把写操作或点击包成 probe 绕过密度规则。有成功写动作（写成功响应、保存/提交/启用/停用等）的 case 必须声明顶层 `readback`，确实没有 GET 回读接口时必须填 `no_readback_reason`，否则编译阶段拒绝；结果用 `readback_waived` 统计这些豁免。不再接受模型传 `partial` 豁免；不足 8 个 case 的计划在预检阶段拒绝，不会碰页面。编译结果给每个动作追加稳定 `state_ids`，并把 `probe_cases` 计入结果。

整批全部完成后，工具会自动把不含密码、验证码等敏感输入的安全用例固化到 `scenarios/suite-*.json`，返回 `saved_suite`。完全相同内容会去重复用同一文件；修改后的同页面同用例集生成 `suite_key`/`suite_version` 递增的新文件。后续复查用 `replay_suite {"path":"scenarios/suite-....json"}`，或在终端不经过模型运行 `aitest replay-suite .aitest/blackbox/scenarios/suite-....json --allow-writes`。回放仍复用黑盒工作区和验收报告；套件文件须来自本项目 `.aitest/blackbox/scenarios/`。`run_flow` 仍可用于单用例兼容，但不再出现在黑盒工具清单中。

`field_validation_batch` 一次接收 2–8 个字段及各自 cases，逐字段触发即时校验、恢复原值并分别生成断言和 exploration 记录，减少逐字段调用模型的轮次；黑盒工具清单隐藏了旧的单字段 `field_validation`，直接调用仍兼容。

`page_inventory` 一次汇总当前 URL、标题、页签、字段标签、按钮、校验、表格列与行数；传 `all_tabs=true` 或 `tabs:[...]` 会依次切换页签采集并恢复原页签。默认不返回输入值（`include_values=true` 才按脱敏规则读取），页面盘点应优先于逐控件 `query_ui`。

`page_inventory.known_suites` 会列出同工作区中针对当前 URL/路由、带页面元数据的已固化套件；`matched` 标出与当前 URL 精确匹配的项。其索引只包含版本、页面、用例数、创建时间，不读取源数据。适合在重新规划前先判断能否 `replay_suite`。新保存的套件 JSON 写入 `page`（URL/标题）和 `created_at`，以便后续匹配。

`run_suite` 因未预期结果在用例中途停下时，返回 `checkpoint`。下一次传 `run_suite {"checkpoint":"..."}` 只继续尚未尝试的剩余用例；在只读核对当前页面后，可再传 `resume_actions` 仅为暂停的用例追加下一步动作，已成功与已执行动作不会重放。续跑成功会生成 `scenarios/draft-resume-*.json`，作为待复核的预期分支草稿，不会自动改写正式套件。checkpoint 仅保存在当前 MCP 服务进程内，消费一次即失效；需要跨进程恢复时应使用已提交的 `saved_suite` 或重新规划。

每个 `run_suite` 用例可附 `cleanup` 动作数组。无论用例通过还是暂停，清理动作都会执行并单列在 `cases[].cleanup`；清理失败不会覆盖原始暂停原因，但如果原用例通过而清理失败，该用例会转为暂停等待处理。

断言的状态拆分为 `passed`、`failed`、`not_evaluated`、`blocked`：流程在断言求值前被弹窗、校验等中断的，`status=not_evaluated`；被网络错误、页面异常或环境阻塞而无法求值的为 `blocked`，两者 `ok=null`，不再计入失败；只有真正求得条件为假的才是 `failed`。`quality_report` 和 `metrics` 分别统计 `not_evaluated` 和 `blocked`。验收 JSON 每次保存当前 `metrics/write_audit` 快照并带 `snapshot_at`，后续 `save_evidence` 会刷新快照，不再保留早期 `quality_report` 的旧数值。

断言在发生时记录，不依赖事后手写报告。每个 `assertions` 条目包含 `id`、`step`、`expected`、`actual`、`status`、`cursor`、`request_ids`、`failure` 和关联的 `evidence`；`checks` 保留兼容结构。`expect.validation` 可声明字段校验分支，`expect_dialog` 可声明预期弹层并在给出 `action` 时继续点击弹层内按钮。命中的预期交互计入 `expected_interactions`，不作为 `paused`。`expect.validation` 声明的字段校验允许同一字段同时出现其他提示文案；工具仍会验证声明的字段状态和目标文案，不会无条件忽略错误。未声明的校验、弹层和导航仍会暂停；`pause.classification` 区分 `recoverable_business_error` 与 `unexpected_runtime_error`，写请求未知时要求只读回查。

```json
{"actions":[{"click":"保存"}],"expect":{"validation":{"field":"订单金额阈值","state":"invalid","message":"请输入大于 0 且最多两位小数的金额"}}}
{"actions":[{"click":"取消"}],"expect_dialog":{"title":"放弃未保存的修改?","action":"继续编辑"}}
```

`expect` 也可附着在单个动作末尾；顶层的 `expect` 应用于最后一步。预期断言失败仍纳入 `assertions`，并带有 `failure` 和当时的 `cursor`。

`readback` 给出最近请求的紧凑记录，`status` 为 `verified`（有通过的 GET/HEAD 断言）、`observed`（看到了 GET 但没有断言）或 `pending`。`readback.suggestions` 会列出尚未 verified 的写请求及其可用的 GET `readback_request_id`、`suggested_expect` 和少量脱敏 `observed_fields`，便于直接补断言；`observed_fields` 只是候选，不会把写请求升级为 verified。`write_audit.writes` 分别统计 `successful/rejected/failed/unknown`；`write_audit.readbacks` 分别统计 `verified/pending/failed/observed`。只有通过的实际 GET 断言会建立写请求回读关联；普通 GET 或 HTTP 2xx 不会单独升级为 verified。写成功、写拒绝、业务错误或断言失败的计划末尾会自动保存一张与 cursor 一致的截图；页面在截图期间变化时不绑定。显式留证仍用 `save_evidence`。

`run_suite` 用例可声明 `readback`（一个对象或最多 8 个）：每项是 GET/HEAD 响应条件，含 `path`/`path_exact`、可选 `status` 和 `json`/`schema`/`response_contains` 字段断言。用例动作和 cleanup 结束后，工具最长等待 4 秒观察已捕获响应；条件一旦匹配立即继续，不会等满固定时间。自动生成的断言标 `automatic=true`（id 为 `rb*`，带真实 `request_id`），通过后写请求才会在 `write_audit.readbacks` 中变为 verified。失败则用例暂停并标 `readback_failed`，不继续后续用例。期望字段仍需计划显式声明，不做跨接口的模糊推断。

自动读回断言不会只留在顶层结果：它同时进入最后一个 stage 的 `assertions` 和 exploration 记录，`quality_report.acceptance.exploration.assertions` 与 `metrics.assertions` 使用同一批断言统计。暂停结果另带 `exception`（`type=ExceptionPack`），只放失败差异、request ids、证据 path、checkpoint 与 `allowed_actions`。未知写结果（有写请求且因 network_error/unknown_state/render_blocked 暂停）的 `allowed_actions` 仅允许 `readback/abort/report_bug`，此时 `resume_actions` 如果含写操作会被拒绝，且失败不会消耗 checkpoint。

### 连接恢复

MCP 首次接管遇到端点或页面暂未就绪时，间隔 200、500、1000 毫秒最多重试三次，受工具总超时限制。权限拒绝和多个候选端点的歧义直接返回。已建立的连接断开后，下一次页面操作会重新接管并核对端点和标签页 ID。目标改变时停止操作。浏览器仍需事先启动，断线前发出的操作不会自动重放。首次接管重试耗尽后冷却 2 秒。直接调用 `live_frame` 会自动开启画面流，结束时用 `live_state {"vision":"off"}` 关闭。

### MCP 使用统计

`metrics` 保留 `calls`、`ms` 和 `bytes`。计数范围为当前 MCP 服务进程。`field_validation` 返回分组数、用例数、实际执行与通过数以及已核对恢复的组数。`vision.semantic` 统计语义裁剪次数。首帧后自动取图优先选择可见下拉、校验区域或顶层弹窗，定位不稳定时回退像素变化。图片附带 `source`、`reason` 和 `semantic_reason`。`vision.reasons` 和 `vision.semantic_reasons` 汇总首帧、整图请求、区域过大、动画、遮挡和无节省等原因。

- `js.batch_pct` 是提交的 `batch` 中含 `js` 命令的批次百分比，`commands` 统计这些脚本中的 JS 命令行数，包括中途停止后未执行的行。
- `plans` 统计有执行结果的 `execute_until`，含展开后步数分布 `lengths`、平均长度 `average_length`、完成步数 `completed_steps`、暂停原因 `pause_reasons` 和暂停分类 `pause_classes`。`assertions` 与 `expected_interactions` 统计显式断言和已命中的预期业务分支。参数拒绝、客户端取消和整体超时只计入工具调用。
- `run_flows` 按整次 `run_flow` 统计动作数和阶段数，含 `single_action_pct` 与 `average_actions`；用于发现“只是换了工具名、仍在单动作调用”的退化。`plans` 继续按内部阶段计划统计，两者口径不同。
- `timing.elapsed_ms` 是从首次调用到统计时的时间跨度。`busy_ms` 合并并发调用覆盖的时间，`idle_gap_ms` 是没有 MCP 调用在运行的间隔，可能包含模型推理、其他工具和人工等待。`tool_sum_ms` 是各工具耗时之和，并发时会重叠。
- `attach_ms` 包含接管及重试，`attach_retries` 和 `recoveries` 分别统计重试和恢复次数。`cdp_ms` 统计接管后 CDP 命令往返累计耗时，按命令查看 `cdp_by_method_ms`。`action_ms` 和 `check_ms` 是已有结果的短计划内操作与检查耗时；`action_ms_by_name` 按动作类型（click/fill/goto/query_ui 等）拆分动作耗时，用来定位下一步该优化的等待来源。这些指标彼此有重叠，不能直接相加。`cursor_resets` 统计重置次数。
- `vision.unchanged` 记录跳过的重复帧，`return_pct` 是返回图片 Base64 字节占工具返回数据的比例。`vision` 统计 `live_frame` 和 `vision=auto` 返回的全图数、裁剪数及 Base64 字节数。`saved_base64_bytes` 是同批图片全图与实际返回大小的差额，不含本地画面流或落盘截图。

## batch 兼容已有脚本与混合命令

对于已有脚本或 `live` 尚未支持的混合命令，把连续可预测的动作组合成一个批次，在需要重新判断的地方结束。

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

# ── A. 已授权白盒分析：从仓库里读「应该是什么」
aitest contract --repo <后端仓库> --out .aitest/contract/purchase-orders \
                --filter "(order|account)/" \
                --pages .aitest/discovery/pages.json

# ── B. 用户指定黑盒测试：靠实验反推「实际拦了什么」
aitest probe --matrix --open 新增 --submit 保存 --feature <功能名> --route "#/<路由>"

# 2. 按「测试产物目录约定」试跑候选场景，确认后保存进 .aitest/scenarios/
```

| 情况 | 命令 |
|---|---|
| 新功能、没测过 | `explore` 先摸清结构 |
| 浏览器没开目标页 | `open <url>` |
| 想知道「页面有没有变」 | `run` 回放 `explored.yaml` |
| 获准白盒验证业务规则 | `contract` 挖规则 → 补 body → `run` |
| 黑盒验证规则 | `probe --matrix` 实验反推 → `run` |
| 一次性临时操作 | `batch` 手打几行 |
| 操作组件（下拉/日期/树） | `component {kind, label, value}`，走组件配方；`inspect` 看命中了哪份配方 |
| 给新组件学一份配方 | `lab --label 控件 --component select --draft` 出草案 → 补 steps → `lab ... --component library/name --value 值` 验证 |
| 批量学组件库文档 | `lab --learn --url <文档页> --component select,cascader,date-picker --limit 2 --out .aitest/learned` |
| 看哪些组件没适配 | 场景失败时看 `.aitest/learn-queue/`（自动记录 miss 的结构和原因） |
| 单步动一下 / 截一张图 | `act` / `shot` |
| 需要绕过前端验证后端 | 获准接口测试时使用 `api`，不自动复用自定义鉴权头 |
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
| **语义型** | 提醒 < 阻塞、处理方式唯一、编辑不改归属 | 已授权白盒分析时可用代码与 diff；黑盒依据 PRD 与契约 | ✅ `contract` 挖候选 / `probe` 反推 |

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
| `AITEST_HOME` | 浏览器 Profile、会话缓存和日志目录，默认 `~/.aitest`（Windows：`%USERPROFILE%\.aitest`）；不决定项目报告目录 |
| `AITEST_PROJECT` | 显式项目根目录，优先于进程 cwd 和 DSH 会话缓存。未设置时默认使用 MCP 进程当前工作目录；DSH stdio 运行在 `~/.dsh/profiles/*` 时先读 `DSH_SESSION_ID` 的精确会话项目 |
| `DSH_HOME` | DSH 状态根目录，决定会话项目缓存位置；默认 `~/.dsh`。测试必须显式设置或隔离 |
| `DSH_SESSION_ID` | DSH 宿主提供的会话 ID，用于精确选择当前会话的项目记录；没有有效记录时才会回退最近会话 |
| `AITEST_PROFILE` | 有头 Chrome 的持久目录，默认 `<AITEST_HOME>/chrome-profile` |
| `AITEST_HEADLESS_PROFILE` | 无头 Chrome 的持久目录，默认 `<AITEST_HOME>/chrome-profile-headless`。所有站点共用 |
| `AITEST_ENDPOINT` | 固定 CDP 端点，命令行 `--endpoint` 优先 |
| `AITEST_MCP_POLICY` | 兼容启动方式的执行策略，可选 `standard`、`strict` 或 `debug`。单独设置环境变量不会切换默认黑盒 |
| `AITEST_AUTO_START_URL` | 兼容启动模式的浏览器地址，与 `AITEST_ENDPOINT` 互斥 |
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

三者共用同一套浏览器操作实现。Skill 指导 agent 选择工具、安排回滚和标明断言来源，MCP 将操作提供给客户端。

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

- 新会话里问「当前浏览器在哪个页面」或「用 aitest 测一下登录页」，用 MCP 时 agent 应先调 `live_state`，用 CLI 时可先运行 `aitest live --seconds 0`。
- 没触发时，直接说「用 aitest 这个 skill」；或先 `aitest attach` 确认浏览器已接管。
- Skill 只是说明书：CLI / MCP 没配好时，它一样会卡在 `aitest attach`。

装好之后的典型对话：

```text
你：用 aitest 测一下订单页——备注必填，折扣率只能两位小数
agent：aitest attach → dump → explore/probe/contract → 生成场景 → run → 报告
```

走白盒 `contract` 还是黑盒 `probe`，见 [业务测试](references/business-testing.md)；
两条路都会产出可回放的 YAML，而不是一次性操作。

## DSH 独立黑盒工作区

`aitest mcp-serve` 默认按黑盒执行，工作区自动跟随 MCP 进程的当前项目目录。项目报告默认写入 `<项目目录>/.aitest/blackbox/`，不会写到 `~/.aitest/blackbox/`。下面的专用启动方式用于锁定黑盒或限制 DSH 的其他工具。普通 DSH 桌面会话中，`aitest` 的服务策略无法限制客户端的 Shell 和文件工具。专用模式使用独立目录、DSH headless 配置和 MCP 工具白名单，保留桌面配置。

如需独立工作区，首次创建后，在每次任务中直接写明获准测试的地址。更换地址无需改 MCP 配置或重启 DSH。请勿在地址中包含凭据或登录令牌。

```bash
aitest blackbox-init "$HOME/aitest-acceptance"
aitest blackbox-run "$HOME/aitest-acceptance" --check
aitest blackbox-run "$HOME/aitest-acceptance" --task '复测 https://example.com/#/orders 并报告未测项'
```

DSH Desktop 使用 `args: ["mcp-serve"]` 即可。DSH 的 stdio 子进程在 `~/.dsh/profiles/*` 时先按宿主传入的 `DSH_SESSION_ID` 读取精确项目记录，再以最近会话作兼容回退；`DSH_HOME` 决定读取哪个缓存根。**由于 MCP 进程可能在当前会话创建前预热，默认工作区会在首次实际工具调用时重新解析一次**，首个选站/检查调用拿到新会话记录后切换到项目 `.aitest/blackbox`。仅当多个项目在 1 秒内同时更新、无法唯一判断时才回退并设置 `ambiguous=true`；60 秒内其他项目也有更新时继续选择最近项目，但附 `warning` 提示可用 `AITEST_PROJECT` 固定。需要强制指定时，可设置一次 `AITEST_PROJECT=/绝对路径/项目`，或使用 `--blackbox-root /绝对路径/工作区`。在聊天中说“帮我黑盒测试 https://example.com/#/orders”。DSH 使用 `browser_open {"url":"https://example.com/#/orders"}` 打开页面，返回首屏状态、实际来源、`write_guard`、`run_id`、匹配的 `case_ids`，以及当前页的紧凑 `inventory`（含字段、按钮、表格和 `known_suites`），通常无需立即再调用 `page_inventory`。

- 报告路径由 MCP 工作区决定。已有 `~/.aitest/blackbox` 不会自动搬迁，新测试从项目目录启动后会写入项目目录。尚未选站时 `browser_status` 返回 `next=browser_open`，浏览器还未启动。只接受任务中用户指定的 HTTP(S) 地址。MCP 本身无法验证地址是否来自用户，请只对可信客户端启用动态模式。
- 同一显示模式下复用 Chrome。协议、主机或端口变化时切换测试标签页，保存原站报告，为新站重新加载验收计划。浏览器正常跟随重定向，若最终来源改变，自动操作会暂停以便核对站点。切回原站不会重置同一 MCP 进程中已执行的用例。
- 黑盒验收计划按来源隔离，浏览器 Profile 按显示模式共享。需求、历史材料和报告目录仍属于整个工作区。需要隔离材料的项目请分开工作区。
- 只测一个站点时，可在 `blackbox-init` 传 `--url https://example.com` 固定来源。已有固定工作区保留原限制，不开放 `browser_open`。

`blackbox-run` 使用独立的 DSH headless 配置目录，默认 `~/.dsh-aitest-acceptance`，可用 `--dsh-home` 指定。使用前在该目录配置授权模型。可用 `DSH_BIN` 指定可执行文件。每次按工作区元数据生成临时补丁，检查 `--dump-config` 中的已知外部工具和 MCP 配置。`--check` 仅校验配置和已有计划，不调用模型或浏览器。旧工作区缺少 `url` 时从站点根地址启动。普通桌面会话保持原配置。

`quality_report`、`browser_status` 和接管后的 `live_state` 返回 `blackbox`、`policy` 和 `write_guard`。`write_guard=off` 表示页面请求正常发送。托管 Chrome 已退出时，显式调用 `browser_reconnect` 会重新接管相应的持久目录，返回 `session_reset=true`，重新核对登录态和数据后再继续。不会重放动作。

如需直接使用 DSH，也可手动指定启动补丁。

```bash
cd "$HOME/aitest-acceptance"
export DSH_HOME="$HOME/.dsh-aitest-acceptance"
dsh --profile headless --patch "$PWD/dsh-blackbox.yml" --permission-mode read-only '按 AGENTS.md 黑盒测试 https://example.com，核对需求并生成报告。'
```

使用独立的 DSH 配置目录和已授权模型配置。不要为这个 profile 追加通用文件、命令、其他 MCP 或代理工具。`--dump-config` 可检查合并结果。DSH 版本或插件变化后重新检查实际工具清单。该方案限制客户端工具和 MCP 调用路径，不能代替操作系统隔离或站点权限控制。

macOS 若未将 `dsh` 加入 PATH，可将上面命令中的 `dsh` 换成 `"/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"`。普通桌面会话不会自动套用此配置。

- 把授权材料放进 `requirements`、`contracts`、`knowledge`、`scenarios` 或 `regression`。`blackbox_files` 必须显式传 `action`（`list/read/write`），支持列举、分页读取直接子目录内的 Markdown、纯文本、JSON 或 YAML；`read` 需 `path`，`write` 需 `path` 和 `content`，`offset` 超过文件长度会报错。未知参数由服务端返回明确错误（不会暴露 Python 异常）。在 `reports` 和 `evidence` 下只允许新建 Markdown 或 JSON，不能覆盖已有文件。
- `--blackbox-root` 是可选的锁定配置。动态工作区不传 `--auto-start-url`。无头浏览器会保留有效的持久登录态。锁定模式限定工具清单，页面操作仍会真实提交。涉及外部跳转或无法核对身份时先停止。普通 `mcp-serve` 仍保留现有场景和调试功能。
- `tool_help {}` 返回当前开放工具。`tool_help {"name":"network"}` 返回参数和示例。先用 `browser_status` 查看连接，再用 `browser_reconnect` 重新接管原目标。同源目标由 `browser_targets` 列出，获准切换时给 `browser_attach` 传 `target_id`。切换后重新观察页面，不重放之前的动作。
- `network {"path":"/api/orders","view":"schema"}` 从已捕获的响应中读取字段路径和类型。数组以第一项为例，敏感分支停止展开，最多 100 个路径和 7 层。按返回的请求 ID 和路径核对标量，缺失字段不代表业务值为 null。

使用 `run_flow` 将可预测动作分段执行。计划整体预检后逐段运行。`evidence` 只查本段捕获的请求。未捕获或没有取得所需字段时暂停，保留已执行步骤和剩余段数。查询证据只收集值，业务预期仍需显式断言。

```json
{
  "stages": [
    {"name":"查询订单","actions":[{"click":"查询","wait_for":{"response":{"method":"GET","path_exact":"/orders","status":200}}}],"evidence":{"path":"/orders","view":"schema"}},
    {"name":"核对列表","actions":[{"check":{"text":"订单"}},{"query_ui":{"include":["buttons"]}}]}
  ]
}
```

会话结束后，操作者可独立运行 `aitest audit-dsh /path/to/session.v4.jsonl.zstd`。支持未压缩 JSONL，压缩日志需要 `zstd`。审计按调用 ID 去重，输出调用序号、工具名和风险分类，不输出脚本、路径、输入值或工具结果。只根据已记录的调用参数标记线索，不能证明命令执行成功或没有发生其他访问。审计不向黑盒模型开放。

### 黑盒验收与请求审计

同一会话多次复测时，`aitest audit-dsh <会话文件> --turn 3` 仅统计第 3 轮，保留原始调用序号。`metrics`、`quality_report` 中的 `write_audit` 统计已接管页面可见的非 GET/HEAD/OPTIONS 请求，包含页面后台请求。`window` 是观察到该请求时的工具窗口，不能证明请求因果关系。`recent` 仅展示最近 30 条，不存请求体、URL 或响应内容。`writes` 按状态统计 `successful/rejected/failed/unknown`，`readbacks` 区分 `verified/pending/failed/observed`：只有 passed 的实际 GET/HEAD 断言且方法、路径兼容时才将写请求标为 verified，普通 GET 只算 observed；`needs_readback` 是尚未 verified 的写请求数。`test_data` 另行记录显式登记的测试数据。HTTP 2xx 不能单独证明数据已修改或已恢复。

授权的历史 Markdown 可放在 `regression/`，支持 `D1`、`FT-1`、`BUG-01` 标题和表格。`acceptance.regression.missing` 列出尚未匹配预置 ID 的历史问题，这些问题会使验收结果标记为 `review`。`save_evidence {"case_id":"BUG-01"}` 将本轮 PNG 关联到对应测试点。查看小范围控件用 `live_frame {"selector":"#preview","scale":2}`，倍率 1–4，要求唯一且完整可见，超限或歧义时不回传整页。

默认黑盒、锁定黑盒和普通测试都采用被动网络监听。`browser_status` 和 `quality_report` 返回 `network_policy=audit`、`write_guard=off`。`policy=strict` 限制工具能力。浏览器按站点自身规则发送请求，支持自定义接口、统一网关及跨端口部署。登录、查询、增删改和人工点击均无需配置路径清单。操作可能真实改变数据，请核对环境和账号。黑盒不缓存请求体，缓存 JSON 响应时会对识别到的敏感字段脱敏。

日常测试直接用 `browser_open`、`run_suite`；单用例兼容用 `run_flow`，通用模式和直接调用仍兼容 `execute_until`。默认允许页面提交。显式 `allow_writes=false` 会对某些提交动作做预检，并在观察到意外请求后暂停后续步骤，无法阻止已经发出的请求。`write_audit` 按请求统计，不能推断实际新增了多少业务数据。

如需可复用的验收计划，可准备 `acceptance.yaml`，对应需求放在 `requirements/` 或 `contracts/`。动态工作区还可放置 `plans/*.yaml`，按 `origin` 选取，每个来源一份。`writes`、`authorized` 和 `cleanup` 都可省略。显式 `authorized: false` 仍会禁止执行该计划。提供 `writes` 时，事后核对方法、完整 URL 和次数，缺少或多出请求会标记 `write_mismatch`。未声明 `writes` 且没有回查时，`residual: null` 表示无法仅凭请求判断是否有数据残留。已发送的请求不会自动重放。若配置了 `cleanup`，观察到测试请求后按计划执行，声明了 `writes` 时至少需要命中一项。以下为示例。

```yaml
origin: https://example.com
cases:
  change-title:
    source: requirements/settings.md
    expected: 标题更新并恢复
    authorized: true
    test:
      writes: [{method: PUT, url: https://example.com/value}]
      stages:
        - name: 修改
          actions:
            - click: 保存
              wait_for: {response: {method: PUT, path_exact: /value, status: 200}}
              expect: {text: 新标题}
    cleanup:
      writes: [{method: PUT, url: https://example.com/value}]
      stages:
        - name: 恢复
          actions:
            - click: 恢复
              wait_for: {response: {method: PUT, path_exact: /value, status: 200}}
              expect: {text: 原标题}
```

1. `quality_report {}` 列出预置用例，`blackbox_files` 按返回的 `next` 顺序读完 `source`。读取记录证明工具返回过文本，无法证明模型理解了内容。
2. `acceptance_run {"case_id":"change-title"}` 对同一用例在当前进程只执行一次。测试、恢复分别限时 90 秒。请求核对与页面断言分别记录，恢复结果应结合回查确认。
3. `quality_report` 和正常退出会写入 `reports/acceptance-*.json`。覆盖率以预置用例为准，自由测试可查看 `write_audit`。`writes_dispatched` 为兼容保留，范围仅是预置计划的 `planned_writes_dispatched`；同时给出 `exploration_writes_dispatched`、`write_audit_total`、`readbacks_verified` 和 `writes_dispatched_scope`，不要再把旧字段当作全部自由探索写请求。`mode=exploration` 时顶层状态为 `exploration_review`，`planned_cases=0`、`coverage_pct=null`，并单列 `exploration_runs/observed/verified/paused`；有预置计划时才是 `mode=acceptance`。完整视口留证用 `save_evidence`，观察时用 `live_frame`。

### 自由探索与自主回查

黑盒模式下，`run_suite` 的每个用例用 `id`（可再加顶层 `case_id` 前缀）标识，`run_flow` 可带 `case_id`，`field_validation_batch` 的每组字段生成独立记录；隐藏的旧工具直接调用仍兼容。`quality_report.acceptance.exploration` 统计自由执行记录，返回断言和 `evidence_details`（含 `case_id`、`assertion_id`、`cursor`、`request_ids`、截图原因）。完整记录随 `quality_report`、`save_evidence` 或正常退出写入验收 JSON；保存截图不会清空已写入的 `metrics` 和 `write_audit`。多次执行同一编号保留各次结果。预置用例的 `coverage_pct` 单独计算，没有计划时保持 `null`。

| `verification` | 依据 |
|---|---|
| `verified` | 已完成且显式检查通过，仅代表实际检查的条件 |
| `observed` | 动作完成但没有显式检查，不能据此判业务通过 |
| `paused` | 计划遇到异常或断言失败，查看 `readback.recovery` |
| `review` | 字段校验没有全部通过或原值恢复待核对 |

`readback` 自动汇总最近 10 笔请求的编号、方法、路径、状态、`outcome` 和完成情况，`status` 区分 verified/observed/pending。用 `network` 传唯一的 `request_id` 和 `fields` 可进一步读取已有响应。若执行前后都有唯一主表，则比较可见表格的前 50 行，返回行数、是否变化及发生变化的行列位置，编号从 1 开始。位置改变也可能来自排序或筛选，请按业务键回查确认。暂停时结合 `pause`、`recovery` 给出的阶段位置、候选控件和写请求，只继续尚未完成的动作。显式 `expect`/`check` 的结果进入 `assertions` 并带实际值、cursor、请求和证据引用；没有工具断言的完成动作只算 observed。

权限树用 `query_ui {"include":["tree"]}` 查看完整路径，按返回的 `path` 设置勾选。`mixed` 只用于断言。拖拽使用真实鼠标事件，`table.order` 校验唯一单元格文本所在行的相对顺序。两端须可同时定位。示例按实际界面替换目标。

```json
{"case_id":"role-order","stages":[
  {"name":"权限联动","actions":[
    {"tree_check":{"path":["企业端","全选"],"checked":true},
     "expect":{"tree_check":{"path":["企业端","任务","查看"],"checked":true}}}
  ]},
  {"name":"拖动并确认顺序","actions":[
    {"drag":{"from":{"selector":".handle","row":"角色甲"},"to":"角色乙"},
     "expect":{"table":{"order":["角色乙","角色甲"]}}}
  ]}
]}
```

`save_evidence` 可关联动态 `case_id`，不要求预置计划。`blackbox_files` 可读回本轮在 `reports/` 下新建且未被修改的 Markdown 或 JSON。局部查看支持 `live_frame {"selector":"img","mode":"region","wait_ms":800}`，多目标时返回候选位置，再传从 0 开始的 `index`。无需通过外部工具裁剪。运行 `python3 tests/benchmark/autonomous.py` 可在本机临时页面验证上述流程。

### 矩阵、拒绝路径和字段校验

`run_flow` 的每一段可以用 `matrix_edit` 替代 `actions`。它打开编辑层，验证每个目标单元格当前与期望值相反，逐项设置、核对、填表、提交，等待指定响应和抽屉关闭，再重开核对并关闭。仅传需要翻转的单元格。普通模式需要 `allow_writes=true`。黑盒模式可直接执行。也可把阶段放入 `acceptance.yaml` 的 `test.stages`，在 `cleanup.stages` 声明反向修改和恢复原因。若页面不会自动关闭或需要额外服务器回查，请使用显式 `actions` 补充验证。

```yaml
- name: 修改并回查
  matrix_edit:
    dialog: {action: 编辑, title: 编辑设置, row: 测试企业}
    cells: [{group: 采购, row: 交货方式, column: 必填, checked: true}]
    fill: {修改原因: 验收临时修改}
    save: 保存
    response: {method: PUT, path_exact: /value, status: 200}
    close: 关闭
```

`execute_until` 和 `run_flow` 支持 `open_dialog`、`checkbox`、`expect_rejection` 以及 `busy` 等待条件。矩阵列表按顺序逐项核对，命中歧义时暂停。表头使用 `row: 全选`，禁用项或半选状态不能冒充操作成功。

```json
{"stages":[{"name":"检查配置","actions":[
  {"open_dialog":{"action":"编辑","title":"编辑设置"}},
  {"check":{"busy":false}},
  {"checkbox":[{"group":"采购","row":"全选","column":"必填","checked":true},{"group":"采购","row":"交货方式","column":"必填","checked":false}]},
  {"query_ui":{"include":["matrix"]}}
]}]}
```

预期重复拒绝可用 `{"expect_rejection":{"action":"保存","response":{"method":"POST","path_exact":"/settings","status":409},"error":"已有设置","unchanged":{"rows":1}}}`。执行前先核对基线，执行后核对响应、报错和同一页面条件。页面未变化不能单独证明服务端没有写入。普通短计划要求 `allow_writes=true`，黑盒会话默认允许页面提交。

`field_validation.validation_trigger` 支持 `input`、`change`、`blur`、`auto` 和 `submit`。默认 `auto` 在输入后触发失焦。`submit` 仅触发浏览器原生约束检查，实际提交需使用获准的提交计划。若上次错误仍在且没有新错误事件，结果标记 `unconfirmed_error` 供复核。

### DSH Desktop 补丁预览

`aitest blackbox-init <空目录> --desktop-profile ~/.dsh/profiles/desktop/cordis.patch.yml` 会额外生成 `dsh-desktop.patch.yml`。补丁按插件 ID 禁用已识别的桌面操作、外部执行、通用文件工具和其他 MCP，复用已有 `mcp-aitest` 条目。该命令不会写回桌面配置。请在隔离配置中核对合并后的实际工具清单。`audit-dsh` 单独统计 `desktop_tool` 和 `desktop_input` 调用线索。

## 接入 MCP

MCP 把同一套能力暴露成工具，客户端可以直接调用，不用让模型敲命令行。
只配置 `mcp-serve` 即可。默认启动动态黑盒，自动创建并复用 `~/.aitest/blackbox/`，设置 `AITEST_HOME` 时使用其下的 `blackbox/`。无需初始化目录或预设网址。

```bash
aitest mcp-serve          # stdio，行分隔 JSON-RPC
```

### 在 DSH 对话里选择浏览器窗口

| 对话 | 模型调用 |
|---|---|
| “测试 https://example.com” | `browser_open {"url":"https://example.com"}`，首次默认有头 |
| “用无头浏览器测试 https://example.com” | `browser_open {"url":"https://example.com","headless":true}` |
| “切到无头模式” | `browser_open {"headless":true}` |
| “把浏览器显示出来” | `browser_open {"headless":false}` |

`browser_open` 在黑盒和普通测试中都支持 `headless`。同一浏览器会话内省略该字段时沿用当前选择。切换时重新打开最近指定的地址，不迁移未保存表单，也不重放操作。同一来源同一页面路径（含 hash 路由）已经接管时，不要再调用 `browser_open`；切换 hash 路由请在 `run_suite` 内用 `goto`（同 URL 为 no-op），确实需要重载页面用 `reload` 动作。只有换站、path 级换页或切换显示模式才用 `browser_open`。`browser_status` 返回 `headless`、`profile_kind` 和 `reused_browser`，可用于核对显示方式和登录态来源。DSH 客户端的 `headless` 配置名与浏览器显示方式相互独立。

- 所有有头站点使用 `aitest chrome` 的测试目录，默认 `~/.aitest/chrome-profile`，可由 `AITEST_PROFILE` 或 `AITEST_HOME` 指定。已保存且有效的登录态可以复用。macOS/Linux 识别到同目录的可见调试浏览器时只新开测试标签页。无法确认已占用的目录时请检查冲突，不会自动关闭其他浏览器。
- 所有无头站点共用 `~/.aitest/chrome-profile-headless`，不按站点创建目录或另启 Chrome。`AITEST_HEADLESS_PROFILE` 可单独覆盖。两种模式不互相复制登录信息。重启后可复用仍有效的持久 Cookie 和本地存储。不同域名仍遵循浏览器的存储规则，同一主机不同端口可能共享 Cookie，换站后请核对账号。
- 显示窗口不改变网络策略。登录态过期时可从页面重新登录。普通测试直接接管已有标签页时沿用原窗口状态。

### MCP 执行策略

| 用户在对话中的要求 | aitest 行为 |
|---|---|
| “测试 https://example.com 的订单查询” | 默认黑盒。`browser_open` 打开可见窗口，可直接进行页面测试 |
| “这次用普通测试，接管已登录的页面” | `test_mode` 创建普通测试会话，可复用现有调试浏览器。普通模式无黑盒写拦截 |
| “切回黑盒” | 关闭对应普通会话，恢复黑盒操作，普通测试标识随即失效 |

客户端在用户明确要求普通测试时调用 `test_mode {"mode":"standard"}`。模型在后续普通调用中携带返回的 `standard_session`，共用工具直接传该字段，普通专属工具用 `standard_call` 传该字段、`tool` 和 `arguments`。结束时调用 `test_mode`，传 `mode=blackbox` 和当前标识。标识仅在当前 MCP 进程内有效。省略标识的调用始终走默认黑盒，错误或已关闭的标识会被拒绝。

切换意图由客户端模型识别，MCP 无法独立验证聊天原文。需强制禁止普通模式时使用 `--mode blackbox` 或 `--blackbox-root <工作区>`，这两种启动方式均不开放切换工具。`--mode standard` 固定为普通模式。为兼容已有脚本，未指定工作模式和工作区时，显式传入 `--endpoint`、`--match`、`--auto-start-url`、`--allow-js` 或 `--policy` 仍走原有接管和执行策略。仅继承环境变量不会让 `mcp-serve` 退出默认黑盒。

普通模式的执行策略由 `--policy` 或 `AITEST_MCP_POLICY` 指定。对话切换的普通测试采用 `standard` 策略并禁用原始 JS。

| 模式 | `batch` | 原始 JS |
|---|---|---|
| `standard` | 保留已有命令，整批预检 | 默认关闭，可在启动时显式指定 `--allow-js` |
| `strict` | 只接受限定的控件、查询和断言命令，禁用独立写 API 和 `allow_irreversible` | 始终关闭 |
| `debug` | 兼容调试脚本 | 开启，仅用于受信的测试环境 |

策略检查 MCP 批次、场景、执行计划、回滚和清理中的原始 JS。CLI 独立运行时保持原有行为。策略只作用于本 MCP 服务，页面操作仍可能触发写入。`metrics.js.commands` 记录提交的批次 JS 行数，`metrics.policy.batch_js_started` 记录实际开始执行的行数，`policy.blocked` 记录拒绝的调用次数。

#### 查询网络证据和页面布局

`network` 传入 `fields` 时仅检查已捕获的 XHR/Fetch JSON 响应。默认选取精确路径下最近的 GET 200，指定 `origin` 可区分多个接口来源，指定 `request_id` 可核对具体请求。返回 `ts`、`matches` 和 `state`。`view=summary` 唯一命中时同时附 `response_schema` 与最多 20 个脱敏 `response_fields` 预览，模型不必连续调用 summary→schema→fields；可再用显式 `fields` 深查特定路径。截断、未就绪或无法读取的响应不返回字段值。对象和数组只返回类型及长度。字段名及值按敏感特征脱敏，仍需限制查询范围。401/403 时检查权限，历史成功响应不能证明当前操作成功。

```json
{"path":"/api/orders","method":"GET","status":200,"fields":["data.total","data.rows.0.name"]}
```

`query_ui` 支持通过 `selector` 筛选可见元素，返回 `elements`。`styles` 只读取排版、尺寸、颜色等常用计算样式，`attributes` 只读取角色、输入约束及无障碍状态等限定属性。

```json
{"selector":".ant-drawer-title","include":["text","bounds","styles","attributes"],"limit":3}
```

#### 回归提醒和临时数据

从被测项目根目录启动服务。首次 `live_state` 按当前页面来源查找项目或站点的 `reports`，有历史记录时附带 `regression`。结构化报告按已登记站点或来源匹配。最近 20 个 `*/report.md` 可识别 `D1` 和 `FT-01` 编号，优先匹配报告头声明的页面来源。报告中的文字仅作复查线索。需要指定其他目录或手动补充时用 `regression_check`。

在 `run_scenario` 参数里附加 `test_data` 可跟踪一组已获授权的临时数据。创建或修改步骤写入原场景，场景须提供 `mutates`、`cleanup` 和 `verify_cleanup`。只在用户已明确授权的范围内设置 `authorized`。删除需回查 404 或 410，恢复或停用需回查具体业务字段。台账记录在对应产物目录的 `reports/test-data/`，`metrics.test_data` 显示本进程最近 30 条记录。中断或清理核对失败会保留 `pending_review`，停用成功仍会标注 `residual=true`。

```json
{"path":"/absolute/path/to/scenario.yaml","test_data":{"alias":"order-probe","authorized":true,"recovery":"restore"}}
```

### MCP 工具一览

| 工具 | 作用 |
|---|---|
| `batch` | 兼容已有命令脚本和混合控件批次 |
| `act` | 单个意图动作（**调试/兜底**；返回同样自带一行状态，不必再补 `page_state`） |
| `page_state` | 结构化回读当前页（路由/表格/表单/提示语）；只在要字段明细/表格内容时调 |
| `run_scenario` | 跑 YAML 场景（断言、回滚门禁、报告）；稳定场景用它，别用 `batch` 重放 |
| `api` | 指定或按精确路径解析来源后调用接口 |
| `shot` | 截图 |
| `inspect_feature` | 获取短引用、快照或 `since` 之后的变化 |
| `live_state` | 读取连接内状态或事件增量，可控制画面流 |
| `query_ui` | 按区域、类别和名称查询控件与校验，按需读取字段值 |
| `live_frame` | 按需读取最新 JPEG 或变化区域 |
| `run_suite` | 黑盒默认入口；一次提交 8–24 个业务用例并连续执行，不足 8 个直接拒绝 |
| `run_flow` | 单用例兼容入口（黑盒清单隐藏）；多阶段执行，必须包含验证条件 |
| `execute_until` | 通用/隐藏兼容入口；单步动作，出现计划外状态立即暂停 |
| `replay_suite` | 直接回放 `saved_suite`，无需重新规划 |
| `field_validation_batch` | 一次验证 2–8 个字段的即时校验，恢复并回读原值 |
| `field_validation` | 单字段兼容入口（黑盒清单隐藏） |
| `page_inventory` | 一次盘点当前页或批量切换指定页签，恢复原页签 |
| `regression_check` | 复查历史失败、计划遗漏及手写报告中的缺陷 |
| `plan_tests` | 传最近的 `snapshot_id` 只生成候选点，或用 `path` / `plan` 预检计划 |
| `execute_plan` | 一次调用执行已确认的步骤，输出独立报告目录 |
| `verify_persistence` | 只读 GET 核对指定业务字段或已删除状态 |
| `diagnose_failure` / `get_evidence` | 查询最近一次场景或计划的失败分类和步骤证据 |
| `coverage` / `metrics` | 查询最近计划覆盖、服务端调用次数、字节数和耗时 |
| `layout` | 检查视口内的遮挡和截断风险 |

默认黑盒先用 `browser_open` 传用户提供的地址，它已附带当前页的紧凑 `inventory`，无需立刻再盘点；已接管后用 `live_state {}` 获取页面状态，并用 `run_suite` 一次提交并执行至少 8 个业务用例，不再有 `partial` 豁免。切换同源 hash 路由用 `run_suite` 的 `goto`（同 URL 为 no-op）；需要重载当前页面用 `reload` 动作，不要重复 `browser_open`。同一用例内合并连续动作和最终断言。遇到同名按钮可用 `{"click":{"text":"查看","row":"唯一行文本"}}` 限定目标。需要进一步判断时读取事件增量。用 `metrics` 的 `calls`、`run_flows` 和 `suites` 查看当前服务进程中调用次数、流程动作数和批处理情况。

普通模式接管浏览器时可用 `--endpoint` / `--match` 和 `AITEST_ENDPOINT`。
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
保存后重启 DSH 或重载 profile。先用 `mcp__aitest__browser_status` 核对 `mode=blackbox`，首次打开页面后应看到 `network_policy=audit` 和 `write_guard=off`。
若要用普通模式自动启动固定地址的无头 Chrome，将 `args` 改为 `["mcp-serve", "--auto-start-url", "https://example.com", "--headless"]`，并替换成已授权的测试地址。有头和无头首次使用时分别登录。
普通模式要固定调试端点时，在 `config` 里加 `env: { AITEST_ENDPOINT: "http://127.0.0.1:9333" }`。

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
aitestlib/live.py         业务事件、增量游标和状态缓存
aitestlib/executor.py     短计划、条件等待和异常暂停
aitestlib/query_ui.py     页面语义查询和字段脱敏
aitestlib/vision.py       关键帧、语义裁剪和重复帧过滤
aitestlib/field_cases.py  字段边界测试与恢复
aitestlib/unattended.py   托管浏览器的启动和回收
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
- 窗口被遮挡或桌面锁定时，画面更新和动画可能停滞。无人值守任务可用无头模式，系统休眠仍会影响执行。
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
