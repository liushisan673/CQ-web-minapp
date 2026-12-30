"""W6/B7-1 · 可替换的基础设施适配层（只做性能优化/能力封装，不承担正确性）。

包含三类适配：
1. CacheAdapter：Redis（可选）优先 + 进程内 TTL 兜底；Redis 不可用时直接旁路，
   不得影响登录鉴权/账务/任务/核心读写；禁止缓存密钥/Token/完整手机号/私人正文。
2. StorageAdapter：统一 put/get/head/delete/presigned_url/verify_access，支持
   local / minio(开发) / oss(生产) 配置切换；业务代码不直接依赖厂商 SDK
   （复用既有 KnowledgeStorage S3 SigV4 实现）。权限验证必须先于访问，
   临时 URL 短有效期且不暴露 secret。
3. Qdrant scope/payload 过滤守卫：强制 tenant + 非空 scope 过滤、个人内容
   不得进入公共 scope、删除中/已删除文档不得被检索命中；Qdrant 不承担最终
   权限判断，检索结果必须回业务层二次校验。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

logger = logging.getLogger("cangqing_product.capability_infra")


class InfraError(RuntimeError):
    """基础设施适配错误（配置缺失/权限拒绝/不可用）。"""


# ===================================================================== Cache
class CacheBackend:
    name = "memory"

    def get(self, key: str) -> str | None:  # pragma: no cover - 接口
        raise NotImplementedError

    def set(self, key: str, value: str, ttl: int) -> None:  # pragma: no cover
        raise NotImplementedError

    def delete(self, key: str) -> None:  # pragma: no cover
        raise NotImplementedError

    def delete_prefix(self, prefix: str) -> int:  # pragma: no cover
        raise NotImplementedError


class MemoryCacheBackend(CacheBackend):
    name = "memory"

    def __init__(self, max_entries: int = 4096) -> None:
        self._lock = threading.Lock()
        self._store: dict[str, tuple[float, str]] = {}
        self._max_entries = max(16, int(max_entries))

    def _purge_expired(self, now: float) -> None:
        expired = [key for key, (exp, _v) in self._store.items() if exp <= now]
        for key in expired:
            self._store.pop(key, None)

    def get(self, key: str) -> str | None:
        now = time.monotonic()
        with self._lock:
            item = self._store.get(key)
            if item is None:
                return None
            exp, value = item
            if exp <= now:
                self._store.pop(key, None)
                return None
            return value

    def set(self, key: str, value: str, ttl: int) -> None:
        now = time.monotonic()
        with self._lock:
            self._store[key] = (now + max(1, int(ttl)), value)
            if len(self._store) > self._max_entries:
                self._purge_expired(now)
                while len(self._store) > self._max_entries:
                    oldest = min(self._store, key=lambda k: self._store[k][0])
                    self._store.pop(oldest, None)

    def delete(self, key: str) -> None:
        with self._lock:
            self._store.pop(key, None)

    def delete_prefix(self, prefix: str) -> int:
        with self._lock:
            keys = [key for key in self._store if key.startswith(prefix)]
            for key in keys:
                self._store.pop(key, None)
            return len(keys)

    def stats(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            self._purge_expired(now)
            return {"backend": self.name, "keys": len(self._store)}


class RedisCacheBackend(CacheBackend):
    """最小 Redis 适配（仅 GET/SET/DEL/SCAN 前缀失效）；连接失败自动旁路。"""

    name = "redis"

    def __init__(self, url: str, *, timeout: float = 0.5) -> None:
        import redis  # type: ignore[import-not-found]

        self._client = redis.Redis.from_url(
            url, socket_connect_timeout=timeout, socket_timeout=timeout,
            decode_responses=True,
        )

    def get(self, key: str) -> str | None:
        value = self._client.get(key)
        return str(value) if value is not None else None

    def set(self, key: str, value: str, ttl: int) -> None:
        self._client.set(key, value, ex=max(1, int(ttl)))

    def delete(self, key: str) -> None:
        self._client.delete(key)

    def delete_prefix(self, prefix: str) -> int:
        removed = 0
        for key in self._client.scan_iter(match=f"{prefix}*", count=200):
            removed += int(self._client.delete(key) or 0)
        return removed


class CacheAdapter:
    """缓存适配：Redis 可选 + 进程内兜底；任何缓存异常都旁路回源。"""

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        prefix: str | None = None,
        ttl: int | None = None,
        enabled: bool | None = None,
    ) -> None:
        self.prefix = (
            prefix if prefix is not None
            else os.environ.get("CQ_REDIS_KEY_PREFIX", "cq:cache:")
        ).strip() or "cq:cache:"
        self.default_ttl = max(
            1,
            int(ttl if ttl is not None else _env_int("CQ_REDIS_CACHE_TTL_SECONDS", 30)),
        )
        enabled_flag = enabled if enabled is not None else (
            str(os.environ.get("CQ_REDIS_ENABLED", "1") or "").strip().lower()
            not in ("0", "false", "off", "no")
        )
        self._memory = MemoryCacheBackend()
        self._redis: CacheBackend | None = None
        self._degraded_reason = ""
        self._enabled = bool(enabled_flag)
        url = (
            redis_url if redis_url is not None
            else str(os.environ.get("CQ_REDIS_URL", "") or "").strip()
        )
        if self._enabled and url:
            try:
                self._redis = RedisCacheBackend(url)
                # 轻量探活；不可用直接旁路，不让缓存成为核心依赖
                self._redis.get(f"{self.prefix}__probe__")
            except Exception as exc:  # noqa: BLE001 - Redis 不可用必须可旁路
                self._redis = None
                self._degraded_reason = f"redis_unavailable:{type(exc).__name__}"
                logger.warning("cache redis unavailable, fallback to memory: %s", self._degraded_reason)

    @property
    def active_backend(self) -> str:
        return "redis" if self._redis is not None else "memory"

    def _key(self, domain: str, key: str) -> str:
        return f"{self.prefix}{domain}:{key}"

    def _call(self, fn, *args):  # type: ignore[no-untyped-def]
        backend = self._redis if self._redis is not None else self._memory
        try:
            return fn(backend, *args)
        except Exception as exc:  # noqa: BLE001 - 运行期故障旁路
            if backend is self._redis:
                self._redis = None
                self._degraded_reason = f"redis_runtime_error:{type(exc).__name__}"
                logger.warning("cache degraded at runtime: %s", self._degraded_reason)
            try:
                return fn(self._memory, *args)
            except Exception:  # noqa: BLE001
                return None

    def get(self, domain: str, key: str) -> Any:
        raw = self._call(lambda b: b.get(self._key(domain, key)))
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    def set(self, domain: str, key: str, value: Any, *, ttl: int | None = None) -> None:
        try:
            raw = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return
        self._call(lambda b: b.set(self._key(domain, key), raw, int(ttl or self.default_ttl)))

    def delete(self, domain: str, key: str) -> None:
        self._call(lambda b: b.delete(self._key(domain, key)))

    def invalidate_domain(self, domain: str) -> int:
        result = self._call(lambda b: b.delete_prefix(f"{self.prefix}{domain}:"))
        return int(result or 0)

    def stats(self) -> dict[str, Any]:
        return {
            "active_backend": self.active_backend,
            "degraded_reason": self._degraded_reason,
            "enabled": self._enabled,
            "prefix": self.prefix,
            "default_ttl": self.default_ttl,
            "memory": self._memory.stats(),
        }


_CACHE_LOCK = threading.Lock()
_CACHE: CacheAdapter | None = None


def get_cache_adapter(*, refresh: bool = False) -> CacheAdapter:
    global _CACHE
    with _CACHE_LOCK:
        if _CACHE is None or refresh:
            _CACHE = CacheAdapter()
        return _CACHE


def invalidate_cache_domain(domain: str) -> int:
    """领域缓存显式失效（发布配置/权限/用户状态/模型配置后调用）。"""
    return get_cache_adapter().invalidate_domain(domain)


# ================================================================ Storage
class StorageAdapterError(InfraError):
    """存储适配错误（配置缺失/路径越界/不可用/权限拒绝）。"""


@dataclass(frozen=True)
class StoredObject:
    key: str
    backend: str
    size: int
    sha256: str
    content_type: str = ""


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(1, int(str(raw).strip()))
    except ValueError:
        return default


def _safe_object_key(key: str) -> str:
    value = str(key or "").strip().replace("\\", "/")
    if not value or value.startswith("/") or ".." in value.split("/"):
        raise StorageAdapterError("非法对象 key")
    parts = [p for p in value.split("/") if p not in ("", ".")]
    if not parts:
        raise StorageAdapterError("非法对象 key")
    return "/".join(parts)


def _storage_backend_name(backend: str | None = None) -> str:
    raw = (backend or os.environ.get("CQ_STORAGE_BACKEND", "local")).strip().lower()
    if raw in ("", "local"):
        return "local"
    if raw in ("minio", "oss"):
        return raw
    raise StorageAdapterError(f"不支持的存储后端：{raw}（仅支持 local|minio|oss）")


class StorageAdapter:
    """统一对象存储抽象（local / minio / oss）。

    注意：本适配层只负责对象读写与临时 URL；访问权限必须先由业务层
    ``verify_access`` 校验（服务端所有者/成员/scope）后才允许读取或签发 URL。
    """

    backend = "local"

    def __init__(self) -> None:
        self._presign_max_ttl = _env_int("CQ_STORAGE_PRESIGN_MAX_TTL_SECONDS", 300)

    # ------------------------------------------------------------ 接口
    def put_object(
        self,
        key: str,
        stream: Any,
        *,
        content_type: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> StoredObject:
        raise NotImplementedError

    def get_object(self, key: str) -> bytes:
        raise NotImplementedError

    def head_object(self, key: str) -> StoredObject:
        raise NotImplementedError

    def delete_object(self, key: str) -> None:
        raise NotImplementedError

    def exists(self, key: str) -> bool:
        try:
            self.head_object(key)
            return True
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------ 权限
    def verify_access(
        self, user_context: dict[str, Any] | None, action: str, key: str
    ) -> bool:
        """访问校验钩子：默认拒绝；业务层必须传入已鉴权的可信上下文。

        允许的最小契约：
        - ``trusted`` 必须为 True（来自服务端认证/owner 校验，而非前端入参）；
        - ``action`` 必须是 read/get/put/delete 之一；
        - 若上下文带 ``allowed_keys``/``allowed_prefixes`` 则必须匹配；
        - 否则只要有 ``owner_user_id`` 或 ``scope`` 即视为业务层已完成资源归属校验。
        """
        if not isinstance(user_context, dict) or user_context.get("trusted") is not True:
            return False
        if action not in ("read", "get", "put", "delete", "write"):
            return False
        normalized = str(key or "")
        allowed_keys = user_context.get("allowed_keys")
        if isinstance(allowed_keys, (list, tuple, set)) and normalized not in allowed_keys:
            return False
        prefixes = user_context.get("allowed_prefixes")
        if isinstance(prefixes, (list, tuple, set)) and not any(
            normalized.startswith(str(p)) for p in prefixes
        ):
            return False
        return bool(
            user_context.get("owner_user_id")
            or user_context.get("scope")
            or user_context.get("allowed_keys")
            or user_context.get("allowed_prefixes")
            or user_context.get("admin") is True
        )

    def generate_presigned_url(
        self,
        key: str,
        *,
        method: str = "GET",
        expires_in: int | None = None,
        user_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        normalized_key = _safe_object_key(key)
        action = "read" if method.upper() == "GET" else "put"
        if not self.verify_access(user_context, action, normalized_key):
            raise StorageAdapterError("权限校验未通过，拒绝签发临时访问地址")
        ttl = int(expires_in if expires_in is not None else self._presign_max_ttl)
        if ttl <= 0:
            raise StorageAdapterError("临时 URL 有效期必须大于 0")
        if ttl > self._presign_max_ttl:
            # 超过上限时截断到服务端上限，不按调用方无限延长
            ttl = self._presign_max_ttl
        url = self._presign(normalized_key, method.upper(), ttl)
        return {
            "url": url,
            "method": method.upper(),
            "expires_in": ttl,
            "backend": self.backend,
            "key": normalized_key,
        }

    def _presign(self, key: str, method: str, ttl: int) -> str:
        raise NotImplementedError

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "available": True,
            "presign_supported": self.backend in ("minio", "oss"),
            "presign_max_ttl": self._presign_max_ttl,
        }


class LocalStorageAdapter(StorageAdapter):
    backend = "local"

    def __init__(self, root: str | None = None) -> None:
        super().__init__()
        from pathlib import Path

        base = root or os.environ.get("CQ_STORAGE_LOCAL_DIR", "").strip()
        if not base:
            data_dir = os.environ.get("CQ_DATA_DIR", "data").strip() or "data"
            base = str(Path(data_dir) / "file_storage")
        self.root = Path(base).expanduser()
        self.root.mkdir(parents=True, exist_ok=True)

    def _resolve(self, key: str):  # type: ignore[no-untyped-def]
        from pathlib import Path

        normalized = _safe_object_key(key)
        base = self.root.resolve()
        target = (base / normalized).resolve()
        if target != base and base not in target.parents:
            raise StorageAdapterError("对象 key 越界")
        return target

    def put_object(
        self, key: str, stream: Any, *, content_type: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> StoredObject:
        normalized = _safe_object_key(key)
        target = self._resolve(normalized)
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(stream, str):
            payload = stream.encode("utf-8")
        elif isinstance(stream, (bytes, bytearray)):
            payload = bytes(stream)
        elif hasattr(stream, "read"):
            payload = stream.read()
            if isinstance(payload, str):
                payload = payload.encode("utf-8")
        else:
            raise StorageAdapterError("不支持的上传数据类型")
        tmp = target.parent / f".tmp-{uuid.uuid4().hex}"
        try:
            with open(tmp, "wb") as handle:
                handle.write(payload)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(tmp, target)
        except OSError as exc:
            raise StorageAdapterError(f"本地对象写入失败: {exc}") from exc
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        digest = hashlib.sha256(payload).hexdigest()
        return StoredObject(
            key=normalized, backend="local", size=len(payload), sha256=digest,
            content_type=content_type,
        )

    def get_object(self, key: str) -> bytes:
        target = self._resolve(key)
        try:
            return target.read_bytes()
        except OSError as exc:
            raise StorageAdapterError(f"本地对象读取失败: {exc}") from exc

    def head_object(self, key: str) -> StoredObject:
        target = self._resolve(key)
        if not target.is_file():
            raise StorageAdapterError("对象不存在")
        stat = target.stat()
        payload = target.read_bytes() if stat.st_size <= 64 * 1024 * 1024 else b""
        digest = hashlib.sha256(payload).hexdigest() if payload else ""
        return StoredObject(
            key=_safe_object_key(key), backend="local", size=int(stat.st_size),
            sha256=digest,
        )

    def delete_object(self, key: str) -> None:
        target = self._resolve(key)
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            raise StorageAdapterError(f"本地对象删除失败: {exc}") from exc

    def _presign(self, key: str, method: str, ttl: int) -> str:
        raise StorageAdapterError("本地存储不支持临时 URL（请通过业务接口鉴权代理读取）")


class S3CompatStorageAdapter(StorageAdapter):
    """复用既有 KnowledgeStorage S3 SigV4 实现（MinIO/OSS 同一接口）。"""

    def __init__(self, backend: str, **overrides: Any) -> None:
        super().__init__()
        from cangqing_product.knowledge_storage import _S3CompatKnowledgeStorage

        self.backend = backend
        prefix = f"CQ_STORAGE_{backend.upper()}"
        old_prefix = f"CQ_KNOWLEDGE_{backend.upper()}"

        def env(name: str, default: str = "") -> str:
            value = os.environ.get(f"{prefix}_{name}")
            if value is None:
                value = os.environ.get(f"{old_prefix}_{name}", default)
            return str(value or "").strip()

        params: dict[str, Any] = {
            "endpoint": env("ENDPOINT"),
            "bucket": env("BUCKET", "cangqing-files" if backend == "minio" else ""),
            "access_key": env("ACCESS_KEY"),
            "secret_key": env("SECRET_KEY"),
            "region": env("REGION", "us-east-1"),
            "session_token": env("SESSION_TOKEN"),
            "timeout": float(env("TIMEOUT", "30") or 30),
            "path_style": env("PATH_STYLE", "1") not in ("0", "false", "False"),
            "prefix": env("PREFIX"),
            "backend": backend,
        }
        params.update(overrides)
        try:
            self._inner = _S3CompatKnowledgeStorage(**params)
        except Exception as exc:  # noqa: BLE001
            raise StorageAdapterError(f"{backend} 存储配置缺失或不合法") from exc
        self._prefix = str(params.get("prefix") or "").strip("/")

    def put_object(
        self, key: str, stream: Any, *, content_type: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> StoredObject:
        normalized = _safe_object_key(key)
        if isinstance(stream, str):
            payload = stream.encode("utf-8")
        elif isinstance(stream, (bytes, bytearray)):
            payload = bytes(stream)
        elif hasattr(stream, "read"):
            payload = stream.read()
            if isinstance(payload, str):
                payload = payload.encode("utf-8")
        else:
            raise StorageAdapterError("不支持的上传数据类型")
        try:
            self._inner.put_object(payload, metadata or {}, object_key=normalized)
        except Exception as exc:  # noqa: BLE001
            raise StorageAdapterError(f"对象存储写入失败: {exc}") from exc
        return StoredObject(
            key=normalized, backend=self.backend, size=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(), content_type=content_type,
        )

    def get_object(self, key: str) -> bytes:
        try:
            return self._inner.get_object(_safe_object_key(key))
        except Exception as exc:  # noqa: BLE001
            raise StorageAdapterError(f"对象存储读取失败: {exc}") from exc

    def head_object(self, key: str) -> StoredObject:
        try:
            meta = self._inner.head_object(_safe_object_key(key))
        except Exception as exc:  # noqa: BLE001
            raise StorageAdapterError(f"对象存储元数据读取失败: {exc}") from exc
        return StoredObject(
            key=_safe_object_key(key), backend=self.backend, size=int(meta.size),
            sha256=str(meta.sha256 or ""), content_type=str(meta.content_type or ""),
        )

    def delete_object(self, key: str) -> None:
        try:
            self._inner.delete_object(_safe_object_key(key))
        except Exception as exc:  # noqa: BLE001
            raise StorageAdapterError(f"对象存储删除失败: {exc}") from exc

    def _presign(self, key: str, method: str, ttl: int) -> str:
        from cangqing_product.knowledge_storage import _hmac_sha256

        inner = self._inner
        object_key = inner._object_key(_safe_object_key(key))
        url, host, path = inner._url_and_host(object_key)
        parts = urlsplit(url)
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        scope = f"{date_stamp}/{inner.region}/s3/aws4_request"
        params = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{inner.access_key}/{scope}",
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(int(ttl)),
            "X-Amz-SignedHeaders": "host",
        }
        if getattr(inner, "session_token", ""):
            params["X-Amz-Security-Token"] = str(inner.session_token)
        canonical_query = "&".join(
            f"{quote(str(k), safe='-_.~')}={quote(str(v), safe='-_.~')}"
            for k, v in sorted(params.items())
        )
        canonical_headers = f"host:{host}\n"
        canonical_request = "\n".join(
            [method.upper(), path, canonical_query, canonical_headers, "host", "UNSIGNED-PAYLOAD"]
        )
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        signing_key = _hmac_sha256(
            ("AWS4" + inner.secret_key).encode("utf-8"), date_stamp
        )
        signing_key = _hmac_sha256(signing_key, inner.region)
        signing_key = _hmac_sha256(signing_key, "s3")
        signing_key = _hmac_sha256(signing_key, "aws4_request")
        signature = hmac.new(
            signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        base = f"{parts.scheme}://{host}{path}"
        return f"{base}?{canonical_query}&X-Amz-Signature={signature}"

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "available": True,
            "presign_supported": True,
            "presign_max_ttl": self._presign_max_ttl,
            "bucket_configured": bool(getattr(self._inner, "bucket", "")),
        }


_STORAGE_LOCK = threading.Lock()
_STORAGE_CACHE: dict[str, StorageAdapter] = {}


def get_storage_adapter(backend: str | None = None) -> StorageAdapter:
    """按服务端配置创建 StorageAdapter（后端不可由客户端指定）。"""
    name = _storage_backend_name(backend)
    cache_key = name
    with _STORAGE_LOCK:
        cached = _STORAGE_CACHE.get(cache_key)
        if cached is not None:
            return cached
        if name == "local":
            adapter: StorageAdapter = LocalStorageAdapter()
        else:
            adapter = S3CompatStorageAdapter(name)
        _STORAGE_CACHE[cache_key] = adapter
        return adapter


def reset_storage_adapters() -> None:
    with _STORAGE_LOCK:
        _STORAGE_CACHE.clear()


# ========================================================== Qdrant 守卫
QDRANT_SCOPE_TYPES = ("tenant_public", "user", "project")
QDRANT_DELETING_STATUSES = ("deleting", "deleted")


def build_qdrant_filter(
    *,
    tenant_id: str,
    scope_type: str,
    scope_id: str = "",
    knowledge_base_id: str = "",
    include_deleting: bool = False,
) -> dict[str, Any]:
    """强制过滤：tenant + 非空 scope + 默认排除 deleting/deleted。"""
    tenant = str(tenant_id or "").strip()
    if not tenant:
        raise InfraError("qdrant filter 必须带 tenant_id")
    scope = str(scope_type or "").strip()
    if scope not in QDRANT_SCOPE_TYPES:
        raise InfraError(f"非法 Qdrant scope_type：{scope_type!r}")
    scope_value = str(scope_id or "").strip()
    if scope in ("user", "project") and not scope_value:
        raise InfraError(f"{scope} scope 必须提供非空 scope_id，禁止空过滤全库检索")
    must: list[dict[str, Any]] = [
        {"key": "tenant_id", "match": {"value": tenant}},
        {"key": "scope_type", "match": {"value": scope}},
    ]
    if scope_value:
        must.append({"key": "scope_id", "match": {"value": scope_value}})
    if str(knowledge_base_id or "").strip():
        must.append(
            {"key": "knowledge_base_id", "match": {"value": str(knowledge_base_id).strip()}}
        )
    result: dict[str, Any] = {"must": must}
    if not include_deleting:
        result["must_not"] = [
            {"key": "status", "match": {"any": list(QDRANT_DELETING_STATUSES)}}
        ]
    return result


def assert_personal_not_public(scope_type: str, scope_id: str, public_scope_id: str) -> None:
    """个人/项目内容不得写入或检索公共知识库 scope。"""
    if str(scope_type) in ("user", "project") and str(scope_id) == str(public_scope_id):
        raise InfraError("个人/项目 scope 不得与公共知识库 scope 相同")


def qdrant_point_id(
    *, tenant_id: str, scope_type: str, scope_id: str, doc_id: str, chunk_id: str, version: str
) -> str:
    raw = "|".join([tenant_id, scope_type, scope_id, doc_id, chunk_id, version])
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"cangqing:qdrant:{raw}"))


def build_qdrant_payload(
    *,
    tenant_id: str,
    scope_type: str,
    scope_id: str,
    knowledge_base_id: str,
    doc_id: str,
    chunk_id: str,
    doc_version: str = "",
    status: str = "active",
    source: str = "document",
) -> dict[str, Any]:
    if not str(tenant_id or "").strip():
        raise InfraError("payload 必须带 tenant_id")
    if scope_type not in QDRANT_SCOPE_TYPES:
        raise InfraError("非法 scope_type")
    if scope_type in ("user", "project") and not str(scope_id or "").strip():
        raise InfraError("个人/项目 scope 必须带 scope_id")
    return {
        "tenant_id": tenant_id,
        "scope_type": scope_type,
        "scope_id": scope_id,
        "knowledge_base_id": knowledge_base_id,
        "doc_id": doc_id,
        "chunk_id": chunk_id,
        "doc_version": doc_version,
        "status": status,
        "source": source,
    }


def filter_qdrant_hits(
    hits: list[dict[str, Any]],
    *,
    tenant_id: str,
    scope_type: str,
    scope_id: str = "",
    allowed_chunk_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """业务层二次校验：payload 必须匹配可信 scope 且非 deleting/deleted。"""
    tenant = str(tenant_id or "").strip()
    scope = str(scope_type or "").strip()
    scope_value = str(scope_id or "").strip()
    if not tenant or scope not in QDRANT_SCOPE_TYPES:
        return []
    if scope in ("user", "project") and not scope_value:
        return []
    out: list[dict[str, Any]] = []
    for hit in hits or []:
        if not isinstance(hit, dict):
            continue
        payload = hit.get("payload") if isinstance(hit.get("payload"), dict) else {}
        if str(payload.get("tenant_id") or "") != tenant:
            continue
        if str(payload.get("scope_type") or "") != scope:
            continue
        if scope_value and str(payload.get("scope_id") or "") != scope_value:
            continue
        if str(payload.get("status") or "active") in QDRANT_DELETING_STATUSES:
            continue
        if allowed_chunk_ids is not None:
            chunk_id = str(payload.get("chunk_id") or hit.get("id") or "")
            if chunk_id not in allowed_chunk_ids:
                continue
        out.append(hit)
    return out


def vector_backend_status() -> dict[str, Any]:
    """只读状态：Qdrant 为可选目标后端，未配置不等于已迁移。"""
    url = str(os.environ.get("CQ_QDRANT_URL", "") or "").strip()
    return {
        "default_backend": "chroma+local_onnx",
        "qdrant_configured": bool(url),
        "qdrant_url_configured": bool(url),
        "scope_filter_guard": True,
        "note": "Qdrant 为渐进迁移目标后端；当前默认仍为 Chroma/ONNX，检索结果必须业务层二次校验。",
    }
