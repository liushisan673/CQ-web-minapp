"""Knowledge document object storage adapters (local filesystem / S3-compatible MinIO and OSS)."""
from __future__ import annotations

import os
import uuid
from pathlib import Path, PurePosixPath
from typing import Protocol


class KnowledgeStorage(Protocol):
    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...
    def exists(self, key: str) -> bool: ...


def _safe_key(key: str) -> str:
    raw = str(key or "").replace("\\", "/")
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        raise ValueError("知识对象存储键无效")
    value = raw.strip("/")
    path = PurePosixPath(value)
    if not value or path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise ValueError("知识对象存储键无效")
    if "\x00" in value:
        raise ValueError("知识对象存储键无效")
    return path.as_posix()


class LocalKnowledgeStorage:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        target = (self.root / _safe_key(key)).resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise ValueError("知识对象存储键越界") from exc
        return target

    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            temp.write_bytes(bytes(data))
            os.replace(temp, target)
        finally:
            if temp.exists():
                temp.unlink()
        return _safe_key(key)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        target = self._path(key)
        try:
            target.unlink()
        except FileNotFoundError:
            return

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()


class S3CompatibleKnowledgeStorage:
    """S3-compatible adapter for MinIO and Alibaba OSS S3 endpoints."""

    def __init__(
        self, *, endpoint_url: str, bucket: str, access_key: str,
        secret_key: str, region: str = "us-east-1", prefix: str = "",
    ) -> None:
        try:
            import boto3
            from botocore.config import Config
        except ImportError as exc:  # pragma: no cover - optional production dependency
            raise RuntimeError("MinIO/OSS 对象存储需要安装 boto3") from exc
        self.bucket = bucket
        self.prefix = _safe_key(prefix) if prefix else ""
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
            config=Config(s3={"addressing_style": "path"}, signature_version="s3v4"),
        )

    def _key(self, key: str) -> str:
        safe = _safe_key(key)
        return f"{self.prefix}/{safe}" if self.prefix else safe

    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        self.client.put_object(Bucket=self.bucket, Key=self._key(key), Body=bytes(data), ContentType=content_type)
        return _safe_key(key)

    def get(self, key: str) -> bytes:
        response = self.client.get_object(Bucket=self.bucket, Key=self._key(key))
        return response["Body"].read()

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=self._key(key))

    def exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=self._key(key))
            return True
        except Exception as exc:  # noqa: BLE001 - S3 providers expose different 404 exception types
            response = getattr(exc, "response", {}) or {}
            code = str((response.get("ResponseMetadata") or {}).get("HTTPStatusCode") or "")
            if code == "404" or "NotFound" in str(exc) or "404" in str(exc):
                return False
            raise


def get_knowledge_storage() -> KnowledgeStorage:
    backend = str(os.environ.get("CQ_KNOWLEDGE_STORAGE_BACKEND", "local") or "local").strip().lower()
    data_dir = Path(os.environ.get("CQ_DATA_DIR", "data"))
    if backend in ("local", "filesystem"):
        root = Path(os.environ.get("CQ_KNOWLEDGE_STORAGE_LOCAL_DIR", str(data_dir / "knowledge-objects")))
        return LocalKnowledgeStorage(root)
    if backend in ("minio", "oss", "s3"):
        endpoint = str(os.environ.get("CQ_KNOWLEDGE_STORAGE_ENDPOINT", "")).strip()
        bucket = str(os.environ.get("CQ_KNOWLEDGE_STORAGE_BUCKET", "")).strip()
        access_key = str(os.environ.get("CQ_KNOWLEDGE_STORAGE_ACCESS_KEY", "")).strip()
        secret_key = str(os.environ.get("CQ_KNOWLEDGE_STORAGE_SECRET_KEY", "")).strip()
        if not all((endpoint, bucket, access_key, secret_key)):
            raise RuntimeError("对象存储配置不完整：需要 endpoint、bucket、access key 和 secret key")
        return S3CompatibleKnowledgeStorage(
            endpoint_url=endpoint,
            bucket=bucket,
            access_key=access_key,
            secret_key=secret_key,
            region=str(os.environ.get("CQ_KNOWLEDGE_STORAGE_REGION", "us-east-1")),
            prefix=str(os.environ.get("CQ_KNOWLEDGE_STORAGE_PREFIX", "knowledge")),
        )
    raise ValueError(f"不支持的知识对象存储后端：{backend}")
