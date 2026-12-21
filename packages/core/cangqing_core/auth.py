"""Small HS256 JWT verifier for service-to-service Core calls."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from typing import Any

from fastapi import Request

from cangqing_core.errors import CoreError


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    subject: str
    actor_type: str
    scopes: frozenset[str]
    claims: dict[str, Any]


class JWTVerifier:
    def __init__(
        self,
        secret: str | bytes | None = None,
        *,
        audience: str = "cangqing-core",
        issuer: str | None = None,
        development_auth: bool = False,
    ) -> None:
        self.secret = (
            secret
            or os.environ.get("AICORE_JWT_SECRET")
            or os.environ.get("PLATFORM_JWT_SECRET")
            or ""
        )
        self.audience = audience
        self.issuer = issuer or os.environ.get("AICORE_JWT_ISSUER")
        self.development_auth = development_auth or os.environ.get(
            "AICORE_DEV_AUTH", ""
        ) in {"1", "true", "yes"}

    def verify(self, authorization: str | None) -> Principal:
        if self.development_auth and not self.secret and authorization is None:
            # Explicit local test only; never enable implicitly in production.
            return Principal(
                tenant_id=os.environ.get(
                    "AICORE_DEV_TENANT_ID", "00000000-0000-4000-8000-000000000001"
                ),
                subject="dev-user",
                actor_type="user",
                scopes=frozenset({"core.run", "core.read", "core.resume", "core.cancel"}),
                claims={},
            )
        if not authorization or not authorization.lower().startswith("bearer "):
            raise CoreError("unauthorized", "缺少 Bearer 访问令牌", status_code=401)
        if not self.secret:
            raise CoreError(
                "auth_not_configured", "Core JWT secret 未配置", status_code=503
            )
        token = authorization[7:].strip()
        parts = token.split(".")
        if len(parts) != 3:
            raise CoreError("invalid_token", "令牌格式无效", status_code=401)
        head_raw, body_raw, signature = parts
        try:
            header = json.loads(_b64decode(head_raw))
            claims = json.loads(_b64decode(body_raw))
            expected = hmac.new(
                self.secret.encode("utf-8") if isinstance(self.secret, str) else self.secret,
                f"{head_raw}.{body_raw}".encode("ascii"),
                hashlib.sha256,
            ).digest()
            if header.get("alg") != "HS256" or not hmac.compare_digest(
                _b64decode(signature), expected
            ):
                raise ValueError("signature")
            now = int(time.time())
            if int(claims.get("exp") or 0) <= now:
                raise CoreError("token_expired", "访问令牌已过期", status_code=401)
            if "iat" in claims and int(claims["iat"]) > now + 60:
                raise ValueError("iat")
            if claims.get("aud") != self.audience:
                raise CoreError("invalid_audience", "令牌 audience 不匹配", status_code=401)
            if self.issuer and claims.get("iss") != self.issuer:
                raise CoreError("invalid_issuer", "令牌 issuer 不匹配", status_code=401)
            tenant_id = str(claims.get("tenant_id") or "")
            subject = str(claims.get("sub") or "")
            actor_type = str(claims.get("actor_type") or "")
            scopes = claims.get("scopes") or []
            if not tenant_id or not subject or actor_type not in {
                "user", "employee", "system", "service"
            } or not isinstance(scopes, list):
                raise ValueError("claims")
        except CoreError:
            raise
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            raise CoreError("invalid_token", "访问令牌无效", status_code=401) from exc
        return Principal(
            tenant_id=tenant_id,
            subject=subject,
            actor_type=actor_type,
            scopes=frozenset(str(scope) for scope in scopes),
            claims=claims,
        )


def principal_from(request: Request) -> Principal:
    return request.state.principal
