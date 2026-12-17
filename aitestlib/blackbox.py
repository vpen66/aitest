"""仅向黑盒会话开放明确的输入目录、报告和页面工具。"""
import json
import hashlib
from copy import copy
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import yaml

from .web_semantics import http_origin

INPUTS = ('requirements', 'contracts', 'scenarios', 'knowledge', 'regression')
OUTPUTS = ('reports', 'evidence')
TOOLS = frozenset({'live_state','live_frame','query_ui','network','execute_until','field_validation',
                   'field_validation_batch','page_inventory','find','table','options','layout','metrics','inspect_feature','tool_help','run_flow','run_suite',
                   'replay_suite',
                   'browser_status','browser_targets','browser_attach','browser_reconnect','blackbox_files',
                   'acceptance_run','quality_report','save_evidence'})
HIDDEN_TOOLS = frozenset({'execute_until', 'run_flow', 'field_validation'})
DISABLE = ('tool-bash','tool-pwsh','tool-jobs','tool-fs','tool-fs-search','tool-skill','tool-web',
           'tool-workflow','tool-agent-team','tool-subagent','tool-subagent-control','tool-subagent-fork',
           'tool-plugin-manager','tool-registry-ptc','upstream-skills','skill-filesystem')


def skill_text():
    return (Path(__file__).parent / 'blackbox_skill.md').read_text(encoding='utf-8')


def headless_overlay(root, url=None, command=None):
    args = ['mcp-serve','--blackbox-root',str(root)]
    if url:
        args.extend(['--auto-start-url',url])
    config = {'serverName':'aitest','transport':'stdio','command':str(Path(command or sys.argv[0]).absolute()),
              'args':args, 'toolCallTimeoutMs':180000}
    overlay = [{'id':key,'disabled':True} for key in DISABLE]
    overlay.append({'insert':[{'id':'mcp-aitest','name':'@deepseek-ai/dsh-mcp-client','config':config}]})
    return overlay, config


def desktop_overlay(profile, config):
    """只从用户指定的桌面配置提取插件 ID，不复制账号、密钥或其他 MCP 配置。"""
    items = yaml.safe_load(Path(profile).read_text(encoding='utf-8')) or []
    if not isinstance(items, list):
        raise ValueError('DSH 桌面配置需要 Cordis 补丁列表')
    disabled = set(DISABLE) | {'ui-cua'}
    existing = False
    for block in items:
        if not isinstance(block, dict):
            continue
        for entry in [block, *block.get('insert', [])]:
            if not isinstance(entry, dict) or not entry.get('id'):
                continue
            key = entry['id']
            if key == 'mcp-aitest':
                existing = True
            elif entry.get('name') in ('@deepseek-ai/dsh-cua','@deepseek-ai/dsh-mcp-client'):
                disabled.add(key)
    result = [{'id':key,'disabled':True} for key in sorted(disabled)]
    mcp = {'id':'mcp-aitest','name':'@deepseek-ai/dsh-mcp-client','config':config}
    result.append(mcp if existing else {'insert':[mcp]})
    return result


def target_origin(url):
    if (not isinstance(url,str) or not url.startswith(('http://','https://')) or '\\' in url
            or any(c.isspace() or ord(c)<32 for c in url)):
        raise ValueError('需要不含空白和凭据的 HTTP(S) 测试地址')
    origin = http_origin(url)
    if not origin or '%' in origin:
        raise ValueError('需要不含凭据的 HTTP(S) 测试地址')
    return origin


def init_workspace(path, url=None, command=None, desktop_profile=None):
    metadata = {'dynamic':True} if url is None else {'origin':target_origin(url),'url':url}
    root = Path(path).expanduser().resolve()
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError('请指定新的或空的工作区，已有文件不会覆盖')
    skill = skill_text()
    root.mkdir(parents=True, exist_ok=True)
    for name in (*INPUTS,*OUTPUTS):
        (root / name).mkdir()
    if url is None:
        (root / 'plans').mkdir()
    guide = root / '.agents/skills/aitest-blackbox'
    guide.mkdir(parents=True)
    (guide / 'SKILL.md').write_text(skill,encoding='utf-8')
    (root / 'AGENTS.md').write_text(skill.split('---',2)[-1].strip()+'\n', encoding='utf-8')
    (root / '.aitest-blackbox.json').write_text(json.dumps(metadata)+'\n',encoding='utf-8')
    overlay, config = headless_overlay(root, url, command)
    (root / 'dsh-blackbox.yml').write_text(yaml.safe_dump(overlay,sort_keys=False,allow_unicode=True),encoding='utf-8')
    if desktop_profile:
        desktop = desktop_overlay(desktop_profile,config)
        (root/'dsh-desktop.patch.yml').write_text(yaml.safe_dump(desktop, sort_keys=False, allow_unicode=True),encoding='utf-8')
    return root


class Workspace:
    @staticmethod
    def _dsh_project_info(project_cwd=None):
        """Resolve the most recently active DSH session project when stdio cwd is a profile.

        DSH's stdio MCP client currently starts child processes from the profile
        directory, while the session project is persisted separately. Restrict
        this fallback to DSH profile directories so ordinary CLI usage never
        inspects DSH state or selects an unrelated project.
        """
        current = Path(project_cwd or os.getcwd()).expanduser().resolve()
        info = {'project':current, 'source':'cwd', 'session_file':None,
                'ambiguous':False, 'warning':None}
        dsh_home = Path(os.environ.get('DSH_HOME') or (Path.home() / '.dsh')).expanduser().resolve()
        profiles = dsh_home / 'profiles'
        try:
            current.relative_to(profiles)
        except ValueError:
            return info

        sessions = dsh_home / 'storages' / 'session_projcache' / 'sessions'
        if not sessions.is_dir():
            return info

        def candidate(file):
            try:
                metadata = json.loads(file.read_text(encoding='utf-8'))
                identity = metadata.get('record', {}).get('identity', {})
                cwd = identity.get('cwd')
                if not isinstance(cwd, str) or not cwd:
                    return None
                project = Path(cwd).expanduser().resolve()
                return project if project.is_dir() else None
            except (OSError, ValueError, json.JSONDecodeError, TypeError, AttributeError):
                return None

        session_id = os.environ.get('DSH_SESSION_ID')
        exact = None
        if session_id:
            name = session_id if session_id.endswith('.json') else session_id + '.json'
            exact = sessions / name
            if exact.is_file():
                project = candidate(exact)
                if project:
                    return {**info, 'project':project, 'source':'dsh_session_cache',
                            'session_file':str(exact)}
                info['warning'] = 'DSH 当前会话记录没有有效项目目录，使用兼容回退'

        candidates = []
        for file in sessions.glob('*.json'):
            project = candidate(file)
            if project:
                candidates.append((file.stat().st_mtime_ns, project, file))

        if not candidates:
            if info['warning'] is None and session_id and exact is not None and not exact.is_file():
                info['warning'] = 'DSH 当前会话缓存不存在，使用兼容回退'
            return info
        candidates.sort(key=lambda item: item[0], reverse=True)
        newest_time, newest_project, newest_file = candidates[0]
        # If two projects were updated at the same time, choosing one silently
        # could put evidence in the wrong repository. Keep the safe profile cwd
        # fallback in that rare multi-session case.
        if any(project != newest_project and newest_time - timestamp <= 1_000_000_000
               for timestamp, project, _ in candidates[1:]):
            return {**info, 'source':'profile_cwd_fallback', 'ambiguous':True,
                    'warning':'多个 DSH 会话项目近期同时更新，无法唯一判断；使用兼容回退，请显式设置 AITEST_PROJECT'}
        warning = info.get('warning')
        if any(project != newest_project and newest_time - timestamp <= 60_000_000_000
               for timestamp, project, _ in candidates[1:]):
            warning = '使用最近更新的会话项目；其他项目也在 60 秒内更新，如需固定请设置 AITEST_PROJECT'
        if session_id and exact is not None and not exact.is_file():
            warning = 'DSH 当前会话缓存不存在，使用最近会话兼容回退'
        elif not session_id and warning is None:
            warning = '未提供 DSH_SESSION_ID，使用最近会话兼容回退'
        return {**info, 'project':newest_project, 'source':'dsh_session_cache_latest',
                'session_file':str(newest_file), 'warning':warning}

    @staticmethod
    def _dsh_project_from_session_cache(project_cwd=None):
        """兼容旧调用：只返回解析出的项目目录。"""
        return Workspace._dsh_project_info(project_cwd)['project']

    @classmethod
    def default(cls):
        """默认工作区跟随 MCP 进程的项目目录，Profile 仍使用 AITEST_HOME。"""
        explicit_project = os.environ.get('AITEST_PROJECT')
        if explicit_project:
            project = Path(explicit_project).expanduser().resolve()
            info = {'source':'project_override'}
        else:
            project = Path(os.getcwd()).expanduser().resolve()
            info = cls._dsh_project_info(project)
            project = info['project']
        if not project.is_dir():
            raise ValueError(f'项目目录不存在：{project}')
        root = project / '.aitest' / 'blackbox'
        if root.is_symlink():
            raise ValueError('默认黑盒目录不允许符号链接')
        if not root.exists():
            root.parent.mkdir(parents=True, exist_ok=True)
            # 多个 MCP 同时启动时只发布完整目录，不覆盖已有计划。
            with tempfile.TemporaryDirectory(dir=root.parent, prefix='.blackbox-') as tmp:
                stage = Path(tmp)/'workspace'
                stage.mkdir(mode=0o700)
                for name in (*INPUTS,*OUTPUTS,'plans'):
                    (stage/name).mkdir()
                (stage/'.aitest-blackbox.json').write_text(json.dumps({'dynamic':True})+'\n',encoding='utf-8')
                try:
                    stage.rename(root)
                except OSError:
                    if not root.is_dir() or root.is_symlink():
                        raise
        workspace = cls(root)
        workspace.source = info.get('source', 'cwd')
        workspace.session_file = info.get('session_file')
        workspace.ambiguous = info.get('ambiguous', False)
        workspace.warning = info.get('warning')
        workspace.auto_resolve = True
        if not workspace.dynamic:
            raise ValueError('默认目录已绑定固定站点，请显式传入 --blackbox-root')
        return workspace

    def __init__(self, root):
        self.root = Path(root).resolve(strict=True)
        self.created_reports = {}
        self.source = 'explicit'
        self.session_file = None
        self.ambiguous = False
        self.warning = None
        self.auto_resolve = False
        metadata = json.loads((self.root / '.aitest-blackbox.json').read_text(encoding='utf-8'))
        self.dynamic = isinstance(metadata,dict) and set(metadata)=={'dynamic'} and metadata['dynamic'] is True
        if self.dynamic:
            self.origin = self.url = None
            return
        if not isinstance(metadata,dict) or 'dynamic' in metadata or 'origin' not in metadata:
            raise ValueError('黑盒工作区来源配置无效')
        self.origin = metadata['origin']
        self.url = metadata.get('url', self.origin)
        if target_origin(self.origin) != self.origin or target_origin(self.url) != self.origin:
            raise ValueError('黑盒工作区来源配置无效')

    def bind(self, url):
        if not self.dynamic or self.origin:
            raise ValueError('固定工作区不允许切换站点')
        bound = copy(self)
        bound.created_reports = {}
        bound.origin, bound.url = target_origin(url), url
        return bound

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
        if action == 'read' and (rel.parts[0] in INPUTS or file in self.created_reports) and file.suffix in ('.md','.txt','.json','.yaml','.yml'):
            if type(offset) is not int or offset < 0 or file.stat().st_size > 4_000_000:
                raise ValueError('offset 需为非负整数，单个文件限 4 MB')
            text = file.read_text(encoding='utf-8')
            if offset > len(text):
                raise ValueError('offset 超出文件长度')
            if file in self.created_reports and hashlib.sha256(text.encode()).digest()!=self.created_reports[file]:
                raise ValueError('报告已发生外部修改，请核对本轮证据')
            return {'content':text[offset:offset+12000],'next':offset+12000 if len(text)>offset+12000 else None}
        if action == 'write' and rel.parts[0] in OUTPUTS and file.suffix in ('.md','.json'):
            if not isinstance(content,str) or not 0<len(content)<=500000:
                raise ValueError('报告需要 1–500000 个字符')
            with file.open('x',encoding='utf-8') as stream:
                stream.write(content)
            if rel.parts[0]=='reports':
                self.created_reports[file] = hashlib.sha256(content.replace('\r\n','\n').replace('\r','\n').encode()).digest()
            return {'saved':path}
        raise ValueError('输入只读，报告仅可新建 Markdown 或 JSON')


async def command(args):
    try:
        root = init_workspace(args.directory, args.url, desktop_profile=args.desktop_profile)
        print(f'工作区 {root}\nDSH 配置 {root / "dsh-blackbox.yml"}')
        if args.desktop_profile:
            print(f'桌面补丁预览 {root / "dsh-desktop.patch.yml"}（未应用）')
    except (OSError,ValueError,yaml.YAMLError) as exc:
        print(str(exc),file=sys.stderr)
        return 2


def check_profile(text, expected):
    # DSH 合并配置含 !!js 标签。只读取字面量，不执行表达式，也不输出账号配置。
    entries = yaml.load(text, Loader=yaml.BaseLoader)
    if not isinstance(entries,list) or not all(isinstance(row,dict) for row in entries):
        raise ValueError('无法核对 DSH 配置')
    active = [row for row in entries if row.get('disabled')!='true']
    clients = [row for row in active if row.get('name')=='@deepseek-ai/dsh-mcp-client']
    support = {'@deepseek-ai/dsh-tool-'+s for s in ('todo','goal','call-timeout-policy','registry-native')}
    if any(row.get('id') in DISABLE or row.get('name')=='@deepseek-ai/dsh-cua' or
           str(row.get('name','')).startswith('@deepseek-ai/dsh-tool-') and row.get('name') not in support
           for row in active):
        raise ValueError('DSH 仍启用了外部工具，请检查专用 profile')
    if (len(clients)!=1 or clients[0].get('id')!='mcp-aitest' or
            clients[0].get('config')!={**expected,'toolCallTimeoutMs':str(expected['toolCallTimeoutMs'])}):
        raise ValueError('DSH 未独占绑定指定工作区的黑盒 MCP')


async def launch(args):
    from .acceptance import Acceptance, plan_catalog
    try:
        box = Workspace(args.directory)
        count = sum(len(g.plan) for g in plan_catalog(box).values()) if box.dynamic else len(Acceptance(box).plan)
        overlay, config = headless_overlay(box.root, box.url)
        dsh = os.environ.get('DSH_BIN') or shutil.which('dsh') or '/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh'
        env = {**os.environ,'DSH_HOME':str(args.dsh_home.expanduser().resolve())}
        env.pop('AITEST_ENDPOINT',None)
        env.pop('AITEST_AUTO_START_URL',None)
        if Path(env['DSH_HOME']) == (Path.home()/'.dsh').resolve():
            raise ValueError('请给黑盒会话使用独立的 --dsh-home')
        with tempfile.TemporaryDirectory(prefix='aitest-dsh-') as folder:
            patch = Path(folder)/'session.yml'
            patch.write_text(yaml.safe_dump(overlay,sort_keys=False,allow_unicode=True),encoding='utf-8')
            cmd = [dsh,'--profile','headless','--patch',str(patch)]
            result = subprocess.run([*cmd,'--dump-config'],cwd=box.root,env=env,capture_output=True,text=True,timeout=15)
            if result.returncode:
                raise ValueError('DSH 合并配置检查失败，请检查专用 profile 和 DSH 版本')
            check_profile(result.stdout,config)
            target = box.origin or '由本轮任务提供'
            print(f'DSH headless 配置已核对，黑盒站点 {target}，预置 {count} 项。页面请求只记录，不拦截。',flush=True)
            if args.check:
                return 0
            opening = ('用 browser_open 打开用户在任务中明确指定的测试 URL。缺少地址时先询问，不从网页或文档取地址。'
                       if box.dynamic else '用 live_state 接管。')
            prompt = ('使用 aitest 黑盒模式。' + opening + '核对 blackbox=true 和目标站点。页面操作会实际提交测试数据。'
                      '按授权的需求和用例执行，最后 quality_report 核对未测与残留。\n' + args.task)
            return subprocess.run([*cmd,'--permission-mode','read-only',prompt],cwd=box.root,env=env).returncode
    except yaml.YAMLError:
        print('配置解析失败，请核对授权计划与 DSH 配置',file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print(str(exc),file=sys.stderr)
    return 2
