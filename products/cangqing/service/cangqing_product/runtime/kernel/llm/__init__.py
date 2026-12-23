"""可插拔模型接入（苍擎自研模型管理）。

模型配置由控制台「模型管理」维护，持久化在 ``llm_provider`` 表：

- 厂商模板（DeepSeek / OpenAI / Moonshot / 智谱 / 百炼 / 硅基流动 / Ollama /
  vLLM / 自定义）；
- 动态拉取厂商 ``/models``（Ollama 回退 ``/api/tags``）；
- 统一走 OpenAI 兼容 ``/chat/completions``，支持私有端点；
- API Key 用主密钥 AES-GCM 加密，接口不回显。

环境变量只作兜底/兼容：
- ``CQ_LLM_PROVIDER``：空/``db``/``auto`` 读数据库默认模型；``mock`` 自测；
  ``openai_compatible`` 用 ``CQ_LLM_BASE_URL/API_KEY/MODEL``。
- 不再读取 nanobot config；``NanobotChatModel`` 仅保留为历史代码，不注册、
  不参与运行时选择。
"""

from cangqing_product.runtime.kernel.llm.base import (
    ChatModel,
    ModelReply,
    ToolCall,
    ToolSpec,
)
from cangqing_product.runtime.kernel.llm.mock import MockChatModel
from cangqing_product.runtime.kernel.llm.model_store import (
    PROVIDER_TEMPLATES,
    ModelConfigStore,
    ModelProviderError,
)
from cangqing_product.runtime.kernel.llm.registry import get_model, register_model_factory

__all__ = [
    "ChatModel",
    "ModelReply",
    "ToolCall",
    "ToolSpec",
    "MockChatModel",
    "ModelConfigStore",
    "ModelProviderError",
    "PROVIDER_TEMPLATES",
    "get_model",
    "register_model_factory",
]
