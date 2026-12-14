### 组件配方（下拉/日期/树这类控件）

复杂控件优先走配方，而不是手写点击序列：

```yaml
- component: {kind: select, label: 城市, value: 上海}     # 下拉
- component: {kind: tree, label: 区域, value: 杭州}       # 树形下拉（会自动展开折叠节点）
- component: {kind: date, label: 日期, value: "2026-11-27"}
```

配方在 `aitestlib/components/recipes/<库>/<组件>.yaml`，只描述「怎么认、怎么点、怎么验」；
命中不到或执行失败会自动回退到通用启发式，失败会记 `component_miss` 并写进报告。
加一个组件 = 加一份 YAML，不用改 Python；用户目录 `~/.aitest/components/recipes/` 可覆盖基线。

学一个新控件：

```bash
aitest inspect 城市                      # 结构特征 + 命中的配方 + 匹配度
aitest lab --label 城市 --component select --draft        # 出配方草案
aitest lab --label 城市 --component element-plus/select --value 上海   # 按配方验证一次

# 批量学习：扫组件库文档页里的 demo，自动取值、自动验证、写草案
aitest lab --learn --url https://element-plus.org/en-US/component/select.html \
  --component select,date-picker --limit 2 --library element-plus --out .aitest/learned
```

`--learn` 的取值规则：下拉/树取第一个可用选项，级联取两级路径（`浙江/杭州`），日期取今天，时间取 09:30；
通过验证的配方写进 `--out/<库>/`，没通过的写进 `--out/drafts/` 等人工补步骤，汇总在 `--out/learn-report.md`。

运行场景时如果命中不到配方，会把这次 miss 写进 `.aitest/learn-queue/<时间>-<场景>.json`
（含控件文案、结构、失败原因），下次拿它去 `lab --draft` 补配方即可。

上传 / 分页 / 弹窗仍是内置动作：`upload`、`paginate`、`layer` 断言（`expect {layer: true}`）。

断言：`columns` `rows` `layer_rows` `route` `text` `no_text` `field({标签:{required,value,error}})`
`notification` `message` `error` `request({method,path,status,query,body_contains})` `write` `no_write`

`no_text` 用来核对"删掉/清空后不该再出现"，`text` 只能证明还在。

> `layer_rows` 只统计**当前可见页签**的行（antd 的隐藏 tabpane 不算），断言值就是肉眼看到的行数。
