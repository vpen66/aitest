"""离线统计 DSH 会话中的工具调用；不执行脚本，不输出参数、结果或原始路径。"""
from collections import Counter
from contextlib import contextmanager
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys


SOURCE = re.compile(r'\.(?:py|java|kt|go|js|tsx?|jsx|vue|rb|php|swift|rs|cs|cpp|c|h)(?:\W|$)|(?:^|/)src/', re.I)
CDP = re.compile(r'Runtime\.evaluate|Input\.dispatch|Page\.captureScreenshot|DevToolsActivePort|webSocketDebuggerUrl|connectOverCDP|/devtools/page/', re.I)


@contextmanager
def records(path):
    if path.suffix not in ('.zstd','.zst'):
        with path.open('rb') as fh:
            yield fh
        return
    exe = shutil.which('zstd')
    if not exe:
        raise ValueError('处理压缩会话需要 zstd，也可直接提供解压后的 JSONL')
    with subprocess.Popen([exe, '-dc', '--', str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            yield proc.stdout
        finally:
            proc.stdout.close()
        if proc.wait():
            raise ValueError('会话解压失败，请确认文件完整')


def events(obj):
    if isinstance(obj, dict):
        if 'callId' in obj and isinstance(obj.get('name'), str) and 'arguments' in obj:
            yield obj
            return
        if 'toolCallId' in obj:
            return
        for child in obj.values():
            yield from events(child)
    elif isinstance(obj, list):
        for child in obj:
            yield from events(child)


def audit(path, turn=None):
    seen = set()
    calls, risks = Counter(), Counter()
    findings = []
    invalid = 0
    with records(Path(path)) as lines:
        for line in lines:
            try:
                data = json.loads(line)
            except (ValueError, RecursionError):
                invalid += 1
                continue
            for event in events(data):
                key = event['callId']
                if not isinstance(key,(str,int)) or key in seen:
                    continue
                seen.add(key)
                if turn is not None and event.get('turn') != turn:
                    continue
                name = event['name']
                args = event['arguments']
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        invalid += 1
                        args = {}
                if not isinstance(args, dict):
                    invalid += 1
                    args = {}
                tool = name if re.fullmatch(r'[\w.-]{1,100}', name) else 'unknown'
                calls[tool] += 1
                flags = []
                if name.startswith('mcp__aitest__'):
                    if name.endswith('__batch') and re.search(r'(?m)^\s*js\b',str(args.get('script',''))):
                        flags.append('batch_js_requested')
                elif name in ('bash','shell','pwsh','exec_command','cua_run_code'):
                    command = str(args.get('command') or args.get('cmd') or args.get('code') or '')
                    flags.append('external_execution')
                    if name == 'cua_run_code':
                        flags.append('desktop_tool')
                        if re.search(r'\.(click|doubleClick|drag|press|type|keyPress)\s*\(',command):
                            flags.append('desktop_input')
                    if CDP.search(command):
                        flags.append('external_cdp')
                    if SOURCE.search(command) and re.search(r'\b(cat|sed|rg|grep|head|tail|less|git\s+(show|diff))\b', command):
                        flags.append('source_command')
                elif name in ('read','read_file','grep','glob','search','edit','write','read_image','apply_patch'):
                    flags.append('external_file_tool')
                    if SOURCE.search(str(args.get('file_path') or args.get('path') or args.get('file') or '')):
                        flags.append('source_path')
                elif name.startswith('mcp__'):
                    flags.append('other_mcp')
                if flags:
                    risks.update(flags)
                    sightings = {'index':len(seen),'tool':tool,'flags':flags}
                    findings.append(sightings)
    return {'calls':dict(calls), 'total':sum(calls.values()), 'risks':dict(risks), 'findings':findings,
            'invalid':invalid, 'status':'review' if invalid or findings or not calls else 'no_flags_observed'}


async def command(args):
    try:
        print(json.dumps(audit(args.session, args.turn),ensure_ascii=False,indent=2))
    except (OSError, ValueError) as exc:
        print(str(exc),file=sys.stderr)
        return 2
