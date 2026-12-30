"""MinerU 综合 PDF 解析适配器（WP01）。

设计目标：
- 隔离第三方解析引擎：O5 业务层只接收统一 ``StructuredDocument``；
- 不要求 GPU：开发/生产均可通过独立 CPU 解析服务或独立进程调用；
- Worker 不随进程加载 MinerU 大模型：只通过 HTTP 内部服务或独立子进程调用；
- 未部署/未配置时提供明确错误，由 ``engine`` 按配置决定回退或失败；
- 不删除原有 pypdf 解析器。

配置（全部环境变量，不硬编码）：
- CQ_MINERU_SERVICE_URL    : 独立 MinerU 解析服务地址（POST {url}/parse，multipart file）
- CQ_MINERU_SERVICE_TOKEN  : 可选 Bearer Token
- CQ_MINERU_COMMAND        : 可选本地/容器内命令模板，支持 {input} {output} 占位符
- CQ_MINERU_TIMEOUT        : 超时秒数（默认 600）

解析服务返回 JSON 约定（本系统内部契约）：
{
  "title": "...", "parser_version": "mineru-...", "page_count": 12,
  "blocks": [
    {"block_type": "heading|paragraph|formula|table|figure|caption|list|code",
     "content": "...", "page_number": 1, "chapter_path": "...",
     "bbox": [x0,y0,x1,y1], "reading_order": 1, "confidence": 0.95,
     "asset_reference": "...", "extra": {"latex": "...", "table_rows": [[...]]}}
  ],
  "assets": {...}, "warnings": [...], "metadata": {...}
}
也兼容 MinerU 常见 type/text/page_idx/bbox 字段，由 ``normalize_mineru_payload`` 归一化。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from cangqing_product.runtime.kernel.knowledge.parsing.structured import (
    StructuredBlock,
    StructuredDocument,
    normalize_block_type,
)

logger = logging.getLogger("cangqing_product.knowledge.mineru")


class MinerUUnavailableError(RuntimeError):
    """MinerU 未配置/不可用。"""


class MinerUError(RuntimeError):
    """MinerU 调用或结果解析失败。"""


def mineru_service_url() -> str:
    return os.environ.get("CQ_MINERU_SERVICE_URL", "").strip().rstrip("/")


def mineru_service_token() -> str:
    return os.environ.get("CQ_MINERU_SERVICE_TOKEN", "").strip()


def mineru_command() -> str:
    return os.environ.get("CQ_MINERU_COMMAND", "").strip()


def mineru_timeout() -> float:
    raw = os.environ.get("CQ_MINERU_TIMEOUT", "").strip()
    try:
        return max(5.0, min(float(raw), 7200.0)) if raw else 600.0
    except ValueError:
        return 600.0


def mineru_configured() -> bool:
    return bool(mineru_service_url() or mineru_command())


def mineru_status() -> dict[str, Any]:
    return {
        "configured": mineru_configured(),
        "mode": "http_service" if mineru_service_url() else ("command" if mineru_command() else "none"),
        "timeout": mineru_timeout(),
    }


def _normalize_bbox(value: Any) -> list[float] | None:
    if isinstance(value, (list, tuple)) and len(value) == 4:
        try:
            return [float(value[0]), float(value[1]), float(value[2]), float(value[3])]
        except (TypeError, ValueError):
            return None
    return None


def _table_to_text(row: Any) -> str:
    if isinstance(row, list):
        return "\n".join(
            "\t".join(str(cell if cell is not None else "") for cell in item)
            for item in row
            if isinstance(item, (list, tuple))
        )
    return str(row or "")


def normalize_mineru_payload(
    data: dict[str, Any],
    *,
    filename: str = "",
    parser_name: str = "mineru",
    parser_version: str = "",
) -> StructuredDocument:
    payload = data if isinstance(data, dict) else {}
    raw_blocks = payload.get("blocks")
    if raw_blocks is None:
        raw_blocks = payload.get("content_list")
    if raw_blocks is None:
        raw_blocks = []
    if not isinstance(raw_blocks, list):
        raise MinerUError("MinerU 返回 blocks/content_list 不是数组")
    blocks: list[StructuredBlock] = []
    for index, item in enumerate(raw_blocks, start=1):
        if not isinstance(item, dict):
            continue
        raw_type = str(
            item.get("block_type") or item.get("type") or item.get("category") or "paragraph"
        )
        btype = normalize_block_type(raw_type)
        content = ""
        extra: dict[str, Any] = {}
        if isinstance(item.get("extra"), dict):
            extra.update(item["extra"])
        if item.get("content") is not None:
            content = str(item["content"])
        elif item.get("text") is not None:
            content = str(item["text"])
        elif btype == "table":
            rows = item.get("table_rows") or item.get("rows") or item.get("table_body") or item.get("html")
            if isinstance(rows, str):
                content = rows
                extra.setdefault("table_html", rows)
            else:
                content = _table_to_text(rows)
                if isinstance(rows, list):
                    extra.setdefault("table_rows", rows)
        if btype == "formula":
            latex = item.get("latex") or item.get("text") or item.get("content") or ""
            if not content:
                content = f"$${str(latex).strip()}$$"
            extra.setdefault("latex", str(latex).strip().strip("$"))
        if btype == "figure":
            caption = item.get("caption") or item.get("image_caption") or ""
            ocr_text = item.get("ocr_text") or ""
            parts = [str(x).strip() for x in (caption, ocr_text) if str(x or "").strip()]
            if not content:
                content = "\n".join(parts) or "[图片]"
            if caption:
                extra.setdefault("caption", str(caption))
            if ocr_text:
                extra.setdefault("ocr_text", str(ocr_text))
        page_index = item.get("page_number")
        if page_index is None:
            page_idx0 = item.get("page_idx")
            if isinstance(page_idx0, int) and not isinstance(page_idx0, bool):
                page_index = page_idx0 + 1
        page_number = 0
        try:
            page_number = int(page_index or 0)
        except (TypeError, ValueError):
            page_number = 0
        confidence = item.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            confidence = None
        level = item.get("level") or extra.get("level")
        if level is not None:
            try:
                extra.setdefault("level", max(1, min(int(level), 6)))
            except (TypeError, ValueError):
                pass
        blocks.append(
            StructuredBlock(
                block_id=str(item.get("block_id") or f"mu{index}"),
                block_type=btype,
                content=content.strip(),
                page_number=page_number,
                chapter_path=str(item.get("chapter_path") or ""),
                bbox=_normalize_bbox(item.get("bbox")),
                reading_order=int(item.get("reading_order") or index),
                confidence=float(confidence) if confidence is not None else None,
                asset_reference=str(item.get("asset_reference") or item.get("img_path") or ""),
                parent_block_id=str(item.get("parent_block_id") or ""),
                parser_name=parser_name,
                parser_version=str(payload.get("parser_version") or parser_version or ""),
                extra=extra,
            )
        )
    if not blocks and isinstance(payload.get("text"), str) and payload["text"].strip():
        blocks.append(
            StructuredBlock(
                block_id="mu1",
                block_type="paragraph",
                content=payload["text"].strip(),
                parser_name=parser_name,
                parser_version=str(payload.get("parser_version") or parser_version or ""),
            )
        )
    page_count = int(payload.get("page_count") or payload.get("pages") or 0)
    if not page_count and blocks:
        page_count = max((b.page_number for b in blocks), default=0)
    return StructuredDocument(
        title=str(payload.get("title") or Path(filename).stem),
        parser_name=parser_name,
        parser_version=str(payload.get("parser_version") or parser_version or "mineru"),
        page_count=page_count,
        blocks=blocks,
        warnings=[str(w) for w in (payload.get("warnings") or [])],
        metadata=payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {},
        assets=payload.get("assets") if isinstance(payload.get("assets"), dict) else {},
    )


def parse_with_mineru(
    filename: str,
    raw: bytes,
    *,
    progress_cb: Callable[[str, int, int], None] | None = None,
) -> StructuredDocument:
    """通过独立 MinerU 解析服务（HTTP 或命令）解析 PDF。"""
    if not mineru_configured():
        raise MinerUUnavailableError(
            "MinerU 未配置（请设置 CQ_MINERU_SERVICE_URL 或 CQ_MINERU_COMMAND）"
        )
    timeout = mineru_timeout()
    if progress_cb:
        try:
            progress_cb("mineru", 0, 0)
        except Exception:  # noqa: BLE001
            pass
    if mineru_service_url():
        import httpx

        url = f"{mineru_service_url()}/parse"
        headers = {}
        token = mineru_service_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            response = httpx.post(
                url,
                files={"file": (filename or "document.pdf", raw, "application/pdf")},
                headers=headers,
                timeout=timeout,
                trust_env=False,
            )
            response.raise_for_status()
            data = response.json()
        except Exception as exc:  # noqa: BLE001
            raise MinerUError(f"MinerU 服务解析失败: {type(exc).__name__}: {exc}") from exc
        doc = normalize_mineru_payload(data, filename=filename)
        if not doc.parser_version:
            doc.parser_version = "mineru-service"
        return doc

    command = mineru_command()
    tmp = Path(tempfile.mkdtemp(prefix="cq-mineru-"))
    try:
        input_name = Path(filename or "document.pdf").name
        input_path = tmp / input_name
        input_path.write_bytes(raw)
        output_dir = tmp / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        argv = shlex.split(command, posix=os.name != "nt") if command else []
        if not argv:
            raise MinerUUnavailableError("CQ_MINERU_COMMAND 为空")
        replaced = False
        resolved: list[str] = []
        for part in argv:
            if "{input}" in part or "{output}" in part:
                replaced = True
                resolved.append(part.replace("{input}", str(input_path)).replace("{output}", str(output_dir)))
            else:
                resolved.append(part)
        if not replaced:
            resolved.extend([str(input_path), str(output_dir)])
        env = dict(os.environ)
        env.setdefault("MINERU_DEVICE_MODE", "cpu")
        try:
            completed = subprocess.run(
                resolved,
                cwd=str(tmp),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise MinerUError(f"MinerU 解析超时（>{int(timeout)}s）") from exc
        except Exception as exc:  # noqa: BLE001
            raise MinerUError(f"MinerU 命令执行失败: {type(exc).__name__}: {exc}") from exc
        if completed.returncode != 0:
            tail = (completed.stderr or completed.stdout or "").strip()[-500:]
            raise MinerUError(f"MinerU 进程失败（exit={completed.returncode}）: {tail}")
        json_files = sorted(output_dir.rglob("*.json"))
        if not json_files:
            raise MinerUError("MinerU 命令未产出 JSON 结果")
        target = None
        for candidate in json_files:
            if candidate.name in ("structured.json", "content_list.json", "result.json"):
                target = candidate
                break
        if target is None:
            target = json_files[0]
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise MinerUError(f"MinerU 结果 JSON 解析失败: {exc}") from exc
        doc = normalize_mineru_payload(data, filename=filename)
        if not doc.parser_version:
            doc.parser_version = "mineru-command"
        return doc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


__all__ = [
    "MinerUError",
    "MinerUUnavailableError",
    "mineru_configured",
    "mineru_status",
    "normalize_mineru_payload",
    "parse_with_mineru",
]
