## 主线：先判断有没有代码

两条路都从同一个起点开始（接管浏览器），第 2 步起分叉：

```bash
# 0. 保持已登录的浏览器运行。后续命令会自动接管，排查时可用 aitest env --offline。

# 1. 不管黑白，都先让 AI 自己走一遍：页面结构 + 真实接口 + 页面级回归
aitest explore --current --out .aitest/discovery --feature purchase-orders --deep

# ── A. 有代码（白盒）：从仓库里读"应该是什么"
aitest contract --repo <后端仓库> --out .aitest/contract/purchase-orders \
                --filter "(order|account)/" \
                --pages .aitest/discovery/pages.json

# ── B. 没代码（黑盒）：靠实验反推"实际拦了什么"
aitest probe --matrix --open 新增 --submit 保存 --feature <功能名> --route "#/<路由>"

# 2. 按「测试产物目录约定」试跑候选场景，确认后保存进 .aitest/scenarios/
# 报告自动标记 source。已有可回放场景时直接复用。
```

人只做两件事：**登录一次**、**看报告里的 FAIL**。拿不到代码就走 B，一样能出可回放的回归集。


## 断言从哪来（决定成败）

| 类型 | 例子 | 来源 | 自动？ |
|---|---|---|---|
| **观测型** | 列名、行数、必填标记、请求参数、提示语原文 | 当前实测值 | ✅ `explore` / `suggest` 生成，带 `# [auto]` |
| **语义型** | 提醒<阻塞、处理方式唯一、编辑不改归属 | 有代码：后端代码/文档/diff<br>没代码：黑盒探测反推 | ✅ `contract` 挖候选 / `probe` 实验反推 |

`[auto]` 只证明"和刚才一样"，**不证明业务对错**——从现状反推期望，会把 bug 冻结成期望。

`contract` 扫三类合同字面量：校验注解 `message`、`throw new XxxException("...")`、`*_MESSAGE` 常量；
状态码由异常类型推定（Conflict→409 / BadRequest→400 / NotFound→404）。
实测一个 Maven 多模块后端：270 条规则、205 条拿到真实路径（**必须带 `--pages`**——只靠静态路由常量类，很多路径拼不出来）。

### 语义断言优先用负向请求

```yaml
- api: {method: PUT, path: /api/xxx/2, body: {annual_quota: 0}, expect_status: 400, expect_body: "必须大于0"}
```

期望被拒 ⇒ **零写入**，所以唯一性、金额区间、长度上限、枚举合法性这些"只能在服务端证明"的规则，
既安全又可重复。正向请求才会改数据，必须配 `rollback`。

## 黑盒模式（拿不到代码时）

这是给"只有 UI、没有仓库"的场景准备的：**规则不读代码，靠实验反推**。

```bash
aitest probe --matrix --open 新增 --dry-run
aitest probe --matrix --open 新增 --submit 保存 --feature order --route "#/orders"
aitest probe --field 金额 --open 新增 --submit 保存 --values ",0,-1,1.234,abc"
```

探测候选可能被站点接受并写入。使用授权测试环境，以 `--submit` 指定实际按钮。
工具记录浏览器 `invalid` 事件、HTTP 响应、提示与弹层状态，遇到请求或未能分类的结果就停止整轮。
查看 `*.probe.json` 的实测证据。`*.probe.yaml` 只从明确的浏览器校验生成字段断言草案。
页面或需求定义的业务结果由测试人员确认后写入场景。

新场景优先从 `record` 或当前页面回读取得控件的实际名称、角色和作用域。录制会保留操作顺序，含点击的草稿标记为 `mutates: true`，回放前检查回滚安排。`filter.fields` 填写字段，`filter.apply` 指定筛选按钮；省略 `apply` 时只填写。同名控件可用 `selector`、`row` 或 `context` 限定范围。同源 iframe 和开放 Shadow DOM 中的常见控件可用 `context` 指定宿主。

### 黑盒的边界（别假装能越过去）

- 探不到 **UI 没暴露**的规则（后端有、前端没入口的限制）
- 探不到**业务意图**（只能知道"当前实现接受什么"）
- 单账号探不出**权限矩阵**
- 要靠**跨字段极值组合**才能逼近组合规则（A 大 B 小、重复业务键），`--matrix` 只做单字段

### 和白盒交叉校验才是金矿

同一条规则两边都写：代码说"提醒必须小于阻塞"，实测却放过了 ⇒ 要么实现有 bug，要么部署版本不对。
（`aitest compare` 还没做，目前靠 agent 对两份报告人工比对。）
