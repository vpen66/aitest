"""命令行参数声明。"""
from __future__ import annotations

import argparse
from pathlib import Path

from .cleanup import DEFAULT_RETENTION_DAYS
from .fixtures import DEFAULT_IMAGE_SIZE, IMAGE_FORMATS
from .scenario import CONTROL_ACTIONS
from .cli_browser import (
    cmd_attach,
    cmd_dump,
    cmd_inspect_control,
    cmd_act,
    cmd_open,
    cmd_chrome,
    cmd_env,
    cmd_api,
    cmd_shot,
    cmd_fixture_image,
    cmd_clean,
    cmd_site
)
from .cli_explore import (
    cmd_batch,
    cmd_live,
    cmd_record,
    cmd_probe,
    cmd_contract,
    cmd_explore,
    cmd_suggest,
    cmd_mcp,
    cmd_inspect_component,
    cmd_lab,
    BATCH_HELP
)
from .cli import (
    cmd_generate,
    cmd_run,
    cmd_replay_suite,
)


def build_parser():
    p = argparse.ArgumentParser(prog="aitest", description="让 agent 像人一样看页面、点页面")
    p.add_argument("--endpoint",
                   help="固定 CDP 端点（也可设 AITEST_ENDPOINT，未指定时自动发现）")
    p.add_argument("--match", help="按 url/title 子串选择标签页")
    p.add_argument("--site", help="产物写进 .aitest/sites/<站点>/（也可设 AITEST_SITE）")
    p.add_argument("--allow-site-mismatch", action="store_true",
                   help="站点登记的 origin 与当前页面不一致时也继续")
    from . import __version__
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("attach", help="接管浏览器并打印当前页面").set_defaults(func=cmd_attach)

    op = sub.add_parser("open", help="打开目标站点并接管（没有标签页时用）")
    op.add_argument("url")
    op.add_argument("--settle", type=float, default=1.5)
    op.set_defaults(func=cmd_open)

    ch = sub.add_parser("chrome", help="定位并启动带调试端口的浏览器（跨平台）")
    ch.add_argument("--port", type=int, help="端口（默认取 --endpoint / AITEST_ENDPOINT，否则 9222；0 为自动分配）")
    ch.add_argument("--profile", help="测试目录（默认有头 chrome-profile，无头 chrome-profile-headless，均位于 AITEST_HOME）")
    ch.add_argument("--url", help="启动后打开这个地址")
    ch.add_argument("--browser", help="浏览器可执行文件路径（默认自动查找）")
    ch.add_argument("--timeout", type=float, default=15.0, help="等待调试端口就绪的秒数")
    ch.add_argument("--dry-run", action="store_true", help="只打印命令，不启动")
    ch.add_argument("--no-sandbox", action="store_true",
                    help="关闭 Chrome 自身沙箱（宿主沙箱里 Chrome 子进程起不来时用；失败会自动重试一次）")
    ch.add_argument("--disable-gpu", action="store_true", help="禁用 GPU（渲染异常时用）")
    ch.add_argument('--headless', action='store_true', help='无窗口运行并减少后台节流')
    ch.set_defaults(func=cmd_chrome)

    en = sub.add_parser("env", help="打印会话/登录态位置，给出锁死用的环境变量")
    en.add_argument("--offline", action="store_true", help="只列出候选端点，不连接浏览器")
    en.set_defaults(func=cmd_env)

    d = sub.add_parser("dump", help="结构化回读当前页面")
    d.add_argument("--json", action="store_true")
    d.set_defaults(func=cmd_dump)

    find = sub.add_parser("find", help="按关键词查找当前页面或弹层的可见控件")
    find.add_argument("query")
    find.add_argument("--limit", type=int, default=12)
    find.set_defaults(func=cmd_inspect_control)

    options = sub.add_parser("options", help="展开下拉并列出当前渲染的候选项")
    options.add_argument("label")
    options.add_argument("--row")
    options.add_argument("--search")
    options.add_argument("--limit", type=int, default=12)
    options.set_defaults(func=cmd_inspect_control)

    table = sub.add_parser("table", help="读当前表格的列和行，可按关键词筛选")
    table.add_argument("query", nargs="?", default="")
    table.add_argument("--scope", choices=["auto", "page", "layer"], default="auto")
    table.add_argument("--selector", help="多个可见表格时指定表格 CSS 选择器")
    table.add_argument("--limit", type=int, default=12)
    table.set_defaults(func=cmd_inspect_control)

    insp = sub.add_parser("inspect", help="看控件结构特征与命中的组件配方")
    insp.add_argument("target", nargs="?")
    insp.add_argument("--selector")
    insp.add_argument("--json", action="store_true")
    insp.set_defaults(func=cmd_inspect_component)

    lab = sub.add_parser("lab", help="组件实验台：出配方草案 / 按配方验证")
    lab.add_argument("--url")
    lab.add_argument("--label")
    lab.add_argument("--selector")
    lab.add_argument("--component", default="select", help="组件名或已保存的配方名（library/component）")
    lab.add_argument("--library", default="custom")
    lab.add_argument("--value")
    lab.add_argument("--draft", action="store_true")
    lab.add_argument("--learn", action="store_true", help="批量学习：按组件名扫页面 demo 并自动验证")
    lab.add_argument("--limit", type=int, default=2, help="--learn 时每种组件最多学几个 demo")
    lab.add_argument("--out")
    lab.set_defaults(func=cmd_lab)

    a = sub.add_parser("act", help="执行单个动作")
    a.add_argument("action", choices=["click", "fill", "select", "goto", "component", *CONTROL_ACTIONS])
    a.add_argument("text")
    a.add_argument("value", nargs="?")
    a.add_argument("--role")
    a.add_argument("--row")
    a.add_argument("--search", help="选择远程下拉选项前输入的搜索文字")
    a.add_argument("--settle", type=float, default=0.8)
    a.set_defaults(func=cmd_act)

    b = sub.add_parser("batch", help="从文件或 stdin 执行一组命令", epilog=BATCH_HELP,
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    b.add_argument("--file", type=Path, help="从 UTF-8 命令文件读取，无需 shell 重定向")
    b.add_argument("--keep-going", action="store_true", help="发生错误后继续独立动作")
    b.add_argument("--allow-irreversible", action="store_true", help="允许 files 场景留下写入")
    b.set_defaults(func=cmd_batch)

    live = sub.add_parser('live', help='持续输出页面事件，或执行遇到异常就暂停的短计划')
    mode = live.add_mutually_exclusive_group()
    mode.add_argument('--seconds', type=int, default=30, help='观察秒数，默认 30，0 只看当前状态')
    mode.add_argument('--file', type=Path, help='执行包含 actions 的 YAML 计划')
    live.add_argument('--allow-writes', action='store_true', help='允许 submit 和继续执行已发生写请求的计划')
    live.add_argument('--vision', action='store_true', help='开启本地图像变化检测，输出变化区域')
    live.set_defaults(func=cmd_live)

    rec = sub.add_parser("record", help="录制：点一遍生成 pages.json + 场景骨架")
    rec.add_argument("--out", help="产物目录（默认按站点解析，一般是 .aitest/sites/<站点>）")
    rec.add_argument("--feature", default="feature")
    rec.add_argument("--seconds", type=int, help="自动停止（默认 Ctrl+C）")
    rec.set_defaults(func=cmd_record)

    pb = sub.add_parser("probe", help="黑盒探测：边界值矩阵反推字段规则")
    pb.add_argument("--field")
    pb.add_argument("--matrix", action="store_true", help="自动读表单字段，按类型跑边界矩阵")
    pb.add_argument("--feature", default="probe")
    pb.add_argument("--route")
    pb.add_argument("--out-dir")
    pb.add_argument("--values", help="逗号分隔；留空用默认矩阵（空/0/-1/三位小数/非数字/超长）")
    pb.add_argument("--open", help="先点这个按钮打开弹窗（如 新增）")
    pb.add_argument("--submit", help="明确指定用于探测的提交按钮（执行提交时必填）")
    pb.add_argument("--out", help="把结果写成 json")
    pb.add_argument("--dry-run", action="store_true", help="只列出识别到的字段，不提交（安全）")
    pb.set_defaults(func=cmd_probe)

    ct = sub.add_parser("contract", help="从后端代码推导语义断言候选（校验注解/业务异常/常量）")
    ct.add_argument("--repo", default=".")
    ct.add_argument("--out", help="规则和场景的输出目录（默认 <站点>/contract）")
    ct.add_argument("--filter", help="只扫路径匹配该正则的文件")
    ct.add_argument("--max-per-domain", type=int, default=40)
    ct.add_argument("--pages", help="explore 产出的 pages.json，用来补全真实接口路径")
    ct.set_defaults(func=cmd_contract)

    exp = sub.add_parser("explore", help="AI 自己走一遍：零人工点击生成 pages.json + 场景")
    exp.add_argument("--out", help="产物目录（默认按站点解析，一般是 .aitest/sites/<站点>）")
    exp.add_argument("--feature", default="feature")
    exp.add_argument("--deep", action="store_true", help="列出控件候选，重新匹配已确认的弹层入口")
    exp.add_argument("--current", action="store_true", help="从当前标签页开始，只探索当前页面")
    exp.add_argument("--open-action", help="确认当前页的弹层入口，传控件精确名称")
    exp.add_argument("--close-action", help="弹层内关闭控件的精确名称，省略时用 Esc")
    exp.add_argument("--reuse", action="store_true", default=True,
                     help="复用上次 pages.json：结构签名没变的路由跳过重摸（默认已开，保留兼容）")
    exp.add_argument("--fresh", dest="reuse", action="store_false",
                     help="忽略上次 pages.json，整页重摸")
    exp.add_argument("--menu", action="append", help="探索指定导航入口，按实际名称精确匹配，可重复传入")
    exp.add_argument("--max-pages", type=int, default=20)
    exp.set_defaults(func=cmd_explore)

    sug = sub.add_parser("suggest", help="跑一遍并生成候选断言（带 [auto] 标记）")
    sug.add_argument("scenario")
    sug.add_argument("--out")
    sug.add_argument("--allow-irreversible", action="store_true")
    sug.set_defaults(func=cmd_suggest)

    from . import blackbox, dsh_audit
    audit = sub.add_parser('audit-dsh', help='只读审计指定 DSH 会话，输出工具使用与越界线索')
    audit.add_argument('session', type=Path, help='session.v4.jsonl.zstd 或 JSONL')
    audit.add_argument('--turn',type=int,help='仅统计指定 DSH 用户轮次，保留原会话调用序号')
    audit.set_defaults(func=dsh_audit.command)
    workspace = sub.add_parser('blackbox-init', help='生成独立黑盒工作区、Skill 和 DSH 配置')
    workspace.add_argument('directory', type=Path)
    workspace.add_argument('--url', help='可选。指定时锁定站点，省略时在 DSH 对话中提供测试地址')
    workspace.add_argument('--desktop-profile',type=Path,help='读取现有 cordis.patch.yml 的工具 ID，生成独立桌面补丁预览')
    workspace.set_defaults(func=blackbox.command)
    launch = sub.add_parser('blackbox-run',help='核对 DSH 专用配置后，在独立 headless 会话运行黑盒验收')
    launch.add_argument('directory',type=Path)
    launch.add_argument('--check',action='store_true',help='只检查配置和授权文件，不启动模型和浏览器')
    launch.add_argument('--task',default='',help='本轮补充任务，不要传入凭据')
    launch.add_argument('--dsh-home',type=Path,default=Path.home()/'.dsh-aitest-acceptance')
    launch.set_defaults(func=blackbox.launch)

    m = sub.add_parser("mcp-serve", help="以 MCP server 方式运行（stdio）")
    m.add_argument('--mode', choices=['blackbox','standard'], help='固定工作模式。省略时默认黑盒，可在对话中明确请求普通测试')
    m.add_argument('--blackbox-root', type=Path, help='指定工作区并锁定黑盒模式。默认自动创建 ~/.aitest/blackbox')
    m.add_argument('--policy', choices=['standard','strict','debug'],help='显式选择兼容模式的工具策略')
    m.add_argument('--allow-js', action='store_true', help='显式允许 standard 模式运行原始 JS')
    m.add_argument('--auto-start-url',
                   help='首次操作自动启动浏览器，默认显示窗口。仅限授权测试 URL')
    m.add_argument('--headless',action='store_true',help='固定启动地址时使用持久化无头浏览器。动态会话由 browser_open 指定')
    m.set_defaults(func=cmd_mcp)

    gen = sub.add_parser("generate", help="从业务规则和动作生成可运行的场景 YAML")
    gen.add_argument("plan", help="规则文件（YAML）")
    gen.add_argument("--out", required=True, help="生成场景的套件目录")
    gen.set_defaults(func=cmd_generate)

    r = sub.add_parser("run", help="跑一个场景 yaml（或 --suite 跑一个目录）")
    r.add_argument("scenario", nargs="?")
    r.add_argument("--suite", help="跑目录下全部 *.yaml（跳过 _ 前缀的前置片段）")
    r.add_argument("--changed", metavar="BASE", help="按相对 Git 基准的改动以及 covers 选择场景")
    r.add_argument("--list", action="store_true", help="只列出选中场景，不连接浏览器")
    r.add_argument("--workers", metavar="YAML", help="用独立浏览器和测试数据并行执行 parallel: true 场景")
    r.add_argument("--only", help="只跑这些 tag 块，逗号分隔；第一个 tag 之前的前置步骤永远跑")
    r.add_argument("--report")
    r.add_argument("--param", action="append", default=[], metavar="NAME=VALUE", help="传入场景 parameters 声明的值，可重复")
    r.add_argument("--journal", help="将单场景检查点保存到指定文件")
    r.add_argument("--resume", action="store_true", help="核对并继续指定检查点")
    r.add_argument("--shots", help="截图目录，多个套件场景按文件名分子目录")
    r.add_argument("--stop", dest="stop", action="store_true", default=True, help="首个失败后停止（默认）")
    r.add_argument("--keep-going", dest="stop", action="store_false", help="失败后继续后续独立步骤")
    r.add_argument("--allow-irreversible", action="store_true", help="允许无法回滚的写操作")
    r.set_defaults(func=cmd_run)

    rp = sub.add_parser("replay-suite", help="不经过模型，回放 run_suite 固化的 scenarios/suite-*.json")
    rp.add_argument("suite", help="黑盒工作区 scenarios/suite-*.json")
    rp.add_argument("--allow-writes", action="store_true", help="允许固化套件执行写入动作")
    rp.add_argument("--on-pause", choices=["stop", "continue"], default="stop")
    rp.add_argument("--timeout-seconds", type=int, default=150)
    rp.set_defaults(func=cmd_replay_suite)

    api = sub.add_parser("api", help="向唯一接口来源发起一次请求")
    api.add_argument("method")
    api.add_argument("path")
    api.add_argument("--body")
    api.add_argument("--base", help="接口 HTTP(S) origin，缺少唯一的实测来源时必填")
    api.add_argument("--full", action="store_true", help="打印完整响应体（默认超出 2000 字截断）")
    api.set_defaults(func=cmd_api)

    s = sub.add_parser("shot", help="截图（可只截某个元素）")
    s.add_argument("path", nargs="?")
    s.add_argument("--out", help="输出路径（等价于 path）")
    s.add_argument("--selector", help="只截这个 CSS 选择器命中的元素")
    s.set_defaults(func=cmd_shot)

    img = sub.add_parser("fixture-image", help="生成用于上传测试的临时图片，打印绝对路径")
    img.add_argument("--format", choices=IMAGE_FORMATS, default="png")
    img.add_argument("--width", type=int, default=DEFAULT_IMAGE_SIZE)
    img.add_argument("--height", type=int, default=DEFAULT_IMAGE_SIZE)
    img.set_defaults(func=cmd_fixture_image)

    clean = sub.add_parser("clean", help="预览过期截图和临时产物，可显式执行删除")
    clean.add_argument("--project", default=".", help="被测项目根目录（默认当前目录）")
    scope = clean.add_mutually_exclusive_group()
    scope.add_argument("--older-than", type=int, default=DEFAULT_RETENTION_DAYS, metavar="天数",
                       help=f"按文件修改时间清理（默认 {DEFAULT_RETENTION_DAYS} 天，0 表示不保留近期文件）")
    scope.add_argument("--run-id", help="清理指定运行的产物，按运行编号匹配目录")
    clean.add_argument("--include-evidence", action="store_true", help="同时清理报告下的 evidence/ 文件")
    clean.add_argument("--apply", action="store_true", help="实际删除，默认预览")
    clean.set_defaults(func=cmd_clean)

    st = sub.add_parser("site", help="登记站点：每个网站一个 .aitest/sites/<站点>/ 产物目录")
    st.add_argument("action", choices=["list", "current", "add", "use", "migrate"])
    st.add_argument("name", nargs="?", help="站点名（add/use/migrate 需要）")
    st.add_argument("--origin", help="站点 origin，如 https://enterprise.example.com")
    st.add_argument("--project", default=".", help="被测项目根目录（默认当前目录）")
    st.add_argument("--apply", action="store_true", help="migrate 时真的移动文件，默认预览")
    st.set_defaults(func=cmd_site)
    from .cli_quality import add_commands
    add_commands(sub)
    return p
