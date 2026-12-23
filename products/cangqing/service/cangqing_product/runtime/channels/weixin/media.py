"""微信个人号媒体处理：CDN 下载/上传 + AES-128-ECB 加解密。

协议逻辑移植自 ``D:\\project\\weixin`` 的 ``cdn/*.ts`` 与 ``media/*.ts``：
- 入站：图片（``image_item.aeskey`` 优先于 ``media.aes_key``，无 key 时按明文下载）、
  语音（SILK，有可用解码库时转 WAV，否则保留原始 SILK）、文件、视频；
- 出站：``getuploadurl`` → AES-128-ECB 加密 → POST CDN（服务端错误重试 3 次）
  → 按 MIME 生成 image/video/voice/file 消息项。

边界：Python 侧没有内置 SILK 编解码器，语音消息暂不转码（入站保留 .silk，
出站仅 .silk 文件按语音条发送，其他音频按文件附件发送）。
"""

from __future__ import annotations

import base64
import hashlib
import logging
import mimetypes
import os
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

logger = logging.getLogger("cangqing_product.runtime.channels.weixin.media")

#: UploadMediaType（proto）
UPLOAD_MEDIA_IMAGE = 1
UPLOAD_MEDIA_VIDEO = 2
UPLOAD_MEDIA_FILE = 3
UPLOAD_MEDIA_VOICE = 4

#: MessageItemType（proto）
ITEM_TEXT = 1
ITEM_IMAGE = 2
ITEM_VOICE = 3
ITEM_FILE = 4
ITEM_VIDEO = 5

WEIXIN_MEDIA_MAX_BYTES = 100 * 1024 * 1024
UPLOAD_MAX_RETRIES = 3

_EXTENSION_TO_MIME: dict[str, str] = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".zip": "application/zip",
    ".tar": "application/x-tar",
    ".gz": "application/gzip",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".silk": "audio/silk",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}

_MIME_TO_EXTENSION: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "video/x-msvideo": ".avi",
    "audio/mpeg": ".mp3",
    "audio/ogg": ".ogg",
    "audio/wav": ".wav",
    "audio/silk": ".silk",
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/x-tar": ".tar",
    "application/gzip": ".gz",
    "text/plain": ".txt",
    "text/csv": ".csv",
}


class WeixinMediaError(Exception):
    pass


@dataclass
class DownloadedMedia:
    kind: str  # image / audio / video / file
    file_path: str
    mime_type: str
    file_name: str
    size: int


@dataclass
class UploadedMedia:
    filekey: str
    download_param: str
    aeskey: str  # hex（32 字符）
    file_size: int  # 明文大小
    file_size_ciphertext: int  # 密文大小


# ------------------------------------------------------------------ MIME / 文件名
def get_mime_from_filename(filename: str) -> str:
    ext = Path(str(filename or "")).suffix.lower()
    if ext in _EXTENSION_TO_MIME:
        return _EXTENSION_TO_MIME[ext]
    guessed, _ = mimetypes.guess_type(str(filename or ""))
    return guessed or "application/octet-stream"


def get_extension_from_mime(mime_type: str) -> str:
    ct = str(mime_type or "").split(";")[0].strip().lower()
    if ct in _MIME_TO_EXTENSION:
        return _MIME_TO_EXTENSION[ct]
    guessed = mimetypes.guess_extension(ct) if ct else None
    return guessed or ".bin"


def safe_filename(raw: str, fallback: str = "file") -> str:
    name = Path(str(raw or "")).name.strip()
    name = re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fff]+", "_", name).strip("._")
    return name[:120] or fallback


def _sniff_image_ext(data: bytes) -> tuple[str, str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg", "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif", "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return ".bin", "image/*"


# ------------------------------------------------------------------ AES-128-ECB
def aes_ecb_padded_size(plaintext_size: int) -> int:
    return ((max(0, int(plaintext_size)) // 16) + 1) * 16


def aes_ecb_encrypt(plaintext: bytes, key: bytes) -> bytes:
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def aes_ecb_decrypt(ciphertext: bytes, key: bytes) -> bytes:
    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(padded) + unpadder.finalize()


def parse_aes_key(aes_key_base64: str, label: str = "media") -> bytes:
    """解析 CDNMedia.aes_key：base64(16B 原始 key) 或 base64(32 字符 hex)。"""
    try:
        decoded = base64.b64decode(str(aes_key_base64 or ""))
    except Exception as exc:  # noqa: BLE001
        raise WeixinMediaError(f"{label}: aes_key 不是合法 base64") from exc
    if len(decoded) == 16:
        return decoded
    if len(decoded) == 32:
        try:
            return bytes.fromhex(decoded.decode("ascii"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise WeixinMediaError(f"{label}: aes_key hex 解码失败") from exc
    raise WeixinMediaError(
        f"{label}: aes_key 须为 16 字节或 32 字符 hex，实际 {len(decoded)} 字节"
    )


# ------------------------------------------------------------------ CDN URL
def build_cdn_download_url(encrypted_query_param: str, cdn_base_url: str) -> str:
    return (
        f"{str(cdn_base_url).rstrip('/')}/download"
        f"?encrypted_query_param={_quote(encrypted_query_param)}"
    )


def build_cdn_upload_url(
    upload_param: str, filekey: str, cdn_base_url: str,
) -> str:
    return (
        f"{str(cdn_base_url).rstrip('/')}/upload"
        f"?encrypted_query_param={_quote(upload_param)}"
        f"&filekey={_quote(filekey)}"
    )


def _quote(value: str) -> str:
    from urllib.parse import quote

    return quote(str(value or ""), safe="")


# ------------------------------------------------------------------ 入站下载
def _image_aes_key_b64(image_item: dict[str, Any], media: dict[str, Any]) -> str:
    aeskey = str(image_item.get("aeskey") or "").strip()
    if aeskey:
        try:
            return base64.b64encode(bytes.fromhex(aeskey)).decode("ascii")
        except ValueError:
            pass
    return str(media.get("aes_key") or "").strip()


async def _fetch_media_bytes(
    client: Any,
    media: dict[str, Any],
    aes_key_b64: str,
    label: str,
) -> bytes:
    param = str(media.get("encrypt_query_param") or "")
    full_url = str(media.get("full_url") or "").strip()
    url = full_url or build_cdn_download_url(param, client.cdn_base_url)
    resp = await client.http.get(url)
    if resp.status_code >= 400:
        raise WeixinMediaError(
            f"{label}: CDN 下载 HTTP {resp.status_code}"
        )
    data = resp.content
    if aes_key_b64:
        key = parse_aes_key(aes_key_b64, label)
        data = aes_ecb_decrypt(data, key)
    return data


def silk_to_wav(silk: bytes) -> bytes | None:
    """SILK→WAV 转码钩子；当前 Python 环境没有 SILK 解码依赖，返回 None。"""
    return None


def is_silk_buffer(buf: bytes) -> bool:
    return buf.startswith(b"#!SILK_V3") or buf.startswith(b"\x02#!SILK_V3")


def _write_media(directory: Path, data: bytes, file_name: str = "") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    prefix = f"{int(time.time() * 1000)}-{secrets.token_hex(4)}"
    safe = safe_filename(file_name, "") if file_name else ""
    path = directory / (f"{prefix}-{safe}" if safe else f"{prefix}.bin")
    path.write_bytes(data)
    return path


async def download_media_item(
    item: dict[str, Any],
    *,
    client: Any,
    save_dir: Path,
    max_bytes: int = WEIXIN_MEDIA_MAX_BYTES,
) -> DownloadedMedia | None:
    """下载并解密单条消息项；失败/不支持返回 None（不阻断整轮消息）。"""
    if not isinstance(item, dict):
        return None
    item_type = int(item.get("type") or 0)
    label = f"weixin item type={item_type}"
    try:
        if item_type == ITEM_IMAGE:
            info = item.get("image_item") or {}
            media = info.get("media") or {}
            if not (media.get("encrypt_query_param") or media.get("full_url")):
                return None
            key_b64 = _image_aes_key_b64(info, media)
            data = await _fetch_media_bytes(client, media, key_b64, f"{label} image")
            ext, mime = _sniff_image_ext(data)
            _check_size(data, max_bytes, label)
            path = _write_media(save_dir, data, f"image{ext}")
            return DownloadedMedia("image", str(path), mime, path.name, len(data))
        if item_type == ITEM_VOICE:
            info = item.get("voice_item") or {}
            media = info.get("media") or {}
            if (
                not (media.get("encrypt_query_param") or media.get("full_url"))
                or not media.get("aes_key")
            ):
                return None
            silk = await _fetch_media_bytes(
                client, media, str(media.get("aes_key") or ""), f"{label} voice",
            )
            _check_size(silk, max_bytes, label)
            wav = silk_to_wav(silk)
            if wav:
                path = _write_media(save_dir, wav, "voice.wav")
                return DownloadedMedia("audio", str(path), "audio/wav", path.name, len(wav))
            path = _write_media(save_dir, silk, "voice.silk")
            return DownloadedMedia("audio", str(path), "audio/silk", path.name, len(silk))
        if item_type == ITEM_FILE:
            info = item.get("file_item") or {}
            media = info.get("media") or {}
            if (
                not (media.get("encrypt_query_param") or media.get("full_url"))
                or not media.get("aes_key")
            ):
                return None
            original_name = safe_filename(str(info.get("file_name") or "file.bin"))
            data = await _fetch_media_bytes(
                client, media, str(media.get("aes_key") or ""), f"{label} file",
            )
            _check_size(data, max_bytes, label)
            mime = get_mime_from_filename(original_name)
            path = _write_media(save_dir, data, original_name)
            return DownloadedMedia("file", str(path), mime, original_name, len(data))
        if item_type == ITEM_VIDEO:
            info = item.get("video_item") or {}
            media = info.get("media") or {}
            if (
                not (media.get("encrypt_query_param") or media.get("full_url"))
                or not media.get("aes_key")
            ):
                return None
            data = await _fetch_media_bytes(
                client, media, str(media.get("aes_key") or ""), f"{label} video",
            )
            _check_size(data, max_bytes, label)
            path = _write_media(save_dir, data, "video.mp4")
            return DownloadedMedia("video", str(path), "video/mp4", path.name, len(data))
    except Exception as exc:  # noqa: BLE001 - 单个媒体失败只跳过
        logger.warning("微信入站媒体下载/解密失败，已跳过: %s", exc)
        return None
    return None


def _check_size(data: bytes, max_bytes: int, label: str) -> None:
    if len(data) > max_bytes:
        raise WeixinMediaError(
            f"{label}: 媒体超过大小上限 {max_bytes // (1024 * 1024)}MB"
        )


def item_has_downloadable_media(item: dict[str, Any]) -> bool:
    """与 weixin 一致：带转写文本的语音按文字处理，不下载。"""
    if not isinstance(item, dict):
        return False
    item_type = int(item.get("type") or 0)
    if item_type == ITEM_IMAGE:
        media = (item.get("image_item") or {}).get("media") or {}
        return bool(media.get("encrypt_query_param") or media.get("full_url"))
    if item_type == ITEM_VIDEO:
        media = (item.get("video_item") or {}).get("media") or {}
        return bool(media.get("encrypt_query_param") or media.get("full_url"))
    if item_type == ITEM_FILE:
        media = (item.get("file_item") or {}).get("media") or {}
        return bool(media.get("encrypt_query_param") or media.get("full_url"))
    if item_type == ITEM_VOICE:
        voice = item.get("voice_item") or {}
        media = voice.get("media") or {}
        if str(voice.get("text") or "").strip():
            return False
        return bool(media.get("encrypt_query_param") or media.get("full_url"))
    return False


# ------------------------------------------------------------------ 出站上传
def _cdn_media(uploaded: UploadedMedia) -> dict[str, Any]:
    return {
        "encrypt_query_param": uploaded.download_param,
        # 与 weixin 一致：aes_key 字段是 hex 字符串（32 字符）的 base64
        "aes_key": base64.b64encode(uploaded.aeskey.encode("ascii")).decode("ascii"),
        "encrypt_type": 1,
    }


async def _upload_ciphertext(
    client: Any, url: str, ciphertext: bytes, label: str,
) -> str:
    last_error: Exception | None = None
    for _attempt in range(1, UPLOAD_MAX_RETRIES + 1):
        try:
            resp = await client.http.post(
                url,
                content=ciphertext,
                headers={"Content-Type": "application/octet-stream"},
            )
        except Exception as exc:  # noqa: BLE001 - 网络错误重试
            last_error = exc
            continue
        if 400 <= resp.status_code < 500:
            detail = resp.headers.get("x-error-message") or resp.text[:200]
            raise WeixinMediaError(
                f"{label}: CDN 上传客户端错误 {resp.status_code}: {detail}"
            )
        if resp.status_code != 200:
            last_error = WeixinMediaError(
                f"{label}: CDN 上传服务端错误 {resp.status_code}: "
                f"{resp.headers.get('x-error-message') or ''}"
            )
            continue
        download_param = resp.headers.get("x-encrypted-param")
        if not download_param:
            last_error = WeixinMediaError(
                f"{label}: CDN 上传响应缺少 x-encrypted-param"
            )
            continue
        return str(download_param)
    raise last_error or WeixinMediaError(f"{label}: CDN 上传失败")


async def upload_media_to_cdn(
    *,
    client: Any,
    file_path: str,
    media_type: int,
    to_user_id: str,
    label: str = "upload",
) -> UploadedMedia:
    plaintext = Path(file_path).read_bytes()
    rawsize = len(plaintext)
    rawfilemd5 = hashlib.md5(plaintext).hexdigest()
    filesize = aes_ecb_padded_size(rawsize)
    filekey = secrets.token_hex(16)
    aeskey = os.urandom(16)

    resp = await client.get_upload_url(
        filekey=filekey,
        media_type=media_type,
        to_user_id=to_user_id,
        rawsize=rawsize,
        rawfilemd5=rawfilemd5,
        filesize=filesize,
        no_need_thumb=True,
        aeskey=aeskey.hex(),
    )
    upload_full = str(resp.get("upload_full_url") or "").strip()
    upload_param = str(resp.get("upload_param") or "").strip()
    if upload_full:
        cdn_url = upload_full
    elif upload_param:
        cdn_url = build_cdn_upload_url(upload_param, filekey, client.cdn_base_url)
    else:
        raise WeixinMediaError(f"{label}: getUploadUrl 未返回上传地址")

    ciphertext = aes_ecb_encrypt(plaintext, aeskey)
    download_param = await _upload_ciphertext(client, cdn_url, ciphertext, label)
    return UploadedMedia(
        filekey=filekey,
        download_param=download_param,
        aeskey=aeskey.hex(),
        file_size=rawsize,
        file_size_ciphertext=filesize,
    )


async def build_media_item(
    *,
    client: Any,
    file_path: str,
    to_user_id: str,
    file_name: str = "",
) -> dict[str, Any]:
    """按 MIME/扩展名上传并构造 iLink 消息项（image/video/voice/file）。"""
    path = Path(file_path)
    display_name = safe_filename(file_name or path.name)
    mime = get_mime_from_filename(file_name or path.name)
    ext = path.suffix.lower()

    if mime.startswith("video/"):
        uploaded = await upload_media_to_cdn(
            client=client, file_path=str(path), media_type=UPLOAD_MEDIA_VIDEO,
            to_user_id=to_user_id, label="weixin video",
        )
        return {
            "type": ITEM_VIDEO,
            "video_item": {
                "media": _cdn_media(uploaded),
                "video_size": uploaded.file_size_ciphertext,
            },
        }

    if mime.startswith("image/"):
        uploaded = await upload_media_to_cdn(
            client=client, file_path=str(path), media_type=UPLOAD_MEDIA_IMAGE,
            to_user_id=to_user_id, label="weixin image",
        )
        return {
            "type": ITEM_IMAGE,
            "image_item": {
                "media": _cdn_media(uploaded),
                "mid_size": uploaded.file_size_ciphertext,
            },
        }

    raw = path.read_bytes()
    if ext == ".silk" or is_silk_buffer(raw):
        uploaded = await upload_media_to_cdn(
            client=client, file_path=str(path), media_type=UPLOAD_MEDIA_VOICE,
            to_user_id=to_user_id, label="weixin voice",
        )
        return {
            "type": ITEM_VOICE,
            "voice_item": {
                "media": _cdn_media(uploaded),
                "encode_type": 6,  # silk
                "bits_per_sample": 16,
            },
        }

    uploaded = await upload_media_to_cdn(
        client=client, file_path=str(path), media_type=UPLOAD_MEDIA_FILE,
        to_user_id=to_user_id, label="weixin file",
    )
    return {
        "type": ITEM_FILE,
        "file_item": {
            "media": _cdn_media(uploaded),
            "file_name": display_name,
            "len": str(uploaded.file_size),
        },
    }
