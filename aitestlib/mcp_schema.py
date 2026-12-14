"""基础 MCP 工具描述。"""
from .fixtures import DEFAULT_IMAGE_SIZE, IMAGE_FORMATS, MAX_IMAGE_SIZE
from .scenario import CONTROL_ACTIONS


BATCH_TIMEOUT = 45


TOOLS = [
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
        "description": "筛选接管后捕获的请求。支持精确路径、方法和状态码，返回耗时、完成状态和网络错误。",
        "inputSchema": {"type": "object", "properties": {
            "method": {"type": "string"}, "path": {"type": "string"}, "status": {"type": "integer"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        }},
    },
    {
        "name": "act",
        "description": "执行单个动作，含 radio / switch / hover / press / paginate。一屏多次动作用 batch。",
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
        "description": "一次执行多条意图命令。支持 find/options/table/network/radio/switch/hover/press/paginate 等。wait 0.5 表示等待 0.5 秒。",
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
        "description": "截当前视口到指定路径。",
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
