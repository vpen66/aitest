"""仅向黑盒会话开放明确的输入目录、报告和页面工具。"""
import json
from pathlib import Path
import sys

import yaml

from .web_semantics import http_origin

INPUTS = ('requirements', 'contracts', 'scenarios', 'knowledge', 'regression')
OUTPUTS = ('reports', 'evidence')
TOOLS = frozenset({'live_state','live_frame','query_ui','network','execute_until','field_validation',
                   'find','table','options','layout','metrics','inspect_feature','tool_help','run_flow',
                   'browser_status','browser_targets','browser_attach','browser_reconnect','blackbox_files'})
DISABLE = ('tool-bash','tool-pwsh','tool-jobs','tool-fs','tool-fs-search','tool-skill','tool-web',
           'tool-workflow','tool-agent-team','tool-subagent','tool-subagent-control','tool-subagent-fork',
           'tool-plugin-manager','tool-registry-ptc','upstream-skills','skill-filesystem')


def skill_text():
    return (Path(__file__).parent / 'blackbox_skill.md').read_text(encoding='utf-8')


def init_workspace(path, url, command=None):
    origin = http_origin(url)
    if not origin or not url.startswith(('http://', 'https://')):
        raise ValueError('黑盒工作区需要明确的 HTTP(S) 测试地址')
    root = Path(path).expanduser().resolve()
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError('请指定新的或空的工作区，已有文件不会覆盖')
    skill = skill_text()
    root.mkdir(parents=True, exist_ok=True)
    for name in (*INPUTS,*OUTPUTS):
        (root / name).mkdir()
    guide = root / '.agents/skills/aitest-blackbox'
    guide.mkdir(parents=True)
    (guide / 'SKILL.md').write_text(skill,encoding='utf-8')
    (root / 'AGENTS.md').write_text(skill.split('---',2)[-1].strip()+'\n', encoding='utf-8')
    (root / '.aitest-blackbox.json').write_text(json.dumps({'origin':origin})+'\n',encoding='utf-8')
    config = {'serverName':'aitest','transport':'stdio','command':str(Path(command or sys.argv[0]).absolute()),
              'args':['mcp-serve','--blackbox-root',str(root),'--auto-start-url',url], 'toolCallTimeoutMs':180000}
    overlay = [{'id':key,'disabled':True} for key in DISABLE]
    overlay.append({'insert':[{'id':'mcp-aitest','name':'@deepseek-ai/dsh-mcp-client','config':config}]})
    (root / 'dsh-blackbox.yml').write_text(yaml.safe_dump(overlay,sort_keys=False,allow_unicode=True),encoding='utf-8')
    return root


class Workspace:
    def __init__(self, root):
        self.root = Path(root).resolve(strict=True)
        self.origin = json.loads((self.root / '.aitest-blackbox.json').read_text(encoding='utf-8'))['origin']
        if not self.origin or http_origin(self.origin) != self.origin:
            raise ValueError('黑盒工作区来源配置无效')

    def files(self, action='list', path=None, content=None, offset=0):
        if action == 'list':
            return sorted(str(p.relative_to(self.root)) for d in INPUTS for p in (self.root / d).glob('*')
                          if p.is_file() and p.suffix in ('.md','.txt','.json','.yaml','.yml') and p.resolve()==p)[:200]
        if not isinstance(path,str) or not path:
            raise ValueError('指定工作区相对路径')
        rel = Path(path)
        if rel.is_absolute() or len(rel.parts)!=2 or '..' in rel.parts:
            raise ValueError('只允许目录/文件名')
        file = self.root / rel
        if file.resolve() != file:
            raise ValueError('拒绝符号链接')
        if action == 'read' and rel.parts[0] in INPUTS and file.suffix in ('.md','.txt','.json','.yaml','.yml'):
            if type(offset) is not int or offset < 0 or file.stat().st_size > 4_000_000:
                raise ValueError('offset 需为非负整数，单个文件限 4 MB')
            text = file.read_text(encoding='utf-8')
            return {'content':text[offset:offset+12000],'next':offset+12000 if len(text)>offset+12000 else None}
        if action == 'write' and rel.parts[0] in OUTPUTS and file.suffix in ('.md','.json'):
            if not isinstance(content,str) or not 0<len(content)<=500000:
                raise ValueError('报告需要 1–500000 个字符')
            with file.open('x',encoding='utf-8') as stream:
                stream.write(content)
            return {'saved':path}
        raise ValueError('输入只读，报告仅可新建 Markdown 或 JSON')


async def command(args):
    try:
        root = init_workspace(args.directory, args.url)
        print(f'工作区 {root}\nDSH 配置 {root / "dsh-blackbox.yml"}')
    except (OSError,ValueError) as exc:
        print(str(exc),file=sys.stderr)
        return 2
