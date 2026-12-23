"""License Ed25519 签发工具（M2，离线）。

用法::

    # 1) 生成密钥对（私钥只留在签发环境）
    python -m cangqing_product.runtime.kernel.license.signing keygen --out-dir ./license-keys

    # 2) 用 claims JSON 签发
    python -m cangqing_product.runtime.kernel.license.signing sign \
      --claims claims.json --private-key ./license-keys/private_key.pem \
      --out license.json

    # 3) 客户侧只放 license.json + public_key.pem，设 CQ_LICENSE_FILE/公钥路径
"""

from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path

from cangqing_product.runtime.kernel.license.models import LicenseClaims
from cangqing_product.runtime.kernel.license.verifier import canonical_claims_bytes


def generate_keypair() -> tuple[bytes, bytes]:
    """返回 (private_pem, public_pem)。"""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def sign_claims(claims: LicenseClaims | dict, private_key: bytes | str | Path) -> bytes:
    """返回签名文件 JSON bytes。"""
    from cryptography.hazmat.primitives import serialization

    model = claims if isinstance(claims, LicenseClaims) else LicenseClaims.model_validate(claims)
    if isinstance(private_key, bytes):
        raw = private_key
    else:
        text = str(private_key)
        if "BEGIN PRIVATE KEY" in text:
            raw = text.encode("utf-8")
        else:
            raw = Path(text).read_bytes()
    key = serialization.load_pem_private_key(raw, password=None)
    if not hasattr(key, "sign"):
        raise ValueError("私钥不是 Ed25519 私钥")
    signature = key.sign(canonical_claims_bytes(model))
    envelope = {
        "version": 1,
        "algorithm": "ed25519",
        "claims": model.model_dump(mode="json"),
        "signature": base64.b64encode(signature).decode("ascii"),
    }
    return json.dumps(envelope, ensure_ascii=False, indent=2).encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="苍擎 license Ed25519 签发")
    sub = parser.add_subparsers(dest="cmd", required=True)

    keygen = sub.add_parser("keygen")
    keygen.add_argument("--out-dir", required=True)

    sign = sub.add_parser("sign")
    sign.add_argument("--claims", required=True)
    sign.add_argument("--private-key", required=True)
    sign.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    if args.cmd == "keygen":
        private_pem, public_pem = generate_keypair()
        out = Path(args.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "private_key.pem").write_bytes(private_pem)
        (out / "public_key.pem").write_bytes(public_pem)
        # 私钥只给签发环境；权限尽量收紧（Windows 上 chmod 语义有限）
        try:
            (out / "private_key.pem").chmod(0o600)
        except OSError:
            pass
        print(f"私钥: {out / 'private_key.pem'}")
        print(f"公钥: {out / 'public_key.pem'}")
        return 0
    claims = json.loads(Path(args.claims).read_text(encoding="utf-8"))
    signed = sign_claims(claims, args.private_key)
    Path(args.out).write_bytes(signed)
    print(f"已签发: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
