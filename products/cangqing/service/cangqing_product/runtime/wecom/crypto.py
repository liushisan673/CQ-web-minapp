"""企微回调加解密（WXBizMsgCrypt 兼容实现）。

协议（与企业微信官方示例一致）：

- ``AESKey = base64decode(encodingAESKey + "=")``，固定 32 字节；IV 取前 16 字节；
- 密文 = AES-256-CBC（PKCS#7，块大小 32）加密
  ``random(16) + msg_len(4, big-endian) + msg + receive_id``；
- 签名 = ``sha1(sorted([token, timestamp, nonce, encrypt]).join(""))``。

只依赖 ``cryptography``（项目已有），不引入新依赖。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import time

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from cangqing_product.runtime.wecom.errors import WecomError

_BLOCK_SIZE = 32
_KEY_SIZE = 32
_DEFAULT_MAX_SKEW = 300


def _decode_aes_key(encoding_aes_key: str) -> bytes:
    raw = str(encoding_aes_key or "").strip()
    if not raw:
        raise WecomError("WECOM_DECRYPT_FAILED", "encodingAESKey 不能为空")
    try:
        key = base64.b64decode(raw + "=", validate=False)
    except (binascii.Error, ValueError) as exc:
        raise WecomError("WECOM_DECRYPT_FAILED", f"encodingAESKey 解码失败: {exc}") from exc
    if len(key) != _KEY_SIZE:
        raise WecomError(
            "WECOM_DECRYPT_FAILED",
            f"encodingAESKey 必须解码为 {_KEY_SIZE} 字节，实际 {len(key)} 字节",
        )
    return key


def _pkcs7_pad(data: bytes, block_size: int = _BLOCK_SIZE) -> bytes:
    pad = block_size - (len(data) % block_size)
    return data + bytes([pad]) * pad


def _pkcs7_unpad(data: bytes, block_size: int = _BLOCK_SIZE) -> bytes:
    if not data:
        raise WecomError("WECOM_DECRYPT_FAILED", "密文为空")
    pad = data[-1]
    if pad < 1 or pad > block_size or pad > len(data):
        raise WecomError("WECOM_DECRYPT_FAILED", "PKCS#7 填充值非法")
    if data[-pad:] != bytes([pad]) * pad:
        raise WecomError("WECOM_DECRYPT_FAILED", "PKCS#7 填充内容非法")
    return data[:-pad]


class WecomCrypto:
    """回调验签、解密与加密（加密主要供自测与回显场景使用）。"""

    def __init__(
        self,
        token: str,
        encoding_aes_key: str,
        receive_id: str,
        *,
        max_skew_seconds: int = _DEFAULT_MAX_SKEW,
    ) -> None:
        if not str(token or "").strip():
            raise WecomError("WECOM_DECRYPT_FAILED", "回调 Token 不能为空")
        self.token = str(token)
        self.receive_id = str(receive_id or "")
        self.max_skew_seconds = max(0, int(max_skew_seconds))
        self._key = _decode_aes_key(encoding_aes_key)
        self._iv = self._key[:16]

    # ------------------------------------------------------------------ 签名
    def compute_signature(self, timestamp: str | int, nonce: str, encrypt: str) -> str:
        parts = [self.token, str(timestamp or ""), str(nonce or ""), str(encrypt or "")]
        parts.sort()
        return hashlib.sha1("".join(parts).encode("utf-8")).hexdigest()

    def verify_signature(
        self, signature: str, timestamp: str | int, nonce: str, encrypt: str,
    ) -> bool:
        expected = self.compute_signature(timestamp, nonce, encrypt)
        return hmac.compare_digest(expected, str(signature or ""))

    def assert_fresh(self, timestamp: str | int, *, now: float | None = None) -> None:
        """校验回调时间戳偏移；非法或过期抛 ``WECOM_SIGNATURE_INVALID``。"""
        try:
            value = int(str(timestamp))
        except (TypeError, ValueError) as exc:
            raise WecomError("WECOM_SIGNATURE_INVALID", "回调 timestamp 非法") from exc
        current = time.time() if now is None else float(now)
        if abs(current - value) > self.max_skew_seconds:
            raise WecomError("WECOM_SIGNATURE_INVALID", "回调 timestamp 已过期")

    # ------------------------------------------------------------------ 解密
    def decrypt(self, encrypt_text: str) -> str:
        try:
            ciphertext = base64.b64decode(str(encrypt_text or ""), validate=False)
        except (binascii.Error, ValueError) as exc:
            raise WecomError("WECOM_DECRYPT_FAILED", "回调密文不是合法 base64") from exc
        try:
            decryptor = Cipher(algorithms.AES(self._key), modes.CBC(self._iv)).decryptor()
            padded = decryptor.update(ciphertext) + decryptor.finalize()
        except Exception as exc:  # noqa: BLE001 - 统一转换为业务错误
            raise WecomError("WECOM_DECRYPT_FAILED", f"AES 解密失败: {exc}") from exc

        plain = _pkcs7_unpad(padded)
        if len(plain) < 20:
            raise WecomError("WECOM_DECRYPT_FAILED", "解密内容长度不足 20 字节")
        msg_len = int.from_bytes(plain[16:20], "big")
        msg_end = 20 + msg_len
        if msg_end > len(plain):
            raise WecomError("WECOM_DECRYPT_FAILED", "解密内容中的消息长度越界")
        message = plain[20:msg_end].decode("utf-8")
        trailing = plain[msg_end:].decode("utf-8")
        if self.receive_id and trailing != self.receive_id:
            raise WecomError(
                "WECOM_DECRYPT_FAILED",
                f"receiveId 不匹配（期望 {self.receive_id!r}，实际 {trailing!r}）",
            )
        return message

    # ------------------------------------------------------------------ 加密
    def encrypt(
        self, plain_text: str, timestamp: str | int, nonce: str,
        *, random16: bytes | None = None,
    ) -> tuple[str, str]:
        """加密并返回 ``(base64 密文, 签名)``；``random16`` 仅测试注入。"""
        prefix = random16 if random16 is not None else os.urandom(16)
        if len(prefix) != 16:
            raise ValueError("random16 必须为 16 字节")
        body = str(plain_text or "").encode("utf-8")
        payload = prefix + len(body).to_bytes(4, "big") + body + self.receive_id.encode("utf-8")
        padded = _pkcs7_pad(payload)

        encryptor = Cipher(algorithms.AES(self._key), modes.CBC(self._iv)).encryptor()
        ciphertext = encryptor.update(padded) + encryptor.finalize()
        encoded = base64.b64encode(ciphertext).decode("ascii")
        return encoded, self.compute_signature(timestamp, nonce, encoded)
