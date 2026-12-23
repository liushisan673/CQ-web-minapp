"""技能市场 L3 签名（Ed25519，私钥只放签发环境）。"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any


def payload_bytes(item: dict[str, Any]) -> bytes:
    data = {
        "name": item.get("name", ""),
        "description": item.get("description", ""),
        "instruction": item.get("instruction", ""),
        "execution_type": item.get("execution_type", "instruction"),
        "execution_code": item.get("execution_code", ""),
        "version": item.get("version", "1"),
        "checksum": item.get("checksum", ""),
    }
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_payload(item: dict[str, Any]) -> tuple[str, str]:
    key_path = os.environ.get("CQ_SKILL_SIGNING_PRIVATE_KEY", "").strip()
    if not key_path:
        return "", "unsigned"
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        private = serialization.load_pem_private_key(Path(key_path).read_bytes(), password=None)
        if not isinstance(private, Ed25519PrivateKey):
            return "", "invalid-key"
        signature = private.sign(payload_bytes(item))
        return base64.b64encode(signature).decode("ascii"), "ed25519"
    except Exception:  # noqa: BLE001 - 签名失败不发布未签名内容
        return "", "signing-error"


def verify_signature(item: dict[str, Any], signature: str, public_key_path: str | None = None) -> bool:
    if not signature:
        return False
    path = public_key_path or os.environ.get("CQ_SKILL_SIGNING_PUBLIC_KEY", "").strip()
    if not path:
        return False
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        public = serialization.load_pem_public_key(Path(path).read_bytes())
        if not isinstance(public, Ed25519PublicKey):
            return False
        public.verify(base64.b64decode(signature), payload_bytes(item))
        return True
    except Exception:  # noqa: BLE001
        return False
