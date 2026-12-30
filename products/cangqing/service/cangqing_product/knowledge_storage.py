"""O5 知识原始文件存储抽象（KnowledgeStorage）。

设计约束（O5 实施文档 V1.1 §03-4 / Q5）：
- O5 业务只依赖本接口，不直接使用 ProjectStore / `.blobs`；
- 支持 Local（开发/测试）、MinIO、OSS（S3 兼容协议，纯 httpx + 标准库 SigV4，不引入新依赖）；
- 客户端不得指定 backend 或 object key；object key 由服务端生成且不暴露绝对路径；
- 数据库保存 storage_backend + opaque blob_key + size + mime + sha256。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Iterable, Iterator
from urllib.parse import quote


class KnowledgeStorageError(RuntimeError):
    """知识存储错误（配置缺失/读写失败/路径越界）。"""


@dataclass(frozen=True)
class ObjectRef:
    storage_backend: str
    blob_key: str


@dataclass(frozen=True)
class ObjectMetadata:
    size: int
    backend: str = ""
    content_type: str = ""
    sha256: str = ""


def _as_chunks(stream: Any) -> Iterator[bytes]:
    if stream is None:
        return
    if isinstance(stream, bytes):
        if stream:
            yield stream
        return
    if isinstance(stream, bytearray):
        if stream:
            yield bytes(stream)
        return
    if isinstance(stream, str):
        data = stream.encode("utf-8")
        if data:
            yield data
        return
    if hasattr(stream, "read"):
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8")
            yield chunk
        return
    if isinstance(stream, Iterable):
        for chunk in stream:
            if chunk:
                yield chunk if isinstance(chunk, (bytes, bytearray)) else str(chunk).encode("utf-8")
        return
    raise KnowledgeStorageError("不支持的上传流类型")


def _read_stream(stream: Any) -> bytes:
    return b"".join(_as_chunks(stream))


_SAFE_PART_RE = re.compile(r"[^A-Za-z0-9_.-]")


def _safe_part(value: str) -> str:
    text = str(value or "").strip()
    safe = _SAFE_PART_RE.sub("_", text)[:80].strip("._-")
    if not safe:
        return "x"
    if text != safe:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]
        return f"{safe}-{digest}"
    return safe


class KnowledgeStorage:
    """O5 知识原始文件存储协议。"""

    backend = "local"

    def generate_object_key(
        self,
        *,
        tenant_id: str,
        scene_id: str,
        knowledge_base_id: str,
        document_id: str,
        version_id: str,
    ) -> str:
        token = uuid.uuid4().hex
        return (
            f"t/{_safe_part(tenant_id)}/s/{_safe_part(scene_id)}/"
            f"kb/{_safe_part(knowledge_base_id)}/d/{_safe_part(document_id)}/"
            f"v/{_safe_part(version_id)}/{token}"
        )

    def put_object(
        self,
        stream: Any,
        metadata: dict[str, Any] | None = None,
        *,
        object_key: str = "",
    ) -> ObjectRef:
        raise NotImplementedError

    def get_object(self, ref: ObjectRef | str) -> bytes:
        raise NotImplementedError

    def get_object_stream(self, ref: ObjectRef | str) -> Iterator[bytes]:
        raise NotImplementedError

    def head_object(self, ref: ObjectRef | str) -> ObjectMetadata:
        raise NotImplementedError

    def delete_object(self, ref: ObjectRef | str) -> None:
        raise NotImplementedError

    def _ref(self, ref: ObjectRef | str) -> ObjectRef:
        if isinstance(ref, ObjectRef):
            return ref
        return ObjectRef(storage_backend=self.backend, blob_key=str(ref))


def default_local_root() -> Path:
    """本地存储根目录：CQ_KNOWLEDGE_STORAGE_DIR > CQ_DATA_DIR/knowledge_storage。"""
    override = os.environ.get("CQ_KNOWLEDGE_STORAGE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    data_dir = os.environ.get("CQ_DATA_DIR", "data").strip() or "data"
    return Path(data_dir).expanduser() / "knowledge_storage"


class LocalKnowledgeStorage(KnowledgeStorage):
    """本地文件系统实现（受控根目录 + 路径穿越防护 + 原子写入）。"""

    backend = "local"

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root).expanduser() if root else default_local_root()
        self.root.mkdir(parents=True, exist_ok=True)

    def _resolve(self, blob_key: str) -> Path:
        key = str(blob_key or "").strip().replace("\\", "/")
        if not key or key.startswith("/") or ".." in key.split("/"):
            raise KnowledgeStorageError("非法对象 key")
        base = self.root.resolve()
        target = (base / key).resolve()
        if base != target and base not in target.parents:
            raise KnowledgeStorageError("对象 key 越界")
        return target

    def put_object(
        self,
        stream: Any,
        metadata: dict[str, Any] | None = None,
        *,
        object_key: str = "",
    ) -> ObjectRef:
        key = str(object_key or "").strip()
        if not key:
            key = self.generate_object_key(
                tenant_id=str((metadata or {}).get("tenant_id") or "default"),
                scene_id=str((metadata or {}).get("scene_id") or "unknown"),
                knowledge_base_id=str((metadata or {}).get("knowledge_base_id") or "unknown"),
                document_id=str((metadata or {}).get("document_id") or "unknown"),
                version_id=str((metadata or {}).get("version_id") or uuid.uuid4().hex),
            )
        target = self._resolve(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / f".tmp-{uuid.uuid4().hex}"
        try:
            with open(tmp, "wb") as handle:
                for chunk in _as_chunks(stream):
                    handle.write(chunk)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(tmp, target)
        except OSError as exc:
            raise KnowledgeStorageError(f"写入对象失败: {exc}") from exc
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return ObjectRef(storage_backend=self.backend, blob_key=key)

    def get_object(self, ref: ObjectRef | str) -> bytes:
        obj = self._ref(ref)
        try:
            return self._resolve(obj.blob_key).read_bytes()
        except OSError as exc:
            raise KnowledgeStorageError(f"读取对象失败: {exc}") from exc

    def get_object_stream(self, ref: ObjectRef | str) -> Iterator[bytes]:
        obj = self._ref(ref)
        path = self._resolve(obj.blob_key)

        def _iter() -> Iterator[bytes]:
            try:
                with open(path, "rb") as handle:
                    while True:
                        chunk = handle.read(1024 * 1024)
                        if not chunk:
                            break
                        yield chunk
            except OSError as exc:
                raise KnowledgeStorageError(f"读取对象流失败: {exc}") from exc

        return _iter()

    def head_object(self, ref: ObjectRef | str) -> ObjectMetadata:
        obj = self._ref(ref)
        path = self._resolve(obj.blob_key)
        if not path.is_file():
            raise KnowledgeStorageError("对象不存在")
        stat = path.stat()
        return ObjectMetadata(size=int(stat.st_size), backend=self.backend)

    def delete_object(self, ref: ObjectRef | str) -> None:
        obj = self._ref(ref)
        path = self._resolve(obj.blob_key)
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise KnowledgeStorageError(f"删除对象失败: {exc}") from exc
        # 尝试清理空目录（失败不影响结果）
        parent = path.parent
        for _ in range(4):
            try:
                if parent != self.root and parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent
                else:
                    break
            except OSError:
                break


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


class _S3CompatKnowledgeStorage(KnowledgeStorage):
    """S3 兼容对象存储（MinIO / 阿里云 OSS S3 协议），httpx + SigV4。"""

    backend = "minio"

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str = "us-east-1",
        session_token: str = "",
        timeout: float = 30.0,
        path_style: bool = True,
        prefix: str = "",
        backend: str | None = None,
    ) -> None:
        if not endpoint or not bucket or not access_key or not secret_key:
            raise KnowledgeStorageError("对象存储未配置（endpoint/bucket/access_key/secret_key）")
        self.endpoint = endpoint.rstrip("/")
        self.bucket = bucket
        self.access_key = access_key
        self.secret_key = secret_key
        self.region = region or "us-east-1"
        self.session_token = session_token or ""
        self.timeout = float(timeout or 30.0)
        self.path_style = bool(path_style)
        self.prefix = str(prefix or "").strip("/")
        if backend:
            self.backend = backend

    def _object_key(self, blob_key: str) -> str:
        key = str(blob_key or "").strip().lstrip("/")
        if not key or ".." in key.split("/"):
            raise KnowledgeStorageError("非法对象 key")
        return f"{self.prefix}/{key}" if self.prefix else key

    def _url_and_host(self, object_key: str) -> tuple[str, str, str]:
        from urllib.parse import urlsplit

        parts = urlsplit(self.endpoint)
        if not parts.scheme or not parts.netloc:
            raise KnowledgeStorageError("对象存储 endpoint 配置不合法")
        encoded_key = quote(object_key, safe="/")
        if self.path_style:
            base_path = parts.path.rstrip("/")
            path = f"{base_path}/{quote(self.bucket, safe='')}/{encoded_key}"
            host = parts.netloc
        else:
            host = f"{self.bucket}.{parts.netloc}"
            base_path = parts.path.rstrip("/")
            path = f"{base_path}/{encoded_key}"
        return f"{parts.scheme}://{host}{path}", host, path

    def _signed_headers(
        self, method: str, object_key: str, payload: bytes | None = None
    ) -> tuple[str, dict[str, str]]:
        url, host, path = self._url_and_host(object_key)
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(payload or b"").hexdigest()
        headers = {
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if self.session_token:
            headers["x-amz-security-token"] = self.session_token
        lower = {k.lower(): " ".join(str(v).split()) for k, v in headers.items()}
        signed_names = ";".join(sorted(lower))
        canonical_headers = "".join(f"{k}:{lower[k]}\n" for k in sorted(lower))
        canonical_request = "\n".join(
            [
                method.upper(),
                path,
                "",
                canonical_headers,
                signed_names,
                payload_hash,
            ]
        )
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        signing_key = _hmac_sha256(
            ("AWS4" + self.secret_key).encode("utf-8"), date_stamp
        )
        signing_key = _hmac_sha256(signing_key, self.region)
        signing_key = _hmac_sha256(signing_key, "s3")
        signing_key = _hmac_sha256(signing_key, "aws4_request")
        signature = hmac.new(
            signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        headers["authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
            f"SignedHeaders={signed_names}, Signature={signature}"
        )
        return url, headers

    def put_object(
        self,
        stream: Any,
        metadata: dict[str, Any] | None = None,
        *,
        object_key: str = "",
    ) -> ObjectRef:
        import httpx

        key = str(object_key or "").strip()
        if not key:
            key = self.generate_object_key(
                tenant_id=str((metadata or {}).get("tenant_id") or "default"),
                scene_id=str((metadata or {}).get("scene_id") or "unknown"),
                knowledge_base_id=str((metadata or {}).get("knowledge_base_id") or "unknown"),
                document_id=str((metadata or {}).get("document_id") or "unknown"),
                version_id=str((metadata or {}).get("version_id") or uuid.uuid4().hex),
            )
        payload = _read_stream(stream)
        url, headers = self._signed_headers("PUT", self._object_key(key), payload)
        try:
            response = httpx.put(url, content=payload, headers=headers, timeout=self.timeout, trust_env=False)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise KnowledgeStorageError(f"对象存储写入失败: {exc}") from exc
        return ObjectRef(storage_backend=self.backend, blob_key=key)

    def get_object(self, ref: ObjectRef | str) -> bytes:
        import httpx

        obj = self._ref(ref)
        url, headers = self._signed_headers("GET", self._object_key(obj.blob_key))
        try:
            response = httpx.get(url, headers=headers, timeout=self.timeout, trust_env=False)
            response.raise_for_status()
            return response.content
        except httpx.HTTPError as exc:
            raise KnowledgeStorageError(f"对象存储读取失败: {exc}") from exc

    def get_object_stream(self, ref: ObjectRef | str) -> Iterator[bytes]:
        import httpx

        obj = self._ref(ref)
        url, headers = self._signed_headers("GET", self._object_key(obj.blob_key))

        def _iter() -> Iterator[bytes]:
            try:
                with httpx.stream("GET", url, headers=headers, timeout=self.timeout, trust_env=False) as response:
                    response.raise_for_status()
                    for chunk in response.iter_bytes(1024 * 1024):
                        if chunk:
                            yield chunk
            except httpx.HTTPError as exc:
                raise KnowledgeStorageError(f"对象存储流式读取失败: {exc}") from exc

        return _iter()

    def head_object(self, ref: ObjectRef | str) -> ObjectMetadata:
        import httpx

        obj = self._ref(ref)
        url, headers = self._signed_headers("HEAD", self._object_key(obj.blob_key))
        try:
            response = httpx.head(url, headers=headers, timeout=self.timeout, trust_env=False)
            response.raise_for_status()
            size = int(response.headers.get("content-length") or 0)
            etag = str(response.headers.get("etag") or "").strip('"')
            return ObjectMetadata(
                size=size,
                backend=self.backend,
                content_type=str(response.headers.get("content-type") or ""),
                sha256=etag,
            )
        except httpx.HTTPError as exc:
            raise KnowledgeStorageError(f"对象存储元数据读取失败: {exc}") from exc

    def delete_object(self, ref: ObjectRef | str) -> None:
        import httpx

        obj = self._ref(ref)
        url, headers = self._signed_headers("DELETE", self._object_key(obj.blob_key))
        try:
            response = httpx.delete(url, headers=headers, timeout=self.timeout, trust_env=False)
            if response.status_code not in (200, 204, 404):
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise KnowledgeStorageError(f"对象存储删除失败: {exc}") from exc


class MinIOKnowledgeStorage(_S3CompatKnowledgeStorage):
    backend = "minio"

    def __init__(self, **overrides: Any) -> None:
        def env(name: str, default: str = "") -> str:
            return os.environ.get(f"CQ_KNOWLEDGE_MINIO_{name}", default).strip()

        params = {
            "endpoint": env("ENDPOINT"),
            "bucket": env("BUCKET", "cangqing-knowledge"),
            "access_key": env("ACCESS_KEY"),
            "secret_key": env("SECRET_KEY"),
            "region": env("REGION", "us-east-1"),
            "session_token": env("SESSION_TOKEN"),
            "timeout": float(env("TIMEOUT", "30") or 30),
            "path_style": env("PATH_STYLE", "1") not in ("0", "false", "False"),
            "prefix": env("PREFIX"),
            "backend": "minio",
        }
        params.update(overrides)
        super().__init__(**params)


class OSSKnowledgeStorage(_S3CompatKnowledgeStorage):
    backend = "oss"

    def __init__(self, **overrides: Any) -> None:
        def env(name: str, default: str = "") -> str:
            return os.environ.get(f"CQ_KNOWLEDGE_OSS_{name}", default).strip()

        params = {
            "endpoint": env("ENDPOINT"),
            "bucket": env("BUCKET"),
            "access_key": env("ACCESS_KEY"),
            "secret_key": env("SECRET_KEY"),
            "region": env("REGION", "us-east-1"),
            "session_token": env("SESSION_TOKEN"),
            "timeout": float(env("TIMEOUT", "30") or 30),
            "path_style": env("PATH_STYLE", "1") not in ("0", "false", "False"),
            "prefix": env("PREFIX"),
            "backend": "oss",
        }
        params.update(overrides)
        super().__init__(**params)


_STORAGE_CACHE: dict[str, KnowledgeStorage] = {}


def get_knowledge_storage(backend: str | None = None) -> KnowledgeStorage:
    """按服务端配置创建存储适配（客户端不可指定 backend）。"""
    name = (backend or os.environ.get("CQ_KNOWLEDGE_STORAGE_BACKEND", "local")).strip().lower()
    if name in ("", "local"):
        root = str(default_local_root())
        key = f"local:{root}"
        cached = _STORAGE_CACHE.get(key)
        if cached is None:
            cached = LocalKnowledgeStorage(root)
            _STORAGE_CACHE[key] = cached
        return cached
    if name == "minio":
        key = "minio:" + ":".join(
            os.environ.get(f"CQ_KNOWLEDGE_MINIO_{k}", "")
            for k in ("ENDPOINT", "BUCKET", "ACCESS_KEY", "REGION", "PREFIX")
        )
        cached = _STORAGE_CACHE.get(key)
        if cached is None:
            cached = MinIOKnowledgeStorage()
            _STORAGE_CACHE[key] = cached
        return cached
    if name == "oss":
        key = "oss:" + ":".join(
            os.environ.get(f"CQ_KNOWLEDGE_OSS_{k}", "")
            for k in ("ENDPOINT", "BUCKET", "ACCESS_KEY", "REGION", "PREFIX")
        )
        cached = _STORAGE_CACHE.get(key)
        if cached is None:
            cached = OSSKnowledgeStorage()
            _STORAGE_CACHE[key] = cached
        return cached
    raise KnowledgeStorageError(f"不支持的 KnowledgeStorage 后端: {name}")


def reset_knowledge_storage_cache() -> None:
    _STORAGE_CACHE.clear()


def copy_stream_to_bytes(stream: Any) -> bytes:
    return _read_stream(stream)


__all__ = [
    "KnowledgeStorage",
    "KnowledgeStorageError",
    "LocalKnowledgeStorage",
    "MinIOKnowledgeStorage",
    "OSSKnowledgeStorage",
    "ObjectMetadata",
    "ObjectRef",
    "copy_stream_to_bytes",
    "default_local_root",
    "get_knowledge_storage",
    "reset_knowledge_storage_cache",
]
