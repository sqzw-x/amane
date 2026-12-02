"""预设类型的注册清单.

`key` 是持久化标识: 已发布的值不允许改名, 它写入用户数据库. 新增类型在此追加一项,
结构体变更时补 `upgrade`, 否则读取旧内容会因校验失败报错.

展示名不在后端: 前端按 `presets:kind.<key>` 取文案, 后端只给 `key`.
"""

from ..config.manager import LLMEndpoint
from .core import PresetKind, PresetRegistry
from .templates import OutputTemplates

OUTPUT_TEMPLATES = PresetKind("output_templates", OutputTemplates)
LLM_ENDPOINT = PresetKind("llm_endpoint", LLMEndpoint)

PRESET_REGISTRY = PresetRegistry((OUTPUT_TEMPLATES, LLM_ENDPOINT))
"""进程内唯一的预设类型清单; 接口、校验与展开都从这里取."""
