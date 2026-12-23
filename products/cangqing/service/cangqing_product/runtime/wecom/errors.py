"""企微能力层错误码（与 Node 服务的对外错误码保持同名）。

错误码是对外契约的一部分：只新增，不改名。P0 只覆盖基础客户端、回调与通讯录
需要的子集，后续能力按同一模式追加。
"""

from __future__ import annotations

from typing import Any

#: 错误码 → HTTP 状态（与 Node `errors.ts` 对齐，便于将来迁移接口）
ERROR_STATUS: dict[str, int] = {
    "INVALID_REQUEST": 400,
    "RATE_LIMITED": 429,
    "WECOM_DISABLED": 503,
    "WECOM_SIGNATURE_INVALID": 403,
    "WECOM_DECRYPT_FAILED": 400,
    "WECOM_TOKEN_FAILED": 502,
    "WECOM_API_ERROR": 502,
    "DIRECTORY_UNAVAILABLE": 503,
    "CONTACTS_UNAVAILABLE": 503,
    "INTERNAL_ERROR": 500,
}

#: 需要强制刷新 access_token 后重试一次的错误码
TOKEN_INVALID_CODES = frozenset({40014, 42001, 42007})

#: 对外错误文本上限（避免把上游长报文直接回显给控制台）
_MAX_MESSAGE = 256


class WecomError(Exception):
    """企微能力层统一异常。

    :param code: 稳定错误码（见 ``ERROR_STATUS``）
    :param message: 可读错误信息（会截断）
    :param details: 结构化细节（仅内部/审计使用，不回显给模型）
    """

    def __init__(self, code: str, message: str, details: Any | None = None) -> None:
        text = str(message or code).strip() or code
        self.code = code
        self.message = text[:_MAX_MESSAGE]
        self.details = details
        self.status = ERROR_STATUS.get(code, 500)
        super().__init__(self.message)

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}


def map_api_error(errcode: int, errmsg: str) -> WecomError:
    """把企微 ``errcode`` 映射为稳定错误码（语义与 Node 版本一致）。"""
    text = str(errmsg or "").strip()
    if errcode == 45009:
        return WecomError("RATE_LIMITED", f"企微接口限流：{errcode} {text}".strip())
    if errcode == 60020:
        return WecomError(
            "WECOM_API_ERROR",
            "IP 不在企业微信可信 IP 白名单（60020）；请把出口 IP 加入企微可信 IP",
        )
    return WecomError("WECOM_API_ERROR", f"企微接口失败：{errcode} {text}".strip())
