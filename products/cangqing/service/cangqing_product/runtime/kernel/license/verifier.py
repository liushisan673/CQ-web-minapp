"""License 验签（Ed25519，M2）。

签名文件格式（JSON）::

    {
      "version": 1,
      "algorithm": "ed25519",
      "claims": { ... LicenseClaims ... },
      "signature": "base64(Ed25519(canonical_claims_json))"
    }

- 签名载荷 = ``json.dumps(claims, sort_keys=True, separators=(",", ":"),
  ensure_ascii=False)`` 的 UTF-8 字节；
- 公钥来自 ``CQ_LICENSE_PUBLIC_KEY``（PEM 内容或文件路径）或
  ``kernel/license/license_public_key.pem``；
- 过期不走验签失败：返回 claims，由 ``LicenseFacade`` 进入只读宽限（§2.5）。
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Protocol, runtime_checkable

from cangqing_product.runtime.kernel.license.models import LicenseClaims


class LicenseVerificationError(Exception):
    """license 验签失败（签名不合法 / 结构不合法 / 过期策略拒收）。"""


@runtime_checkable
class LicenseVerifier(Protocol):
    """验签门面接口位（§2.5：客户导入签名文件，内核本地验签）。"""

    def verify(self, signed_license: bytes) -> LicenseClaims:
        ...


def canonical_claims_bytes(claims: LicenseClaims | dict) -> bytes:
    """签名/验签共用的规范化载荷。"""
    if isinstance(claims, LicenseClaims):
        data = claims.model_dump(mode="json")
    else:
        data = claims
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _load_public_key(value: bytes | str | Path | None):
    from cryptography.hazmat.primitives import serialization

    raw: bytes
    if value is None:
        env = os.environ.get("CQ_LICENSE_PUBLIC_KEY", "").strip()
        default = Path(__file__).parent / "license_public_key.pem"
        if env:
            value = env
        elif default.is_file():
            value = default
        else:
            raise LicenseVerificationError(
                "未配置 license 公钥：请设置 CQ_LICENSE_PUBLIC_KEY 或放置 license_public_key.pem"
            )
    if isinstance(value, bytes):
        raw = value
    else:
        text = str(value)
        if "BEGIN PUBLIC KEY" in text:
            raw = text.encode("utf-8")
        else:
            path = Path(text)
            if not path.is_file():
                raise LicenseVerificationError(f"license 公钥文件不存在: {path}")
            raw = path.read_bytes()
    try:
        key = serialization.load_pem_public_key(raw)
    except Exception as e:  # noqa: BLE001 - 统一为业务异常
        raise LicenseVerificationError(f"license 公钥格式错误: {e}") from e
    if not hasattr(key, "verify"):
        raise LicenseVerificationError("license 公钥不是 Ed25519 公钥")
    return key


class Ed25519LicenseVerifier:
    """Ed25519 离线验签（内网不联网激活）。"""

    def __init__(self, public_key: bytes | str | Path | None = None) -> None:
        self.public_key = _load_public_key(public_key)

    def verify(self, signed_license: bytes) -> LicenseClaims:
        try:
            envelope = json.loads(signed_license.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise LicenseVerificationError(f"license 文件不是合法 JSON: {e}") from e
        if not isinstance(envelope, dict):
            raise LicenseVerificationError("license 顶层必须是对象")
        if int(envelope.get("version") or 0) != 1:
            raise LicenseVerificationError(f"不支持的 license 版本: {envelope.get('version')}")
        if str(envelope.get("algorithm") or "").lower() != "ed25519":
            raise LicenseVerificationError("license algorithm 必须为 ed25519")
        claims_data = envelope.get("claims")
        if not isinstance(claims_data, dict):
            raise LicenseVerificationError("license 缺少 claims 对象")
        try:
            signature = base64.b64decode(str(envelope.get("signature") or ""), validate=True)
        except Exception as e:  # noqa: BLE001
            raise LicenseVerificationError(f"license signature 不是合法 base64: {e}") from e
        if not signature:
            raise LicenseVerificationError("license 缺少 signature")
        try:
            self.public_key.verify(signature, canonical_claims_bytes(claims_data))
        except Exception as e:  # noqa: BLE001 - InvalidSignature
            raise LicenseVerificationError("license 签名不合法（文件被修改或公钥不匹配）") from e
        try:
            return LicenseClaims.model_validate(claims_data)
        except Exception as e:  # noqa: BLE001 - Pydantic ValidationError
            raise LicenseVerificationError(f"license claims 结构不合法: {e}") from e
