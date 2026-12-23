"""企微应用回调：验签、解密与 XML 字段解析。

只做协议层，不直接依赖 FastAPI；通道路由拿到解密后的字段后再构造
``ChannelEnvelope``。机器人（WS）回调不走这里。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any, Mapping

from cangqing_product.runtime.wecom.crypto import WecomCrypto
from cangqing_product.runtime.wecom.errors import WecomError

_MAX_XML_BYTES = 1_000_000


def parse_xml_fields(text: str) -> dict[str, str]:
    """把企微扁平 XML 解析为 ``tag → text``；非 XML 抛业务错误。"""
    raw = str(text or "").encode("utf-8")
    if not raw:
        raise WecomError("WECOM_DECRYPT_FAILED", "回调 XML 为空")
    if len(raw) > _MAX_XML_BYTES:
        raise WecomError("WECOM_DECRYPT_FAILED", "回调 XML 超过大小限制")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise WecomError("WECOM_DECRYPT_FAILED", f"回调 XML 解析失败: {exc}") from exc
    fields: dict[str, str] = {}
    for child in list(root):
        fields[str(child.tag)] = (child.text or "").strip()
    return fields


def _param(params: Mapping[str, Any], *names: str) -> str:
    for name in names:
        value = params.get(name)
        if value is not None:
            return str(value)
    return ""


def verify_url(
    echostr: str, params: Mapping[str, Any], crypto: WecomCrypto,
) -> str:
    """URL 验证：校验签名并返回解密后的 echostr。"""
    signature = _param(params, "msg_signature", "signature")
    timestamp = _param(params, "timestamp")
    nonce = _param(params, "nonce")
    value = str(echostr or "").strip()
    if not signature or not timestamp or not nonce or not value:
        raise WecomError("WECOM_SIGNATURE_INVALID", "URL 验证参数不完整")
    crypto.assert_fresh(timestamp)
    if not crypto.verify_signature(signature, timestamp, nonce, value):
        raise WecomError("WECOM_SIGNATURE_INVALID", "URL 验证签名失败")
    return crypto.decrypt(value)


def parse_callback(
    raw_body: str, params: Mapping[str, Any], crypto: WecomCrypto,
) -> dict[str, Any]:
    """解析应用回调报文，返回统一字段（不含业务路由）。"""
    wrapper = parse_xml_fields(raw_body)
    encrypted = str(wrapper.get("Encrypt") or "").strip()
    if not encrypted:
        raise WecomError("WECOM_DECRYPT_FAILED", "回调报文缺少 Encrypt 字段")

    signature = _param(params, "msg_signature", "signature")
    timestamp = _param(params, "timestamp")
    nonce = _param(params, "nonce")
    if not signature or not timestamp or not nonce:
        raise WecomError("WECOM_SIGNATURE_INVALID", "回调参数不完整")
    crypto.assert_fresh(timestamp)
    if not crypto.verify_signature(signature, timestamp, nonce, encrypted):
        raise WecomError("WECOM_SIGNATURE_INVALID", "回调签名失败")

    plain = crypto.decrypt(encrypted)
    fields = parse_xml_fields(plain)
    msg_type = str(fields.get("MsgType") or "").strip().lower()
    event = str(fields.get("Event") or "").strip().lower()
    return {
        "to_user": fields.get("ToUserName", ""),
        "from_user": fields.get("FromUserName", ""),
        "create_time": fields.get("CreateTime", ""),
        "msg_type": msg_type,
        "event": event,
        "content": fields.get("Content", ""),
        "msg_id": fields.get("MsgId", ""),
        "agent_id": fields.get("AgentID", ""),
        "event_key": fields.get("EventKey", ""),
        "chat_id": fields.get("ChatId", ""),
        "raw": fields,
    }
