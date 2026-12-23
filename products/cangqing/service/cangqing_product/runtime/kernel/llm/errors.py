"""模型调用中需要显式暴露给运行状态的错误。"""

from __future__ import annotations


class ModelEmptyResponseError(RuntimeError):
    """模型在未请求工具的情况下没有返回任何正文。

    常见原因是推理模型的 completion token 全部用于 reasoning，或供应商
    返回了空 choice。不能把这种响应当成成功的空助手消息持久化。
    """

    def __init__(self) -> None:
        super().__init__(
            "模型未返回正文或工具调用；可能是输出 Token 上限不足或供应商返回空响应"
        )
