## 测试产物目录约定

以**被测项目根目录**下的 `.aitest/` 存放产物。CLI 从该项目根目录执行。MCP 调用给 `path`、`report`、`shots`、`journal` 传该项目下的绝对路径。开始前先检查 `scenarios/` 是否已有对应场景，按需创建有产物的目录。同一个项目里测多个网站时，启用站点隔离，每个网站一套 `.aitest/sites/<站点>/`，避免 `pages.json` 和同名场景互相覆盖。

| 路径 | 内容 |
|---|---|
| `.aitest/sites/<站点>/` | 一个网站的整套产物，结构和下面各项一致。先用 `aitest site current` 拿到根目录（可直接 `$(aitest site current)`），再拼 `scenarios/`、`reports/` 等。 |
| `.aitest/aitest.json` | 站点登记表：`default_site` 与各站点 `origin`，由 `aitest site add/use` 维护，不要手改格式以外的内容。 |
| `.aitest/scenarios/<功能>.<用例>.yaml` | 已验证、可直接回放的场景。文件名用英文小写和短横线，例如 `purchase-orders.audit-cancel.yaml`。共用前置以 `_` 开头，`--suite` 会跳过这些片段。 |
| `.aitest/discovery/` | `explore --out .aitest/discovery` 的 `pages.json` 和 `scenarios/*.explored.yaml`。录制用 `record --out .aitest/discovery/recordings/<功能>`，保留各自的页面记录和 `*.draft.yaml`。`suggest` 用 `--out` 把候选断言放在这里。 |
| `.aitest/contract/<功能>/`、`.aitest/probe/` | 代码推导的规则和场景草稿、黑盒探测的 `*.probe.yaml`。确认步骤、断言和回滚并试跑通过后，把可复用的用例放进 `scenarios/`。 |
| `.aitest/fixtures/<功能>/` | 多次回放需要用到的固定图片、附件或数据。通用测试图片用 `fixture_image` 或 `upload.image` 生成到系统临时目录。 |
| `.aitest/reports/<运行编号>/` | 本次的 `<场景名>.md`、可选的 `summary.md`。套件可用 `suite.<场景名>.md`。需要保留结构化回读、脱敏请求响应或调试日志时，放在本次报告的 `evidence/` 下。 |
| `.aitest/shots/<运行编号>/` | 本次的失败截图和必要截图。用 CLI `--shots` 或 MCP `shots` 指定目录。CLI 套件的多个场景会按场景文件名分子目录。 |
| `.aitest/tmp/<运行编号>/` | 测试完成后可丢弃的临时脚本、中间数据和调试日志。 |
| `.aitest/journals/<运行编号>.json` | 需要断点恢复的单场景检查点。续跑使用原检查点和运行编号。 |
| `.aitest/home/` | 项目将 `AITEST_HOME` 指向这里时存放会话缓存，仅留本机。Chrome 登录态不要每个项目复制一份：用 `AITEST_PROFILE` 指到全局 profile（如 `~/.aitest/chrome-profile`），复用已配置的 `AITEST_HOME` 和 CDP 会话。 |

每次新运行用同一个新编号关联报告、截图和检查点，格式为 `YYYYMMDD-HHMMSS-场景名`，重名时加短后缀。已有场景继续使用原路径。报告和证据保存前移除口令、Cookie、Token 和真实个人信息。
场景里的 `shot` 用不带扩展名的短名，由执行器写入本次截图目录。单独截图时显式传本次截图目录下的文件路径。

```bash
aitest_run_id="$(date +%Y%m%d-%H%M%S)-purchase-orders-readonly"
aitest run .aitest/scenarios/purchase-orders.readonly.yaml \
  --report ".aitest/reports/$aitest_run_id/purchase-orders.readonly.md" \
  --shots ".aitest/shots/$aitest_run_id"
```

### 多站点：一个网站一个产物目录

同一项目目录下测多个网站时，先登记站点，产物就不会混：

```bash
aitest site add b2b-enterprise --origin https://enterprise.example.com
aitest site add b2b-admin --origin https://admin.example.com
aitest site use b2b-enterprise    # 设为默认（写进 .aitest/aitest.json）
aitest site current               # 当前产物根；未启用站点时是 .aitest
aitest site list                  # 各站点 origin、产物数量、旧布局残留
```

产物根按 `--site` / `AITEST_SITE` → 页面 origin 命中登记站点 → `default_site` → 旧 `.aitest/` 解析。显式指定站点而页面 origin 与登记不一致时会报错，防止把 B 站产物写进 A 站；确实要写加 `--allow-site-mismatch`。已有扁平产物用 `aitest site migrate <站点名>` 预览，`--apply` 才移动。`aitest clean` 同时覆盖旧布局与各站点。

### 清理测试产物

测试结束后用 `aitest clean` 预览满 7 天的截图和 `.aitest/tmp/` 文件。清理某一轮时传 `--run-id <运行编号>`。`--older-than <天数>` 可指定保留期，另有 `--include-evidence` 可把报告下的 `evidence/` 纳入清理。对用户已授权清理的范围，先预览，再用相同参数加 `--apply` 执行。报告正文、场景、固定样本、检查点和登录态均在清理范围之外。


## 起手式（只做一次）

```bash
# 自动定位 Chrome/Chromium/Edge，用独立 profile 起调试端口（跨平台）
aitest chrome --url https://<目标站点>
# 在里面登录一次，之后一直复用；`aitest attach` 验证
```

`aitest chrome` 的 profile 默认在 `<AITEST_HOME>/chrome-profile`，持久保存登录态。`--port 0` 可让 Chromium 分配端口。多个项目共用一个浏览器登录态时，设 `AITEST_PROFILE="$HOME/.aitest/chrome-profile"`，profile 就不再跟着每个项目的 `AITEST_HOME` 走。
启动失败时它会打印 Chrome 自己的日志路径（`<AITEST_HOME>/logs/chrome-*.log`）和原因：profile 不可写、残留 SingletonLock、端口占用都会直接说明；Chrome 的子进程沙箱在宿主沙箱里起不来时会自动加 `--no-sandbox` 重试一次。显式指定 `--profile` / `AITEST_PROFILE` 时输出会标出它不是默认 profile——登录态不共用，不要静默换 profile。

### 起浏览器：先提权，别换 profile

登录态在默认 profile（`~/.aitest/chrome-profile`，或你设的 `AITEST_PROFILE`）。agent 的文件沙箱（workspace-write）会同时挡住两件事：Chrome 写不了该目录的 `SingletonLock`，Chrome 自己的子进程沙箱也起不来。正确顺序：

1. **对这条启动命令申请提权/放行，保持默认 profile**。在 DSH 里给 `bash` 调用带 `sandbox_permissions: "danger-full-access"`，`justification` 写明“需要写 `~/.aitest/chrome-profile` 的 `SingletonLock`，复用已有登录态”；这是为这次启动申请的最小范围放行（具体范围以宿主审批提示为准）。
2. 没有审批通道，或用户明确要隔离登录态时，才用 `--profile <目录>` 起**新 profile**；起之前先说明“这是新登录态，需要重新登录”。
3. 已经有浏览器在跑就用 `aitest attach`，不要为了“重来一次”反复 `aitest chrome` / 换目录；一个 profile 对应一个实例。

看到 `profile 目录不可写 … Operation not permitted`、`该 profile 已有浏览器在运行`、或日志里的 `SingletonLock` / `sandbox initialization failed`，都按 1 → 2 → 3 处理，**不要先换 profile**。

要自己起浏览器时，关键是 `--remote-debugging-port` + 独立的 `--user-data-dir`。

Chrome 136+ 起，**默认 profile 不允许开调试端口**，必须显式 `--user-data-dir`。

三个常被踩的前提：

```bash
# 浏览器里没有目标页时，别手搓 /json/new：aitest 自己开并接管
aitest open https://<目标站点>

# 沙箱/只读 HOME 下，会话缓存写到工作区（不设也只会 warn 一次，不影响使用）
export AITEST_HOME="$PWD/.aitest/home"
# 登录态全机共用一份，避免每个项目各复制一份 chrome-profile
export AITEST_PROFILE="$HOME/.aitest/chrome-profile"

# 排查连接时只读本机候选，不连接调试端口
aitest env --offline
```

省略 `--endpoint` / `AITEST_ENDPOINT` 时，CLI 和 MCP 共用端点发现逻辑，优先检查会话和 profile 记录，然后检查 macOS/Linux 上 Chromium 主进程声明的端口，最后兼容旧版的 9222。多个候选同时匹配时，按提示指定端点。

在需要逐条审批终端命令的宿主中，先把命令写入工作区的 `.aitest/tmp/<运行编号>/`，然后直接执行 `aitest batch --file <命令文件> --match <目标>`。已有 YAML 时直接用 `aitest run`。这两条命令会自行完成接管。遇到权限拒绝时，对同一条批处理或场景命令申请放行即可。普通人工终端也可用 stdin。

**登录态只在浏览器进程活着时有效。** 不少管理端把 token 放 `sessionStorage`
（切标签页不丢、浏览器一退出就丢），这时 profile 里的 cookie 也救不回来：
一次崩溃 + 图形验证码重登，实测能吃掉 10 分钟以上。所以：

- 一个会话**只起一次浏览器**，别随手 `pkill` / 重启；`attach` 不通先看 `aitest env` 的 `browser` 行。
- 崩了先 `aitest env` 看上次接管的标签页 URL，再 `aitest open <同一个 URL>` 重开，别从首页重新点进去。
- 能改就让前端把 token 落到 `localStorage` / cookie（持久 profile 才管得住）；改不了就守着"别重启"。
