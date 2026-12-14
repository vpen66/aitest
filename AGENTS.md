# 项目验证

- 本仓库是 Python 3.10+ CLI。依赖声明在 `pyproject.toml`。
- 从仓库根目录运行 `python3 -m compileall -q aitestlib`、`./aitest run --help` 和 `git diff --check`。
- 浏览器集成验证使用 `aitest chrome` 启动隔离配置并登录授权测试环境。用 `aitest attach` 检查接管后，传入相同 `--endpoint` 和 `--match` 运行目标 YAML。采购草稿场景与测试报告存放在本地 `.aitest/`。
