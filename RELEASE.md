## 安装 aitest

下载下方 `.whl`，在下载目录中使用 `uv tool install ./文件名.whl` 或 `pipx install ./文件名.whl` 安装。运行 `aitest doctor --offline` 检查安装。使用浏览器功能时需要本机已安装 Chrome、Chromium 或 Edge。

- **MCP** 使用 stdio，命令为 `aitest`，参数为 `mcp-serve`。桌面客户端建议填写命令的绝对路径。
- **Agent Skill** 下载 `aitest-skill-*.zip`，将完整的 `aitest` 文件夹解压到客户端的 skills 目录，保留 `references/`。
- **源码与校验** `.tar.gz` 是 Python 源码发行包。`SHA256SUMS` 包含安装包、源码发行包和 Skill 压缩包的校验值。

仅在有权测试的环境操作。请求记录和截图可能包含敏感信息，分享前请脱敏。

[安装与使用说明](https://github.com/vpen66/aitest#readme) · [反馈问题](https://github.com/vpen66/aitest/issues)
