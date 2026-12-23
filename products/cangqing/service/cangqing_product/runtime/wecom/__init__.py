"""企微渠道基础能力（客户端 / 加解密 / 通讯录 / 回调）。

工具实现已统一由 vendor Node MCP 工具集提供（见 ``mcp_tools.py``），本包只保留
渠道运行、回调、通讯录同步与消息发送所需的基础客户端。
"""

from cangqing_product.runtime.wecom.client import DownloadResult, WecomClient
from cangqing_product.runtime.wecom.contacts import WecomContacts
from cangqing_product.runtime.wecom.crypto import WecomCrypto
from cangqing_product.runtime.wecom.errors import WecomError, map_api_error
from cangqing_product.runtime.wecom.settings import WecomAppSettings

__all__ = [
    "DownloadResult",
    "WecomAppSettings",
    "WecomClient",
    "WecomContacts",
    "WecomCrypto",
    "WecomError",
    "map_api_error",
]
