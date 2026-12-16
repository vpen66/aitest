"""基础 MCP 工具描述。"""
from .fixtures import DEFAULT_IMAGE_SIZE, IMAGE_FORMATS, MAX_IMAGE_SIZE
from .scenario import CONTROL_ACTIONS
from .query_ui import SECTIONS
from .executor import ROLES


BATCH_TIMEOUT = 45
INSTRUCTIONS = ('探索浏览器先调用 live_state，传 wait_ms 自动读增量。用 query_ui 查字段、按钮和校验。已知动作合为 execute_until，'
                '测试前用 regression_check 核对历史失败。字段边界用 field_validation 成组执行并恢复，'
                '把检查和查询写进同个计划，用 wait_for 等待条件，paused 时核对现场和已发请求。视觉判断优先 live_frame {}。'
                '用 network.fields 查已捕获的响应。遇到 401 先检查页面请求，禁止读取凭据。稳定场景用 run_scenario。')


TARGET = {'oneOf': [{'type': 'string', 'minLength': 1}, {
    'type': 'object', 'additionalProperties': False,
    'anyOf': [{'required': ['text']}, {'required': ['selector']}],
    'properties': {
        'text': {'type': 'string'}, 'role': {'type': 'string', 'enum': list(ROLES)},
        'scope': {'type': 'string', 'enum': ['auto', 'page', 'layer']},
        'row': {'type': 'string'}, 'row_exact': {'type': 'boolean'}, 'exact': {'type': 'boolean'},
        'selector': {'type': 'string'}, 'context': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1},
    },
}]}


TOOLS = [
    {
        'name':'regression_check',
        'description':'测试前检查同站点、同功能历史失败，传本次 case_ids 获取漏测提醒。手写报告传相对 folder 的 reports 路径，仅供人工或模型核对。',
        'inputSchema':{'type':'object','additionalProperties':False,'required':['folder','site','feature'], 'properties':{
            'folder':{'type':'string'},'site':{'type':'string'},'feature':{'type':'string'},
            'case_ids':{'type':'array','items':{'type':'string'}},'reports':{'type':'array','items':{'type':'string'}},
        }},
    },
    {
        'name':'field_validation',
        'description':'在已授权的可编辑文本字段连续测试输入校验，默认恢复并回读原值。不会点击保存。仅适用即时校验，输入可能自动保存。每项二选一 value 或 length，可用 error 限定文案。',
        'inputSchema':{'type':'object','additionalProperties':False,'required':['field','cases'], 'properties':{
            'field':{'type':'string'},'restore':{'type':'boolean','default':True},
            'settle_ms':{'type':'integer','minimum':50,'maximum':2000,'default':300},
            'cases':{'type':'array','minItems':1,'maxItems':30,'items':{'type':'object','additionalProperties':False,
                'required':['expect'],'oneOf':[{'required':['value']},{'required':['length']}], 'properties':{
                    'value':{'type':'string','maxLength':4096},'length':{'type':'integer','minimum':0,'maximum':4096},
                    'expect':{'type':'string','enum':['valid','invalid','required','truncated','formatted','rejected','unchanged']},'error':{'type':'string'},
                }}},
        }},
    },
    {
        'name': 'live_state',
        'description': '探索入口。{} 返回当前状态，delta=true 取增量，传 wait_ms 自动从上次读取位置等变化，无需手管游标。明细用 query_ui，操作用 execute_until。视觉传 vision=stream，结束传 off。',
        'inputSchema': {'type': 'object', 'additionalProperties': False, 'properties': {
            'since': {'type': 'string'}, 'wait_ms': {'type': 'integer', 'minimum': 0, 'maximum': 8000},
            'delta': {'type': 'boolean'},
            'vision': {'enum': ['stream', 'off'], 'type': 'string'},
        }},
    },
    {
        'name': 'live_frame',
        'description': '仅视觉判断需要。用 {} 自动开启画面流、等首帧、裁剪变化并返回坐标及原因。仅核对整页布局时指定 full。结束用 live_state 的 vision=off。',
        'inputSchema': {'type': 'object', 'additionalProperties': False, 'properties': {
            'mode': {'type': 'string', 'enum': ['auto', 'full', 'region'], 'default': 'auto'},
            'crop': {'type': 'boolean', 'description': '旧版兼容参数，新调用请省略。不可与 mode 同传。'},
            'wait_ms': {'type': 'integer', 'minimum': 0, 'maximum': 8000, 'default': 2000},
        }},
    },
    {
        'name': 'query_ui',
        'description': '只读查控件、校验与布局。include 加 styles、bounds、attributes、text 获取 elements，selector 限定元素。默认不读值，values 按字段特征脱敏。',
        'inputSchema': {'type': 'object', 'additionalProperties': False, 'properties': {
            'scope': {'type': 'string', 'enum': ['active', 'page', 'layer']},
            'selector': {'type':'string','maxLength':300,'description':'仅过滤 elements。例 .ant-drawer-title'},
            'include': {'type': 'array', 'minItems': 1, 'items': {'type': 'string', 'enum': list(SECTIONS)}},
            'query': {'type': 'string'}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 50},
        }},
    },
    {
        'name': 'execute_until',
        'description': '连续执行操作和检查。支持独立 wait_for、route_not、expect、timeout。check 等待条件，query_ui 把结果存入 observations。预期 4xx 需 response.method、status 和 error 文案，建议附 path_exact。写入需授权，暂停先回查。',
        'inputSchema': {'type': 'object', 'additionalProperties': False, 'required': ['actions'], 'properties': {
            'actions': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False, 'properties': {
                            'click': TARGET, 'hover': TARGET, 'goto': {'type':'string'}, 'fill': {'type':'object'}, 'select': {'type':'object'},
                            'radio': {'type':'object'}, 'switch': {'type':'object'}, 'press': {'type':'string'},
                            'submit': {'type':['string','null']}, 'cancel': {'type':['string','null']},
                            'esc': {'type':'null'}, 'paginate': {'type':['integer','string']},
                            'query_ui': {'type':'object'}, 'check': {'type':'object'}, 'timeout': {'type':'number'},
                            'wait_for': {'type':'object'}, 'expect': {'type':'object'},
                        }}, 'minItems': 1, 'maxItems': 50,
                        'description': '合并多步，填选可含多字段，展开后最多 50 步。示例 [{"click":"新增","wait_for":{"layer":"新增"}},{"fill":{"名称":"示例","数量":1}}]。同名按钮用 {"click":{"text":"查看","row":"唯一行文本"}}。'},
            'vision': {'type': 'string', 'enum': ['off', 'auto'], 'description': '默认 off。auto 仅在定位失败、意外弹层或未就绪时附一张 JPEG。'},
            'allow_writes': {'type': 'boolean'}, 'timeout_seconds': {'type': 'integer', 'minimum': 1, 'maximum': 150},
        }},
    },
    {
        "name": "page_state",
        "description": "结构化回读当前页面：路由、页签、表格列/行、筛选、抽屉字段、提示语。只在需要字段明细/表格内容时调；act 与 batch 已回带一行状态，不要每步都回读。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "find",
        "description": "按关键词查找当前页面或弹层的可见字段、按钮、列名和矩阵复选框，返回有限条结构化结果。",
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        }, "required": ["query"]},
    },
    {
        "name": "options",
        "description": "按字段名展开下拉并查看当前渲染候选，可传 search 搜索，随后直接用 select。",
        "inputSchema": {"type": "object", "properties": {
            "label": {"type": "string"}, "row": {"type": "string"}, "search": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        }, "required": ["label"]},
    },
    {
        "name": "table",
        "description": "读取当前渲染的表格列和行，支持关键词筛选和结果上限。多张表时用 selector 指定。",
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string"}, "selector": {"type": "string"},
            "scope": {"type": "string", "enum": ["auto", "page", "layer"]},
            "limit": {"type": "integer", "minimum": 0, "maximum": 50},
        }},
    },
    {
        "name": "network",
        "description": "查询已有请求。先传 path 和 view=schema 查看 JSON 路径及类型，再用 fields 取脱敏标量。默认最近一次 GET 200。用 request_id 核对记录。",
        "inputSchema": {"type": "object", "properties": {
            "method": {"type": "string"}, "path": {"type": "string"}, "status": {"type": "integer"},
            'origin': {'type':'string'}, 'request_id': {'type':'string'},
            'view': {'type':'string','enum':['summary','schema','fields']},
            'fields': {'type':'array','items':{'type':'string'},'minItems':1,'maxItems':20,
                       'description':'例如 ["data.name","rows.0.id"]。仅限精确 path。'},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        }},
    },
    {
        "name": "act",
        "description": "单步调试、短引用、radio / switch / paginate 等特殊控件。普通页面操作优先 execute_until。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["click", "fill", "select", "open", "goto", "submit", "cancel", *CONTROL_ACTIONS]},
                "text": {"type": "string", "description": "点击目标或字段名"},
                "ref": {"type": "string", "description": "inspect_feature 返回的 b1/f1 等短引用"},
                "snapshot_id": {"type": "integer"},
                "value": {"type": "string", "description": "fill/select 的值"},
                "row": {"type": "string", "description": "在包含该文本的行内操作"},
                "role": {"type": "string", "description": "hover 的目标角色，也可写入 spec"},
                "search": {"type": "string", "description": "select 前输入的搜索文字"},
                "spec": {"type": "object", "description": "控件配置，例如 switch 的 label/checked 或 paginate 的 target/selector"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "batch",
        "description": "兼容已有命令脚本。默认禁用 js，常规操作优先 execute_until，样式用 query_ui，响应字段用 network。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "script": {"type": "string", "description": "多行命令，一行一条，默认首错即停"},
                "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 150, "default": BATCH_TIMEOUT,
                                    "description": "整批预算（秒），包含等待浏览器和执行时间，须短于客户端超时"},
                "keep_going": {"type": "boolean"},
                "allow_irreversible": {"type": "boolean"},
            },
            "required": ["script"],
        },
    },
    {
        "name": "run_scenario",
        "description": "回放 YAML 或直接传入结构化场景，一次执行动作、条件等待和断言。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "scenario": {"type": "object", "required": ["steps"]},
                'test_data': {'type':'object', 'additionalProperties':False, 'required':['alias','authorized','recovery'],
                              'description':'授权临时数据场景，需 mutates、cleanup、verify_cleanup。停用仍记录残留。',
                              'properties':{'alias':{'type':'string'}, 'authorized':{'type':'boolean'},
                                            'recovery':{'type':'string','enum':['delete','restore','disable']}}},
                "params": {"type": "object", "description": "场景 parameters 声明的本次运行数据"},
                "only": {"type": "array", "items": {"type": "string"}},
                "report": {"type": "string"},
                "shots": {"type": "string", "description": "本次运行的截图目录，建议传绝对路径"},
                "journal": {"type": "string"},
                "resume": {"type": "boolean"},
                "allow_irreversible": {"type": "boolean"},
            },
            "oneOf": [{"required": ["path"]}, {"required": ["scenario"]}],
        },
    },
    {
        "name": "api",
        "description": "向明确指定或已唯一观察到的接口来源发送一次请求。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "method": {"type": "string"},
                "path": {"type": "string"},
                "body": {"type": "object"},
                "base": {"type": "string", "description": "HTTP(S) origin，接口来源无法唯一确定时必填"},
            },
            "required": ["method", "path"],
        },
    },
    {
        "name": "shot",
        "description": "需要落盘留证时截取当前视口。页面状态用 live_state，只需查看动态画面用 live_frame。",
        "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    },
    {
        "name": "fixture_image",
        "description": "为上传测试本地生成一张 PNG/JPEG，返回绝对路径、尺寸与字节数。用返回的 path 执行 batch upload；需要一次调用生成并上传时，用 run_scenario 的 upload.image。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "format": {"type": "string", "enum": list(IMAGE_FORMATS), "default": "png"},
                "width": {"type": "integer", "minimum": 1, "maximum": MAX_IMAGE_SIZE,
                          "default": DEFAULT_IMAGE_SIZE},
                "height": {"type": "integer", "minimum": 1, "maximum": MAX_IMAGE_SIZE,
                           "default": DEFAULT_IMAGE_SIZE},
            },
            "additionalProperties": False,
        },
    },
]


TOOLS += [
    {'name':'tool_help', 'description':'离线查阅已开放工具的参数、使用示例与排错建议。',
     'inputSchema':{'type':'object','properties':{'name':{'type':'string'}},'additionalProperties':False}},
    {'name':'browser_status','description':'只读检查接管状态，无需启动浏览器。',
     'inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
    {'name':'browser_targets','description':'列出当前授权站点同源标签页，不显示调试地址。',
     'inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
    {'name':'browser_reconnect','description':'只重新接管原标签页，未连接时按服务配置首次接管。',
     'inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
    {'name':'browser_attach','description':'用户明确授权切换时，接管 browser_targets 列出的同源目标。',
     'inputSchema':{'type':'object','properties':{'target_id':{'type':'string'}},'required':['target_id'],'additionalProperties':False}},
    {'name':'run_flow','description':'一次执行多个命名阶段，actions 同 execute_until，可附本阶段网络 evidence。首个异常暂停，绝不重放。',
     'inputSchema':{'type':'object','required':['stages'],'additionalProperties':False,'properties':{
         'stages':{'type':'array','minItems':1,'maxItems':12,'items':{'type':'object','required':['name','actions'],
                   'additionalProperties':False,'properties':{'name':{'type':'string'},'actions':{'type':'array','items':{'type':'object'}},
                   'evidence':{'type':'object'}}}},'allow_writes':{'type':'boolean'},'timeout_seconds':{'type':'integer','minimum':1,'maximum':150}}}},
]

BLACKBOX_FILES = {'name':'blackbox_files','description':'列出或读取黑盒工作区输入文本，或在 reports、evidence 下新建报告。',
    'inputSchema':{'type':'object','additionalProperties':False,'properties':{
        'action':{'type':'string','enum':['list','read','write']},'path':{'type':'string'},
        'offset':{'type':'integer','minimum':0},'content':{'type':'string'}}}}

EXAMPLES = {
    'network': [{'path':'/api/orders','view':'schema'}, {'path':'/api/orders','fields':['data.rows.0.id']}],
    'query_ui': [{'selector':'h1','include':['styles','bounds','text']}],
    'live_state': [{}, {'wait_ms':1000}], 'live_frame':[{}],
    'execute_until':[{'actions':[{'click':'查看','wait_for':{'layer':True}}, {'query_ui':{}}]}],
    'run_flow':[{'stages':[{'name':'查询','actions':[{'click':'查询','wait_for':{'response':{'path_exact':'/orders','status':200}}}],
                            'evidence':{'path':'/orders','fields':['data.total']}},
                           {'name':'核对','actions':[{'check':{'text':'订单'}},{'query_ui':{'include':['buttons']}}]}]}],
    'field_validation':[{'field':'名称','cases':[{'length':30,'expect':'valid'},{'length':31,'expect':'truncated'}]}],
    'blackbox_files':[{'action':'list'},{'action':'read','path':'requirements/plan.md'}],
}


def help_for(tools, name=None):
    if not name:
        return {t['name']:t['description'] for t in tools}
    tool = next((t for t in tools if t['name']==name.removeprefix('mcp__aitest__')), None)
    if not tool:
        raise ValueError('工具不可用。传空对象列出本模式开放的工具')
    return {**tool,'examples':EXAMPLES.get(tool['name'],[]),
            'troubleshooting':{'missing':'network 使用 view=schema，再按路径取值',
                'ambiguous':'用 role、row、scope、context 缩小范围', 'disconnected':'browser_status → browser_reconnect',
                'paused':'先核对已发请求和页面状态，不重放写入'}}
