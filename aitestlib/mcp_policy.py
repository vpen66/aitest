"""MCP 服务端策略。CLI 不进入这个上下文，调用参数无法更改服务策略。"""
from contextvars import ContextVar
from dataclasses import dataclass


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class Policy:
    mode: str = 'standard'
    allow_js: bool = False

    def __post_init__(self):
        if self.mode not in ('strict', 'standard', 'debug') or (self.mode == 'strict' and self.allow_js):
            raise ValueError('策略支持 strict、standard、debug，strict 不允许 --allow-js')

    @property
    def js(self):
        return self.mode == 'debug' or self.allow_js

    @property
    def instructions(self):
        msg = '允许调试 JS。' if self.js else '禁用原始 JS。查已捕获响应使用 network.fields，查样式和布局使用 query_ui。'
        return f'MCP {self.mode} 模式。{msg}'

    def guard(self, name, args):
        if name == 'act' and args.get('action') == 'js':
            raise PolicyError('act 不支持 js。' + self.instructions)
        if self.mode == 'strict':
            if args.get('allow_irreversible'):
                raise PolicyError('strict 不允许跳过恢复检查')
            if name == 'api' and str(args.get('method')).upper() not in ('GET', 'HEAD', 'OPTIONS'):
                raise PolicyError('strict 下写 API 请使用有清理方案的 run_scenario')
        if name != 'batch' or not isinstance(args.get('script'), str):
            return
        for i, line in enumerate(args['script'].splitlines(), 1):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            command, _, path = line.partition(' ')
            if command == 'js' and not self.js:
                raise PolicyError(f'第 {i} 行未执行。' + self.instructions)
            if self.mode == 'strict' and command not in {
                'find','options','table','network','expect','click','fill','select','open','hover','press',
                'checkbox','radio','switch','paginate','cancel','esc','fillrow','selectrow','component'}:
                raise PolicyError(f'strict 不支持第 {i} 行命令，建议用 execute_until 或 run_scenario')
            if command == 'files' and not self.js:
                from .scenario_spec import load
                self.scenario(load(path))

    def scenario(self, data):
        if self.js:
            return
        from .scenario_spec import parse_step
        for section in ('steps','cleanup','rollback'):
            group = data.get(section) or []
            for step in group if isinstance(group, list) else [group]:
                if parse_step(step)[0] == 'js' or isinstance(step, dict) and 'js' in step:
                    raise PolicyError('场景含原始 JS。' + self.instructions)
                if isinstance(step, dict) and 'rollback' in step:
                    self.scenario({'steps':step['rollback']})


current = ContextVar('aitest_mcp_policy', default=None)
