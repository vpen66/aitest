# 计划与结果

## 从测试点到用例

用 `plan_tests` 传 `{"plan":{"feature":"订单","operations":["新增","编辑"],"strategies":["required","persistence"],"fields":[{"label":"金额","required":true}]}}`。`operations` 生成待确认点，不自动点击。结合业务文档补成如下计划，未知点留在 `pending`。`aitest plan plan.yaml` 可离线检查。

```yaml
version: 1
feature: 订单查询
site: qa
revision: v1
scenarios:
  search:
    source: 验收标准 ORDER-01
    risk: high
    min_level: 3
    steps:
      - fill: {企业编号: '1'}
      - click: 查询
        wait_for: {response: {method: GET, path_exact: /orders, status: 200}}
        expect:
          response:
            method: GET
            path_exact: /orders
            query_equals: {enterprise_id: '1'}
            json:
              code: {equals: 0}
              data: {length: 1, any: {enterprise_id: {equals: 1}}}
          table: {query: 测试企业, matches: 1}
  detail:
    depends_on: [search]
    source: 验收标准 ORDER-02
    steps:
      - open: {row: 测试企业, action: 查看}
        expect: {layer: 订单详情, no_write: true}
pending:
  - {name: 另一授权角色的详情权限, risk: high}
```

`aitest execute plan.yaml --out .aitest/reports --model 模型标签` 会在独立运行目录生成 `quality.json`、`quality.md`、`defects.md` 和步骤报告。全部通过返回 0，有失败、待确认、阻塞或证据不足返回 1，配置错误返回 2。MCP `execute_plan` 使用 `out` 指定报告根，返回 `review` 时继续读取证据。不要直接重跑。

定义跨角色场景时用 CLI `--workers workers.yaml`，场景 `role` 对应 worker 的 `scope`，每次执行都检查账号守卫。共享同一数据的步骤留在同一场景。`depends_on` 指向场景 ID，前置通过才执行。`parallel: true` 允许隔离 worker 并行，`resources: [order-1]` 等资源冲突会分批。普通场景和指定角色按序执行。多浏览器不共享页面状态。将业务主键写在变量或测试数据中。

## 精确验证

- `wait_for` 是就绪条件，计划必须有结果断言。`match: first|last|unique` 默认 last，`count: 2` 或 unique 观察完整 timeout 窗口。按 `method`、`origin`、`path_exact`、`query_equals` 和 `body_contains` 选择请求后才比状态和响应。重复查询键写为有序数组。旧 `query` 和 `response_contains` 是子串匹配。
- 请求体使用 `body_json`，响应使用 `json`，直接 API 用 `expect_json`。路径如 `data.0.id`，`$` 表示根。支持 `equals`、`not_equals`、`exists`、`type`、`equals_decimal`、`gt/gte/lt/lte`、`length`、`contains`、`any`、`equals_field`、`lt_field`、`gt_field`。金额期望用十进制字符串。可选安装 `pip install '.[schema]'` 后使用 `response.schema` 或 `api.expect_schema` 验证本地 JSON Schema。截断的 JSON 无法作为完整证据。
- `verify_persistence: {path: /orders/1, expect_json: {amount: {equals_decimal: '10.00'}}}` 是场景步骤，MCP 同名工具直接传花括号中的参数。接口来源不唯一时指定 `base`。场景 `verify_cleanup` 使用相同配置，删除可校验 `expect_status: 404`。用已确认的业务键验证自己的记录。读回单独发起一次 GET，避免重复提交。
- `layout: {selector: 'button, input'}` 检查视口、遮挡和截断。布局风险复核时用 `shot` 获取截图，结合界面设计判断。刻意省略文字、横向滚动和遮罩可能合理。

## 组合和探索

规则计划沿用 `actions`、`rules`、`boundary` 和 `{{参数}}`。`decision` 与 `equivalence` 接受多行 `{input: {amount: '0'}, expected: {message: 请填写正数}}`。`pairwise: {channel: [A, B], mode: [X, Y], enabled: [true, false]}` 用于共享预期的组合。不可把同一预期套给业务结果不同的组合。

```yaml
graph:
  start: list
  source: 验收标准 ORDER-03
  max_depth: 4
  max_paths: 10
  setup: [{goto: '#/orders', wait_for: {text: 新增}}]
  transitions:
    - {id: open, from: list, to: form, steps: [{click: 新增}], expect: {layer: true}}
    - {id: close, from: form, to: list, steps: [cancel], expect: {layer: false}}
```

按最短前置路径覆盖声明的边。每条路径从 setup 重建初始状态。`forbidden: true` 表示以已授权的负向操作验证拒绝结果，该边不会用于到达新状态。`graph.defaults` 传场景级变量、清理策略等。未到达路径保留在待确认项。

## 判断结果并复用

证据等级按实际通过的检查计算。L0 动作或就绪，L1 页面，L2 网络交互，L3 结构化业务字段，L4 写入后显式读回，L5 带前置关系的不同角色业务验证。L4 和 L5 仍需核对业务键和实际关联。观测来源不能自动认定为业务正确。清理 `executed` 仅表示动作执行，`verified` 表示额外读回通过。

使用 `aitest learn 运行目录/quality.json --out 新文件.yaml` 生成待确认的缺陷模式，复核后加入业务知识文件。`--knowledge 文件.yaml` 只加载同 `site`、`feature`、`revision` 的规则。只有 `confirmed: true` 的知识库规则可执行。按 `aitest trend --reports .aitest/reports --feature 功能名` 查看变化，比较模型时保持测试计划、隔离数据和测试环境一致。
