"""企微媒体上传/下载（P0）。

- 上传：``POST /cgi-bin/media/upload?type=image|voice|video|file``，multipart 字段 ``media``；
- 下载：``GET /cgi-bin/media/get?media_id=...``，返回二进制与文件名；
- 大小限制与 Node 版本一致：image 10MB / voice 2MB / video 10MB / file 20MB。
"""

from __future__ import annotations

from dataclasses import dataclass

from cangqing_product.runtime.wecom.client import DownloadResult, WecomClient
from cangqing_product.runtime.wecom.errors import WecomError

MEDIA_TYPES = ("image", "voice", "video", "file")

#: 单个媒体类型上限（字节）
MEDIA_MAX_BYTES: dict[str, int] = {
    "image": 10 * 1024 * 1024,
    "voice": 2 * 1024 * 1024,
    "video": 10 * 1024 * 1024,
    "file": 20 * 1024 * 1024,
}

_DEFAULT_FILENAME = {
    "image": "upload.jpg",
    "voice": "upload.amr",
    "video": "upload.mp4",
    "file": "upload.bin",
}


@dataclass(frozen=True)
class UploadedMedia:
    media_id: str
    media_type: str


def validate_media_type(media_type: str) -> str:
    value = str(media_type or "").strip().lower()
    if value not in MEDIA_TYPES:
        raise WecomError(
            "INVALID_REQUEST",
            f"media_type 必须是 {'/'.join(MEDIA_TYPES)}，收到 {media_type!r}",
        )
    return value


def validate_media_size(media_type: str, size: int) -> None:
    limit = MEDIA_MAX_BYTES[media_type]
    if size > limit:
        raise WecomError(
            "INVALID_REQUEST",
            f"{media_type} 超过 {limit} 字节上限（当前 {size} 字节）；"
            "请改用 file 类型或压缩后重试",
        )
    if size <= 0:
        raise WecomError("INVALID_REQUEST", "媒体内容为空")


async def upload_media(
    client: WecomClient,
    media_type: str,
    filename: str,
    data: bytes,
) -> UploadedMedia:
    """上传媒体并返回 ``media_id``。"""
    kind = validate_media_type(media_type)
    content = bytes(data or b"")
    validate_media_size(kind, len(content))
    name = str(filename or "").strip() or _DEFAULT_FILENAME[kind]
    payload = await client.post_form(
        "/cgi-bin/media/upload",
        params={"type": kind},
        files={"media": (name, content, "application/octet-stream")},
    )
    media_id = str(payload.get("media_id") or "")
    if not media_id:
        raise WecomError("WECOM_API_ERROR", "企微媒体上传未返回 media_id")
    return UploadedMedia(media_id=media_id, media_type=kind)


async def download_media(client: WecomClient, media_id: str) -> DownloadResult:
    """按 ``media_id`` 下载媒体。"""
    value = str(media_id or "").strip()
    if not value:
        raise WecomError("INVALID_REQUEST", "media_id 不能为空")
    return await client.download("/cgi-bin/media/get", {"media_id": value})
