"""文本行级 Diff 与二进制变更提示（P0）。"""

from __future__ import annotations

import difflib
from typing import Any

_BINARY_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".pdf",
    ".docx", ".xlsx", ".pptx", ".zip", ".gz", ".tar", ".rar", ".7z",
    ".mp3", ".mp4", ".mov", ".avi", ".wav", ".woff", ".woff2", ".ttf",
    ".otf", ".bin", ".exe", ".dll", ".so", ".dylib",
)


def decode_text(raw: bytes | None) -> str | None:
    if raw is None:
        return ""
    if b"\x00" in raw:
        return None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def _looks_binary_path(path: str | None) -> bool:
    lower = str(path or "").lower()
    return any(lower.endswith(suffix) for suffix in _BINARY_SUFFIXES)


def is_binary_content(path: str | None, raw: bytes | None) -> bool:
    if raw is None:
        return _looks_binary_path(path)
    if _looks_binary_path(path):
        return True
    return decode_text(raw) is None


def _hunk_groups(old_lines: list[str], new_lines: list[str], *, context: int = 0) -> list[dict[str, Any]]:
    """按 Diff 顺序生成稳定 hunk 分组（h0, h1...）；附带内部应用所需的行区间。"""
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    groups: list[dict[str, Any]] = []
    for index, group in enumerate(matcher.get_grouped_opcodes(context)):
        if not group:
            continue
        first = group[0]
        last = group[-1]
        old_start = first[1] + 1
        new_start = first[3] + 1
        lines: list[dict[str, Any]] = []
        new_side_lines: list[str] = []
        old_count = new_count = 0
        added = deleted = 0
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for offset in range(i2 - i1):
                    text = old_lines[i1 + offset]
                    lines.append({
                        "type": "same",
                        "old_line": i1 + offset + 1,
                        "new_line": j1 + offset + 1,
                        "text": text,
                    })
                    new_side_lines.append(text)
                    old_count += 1
                    new_count += 1
            elif tag == "delete":
                for idx in range(i1, i2):
                    lines.append({
                        "type": "del", "id": f"d{idx + 1}",
                        "old_line": idx + 1, "new_line": None,
                        "text": old_lines[idx],
                    })
                    deleted += 1
                    old_count += 1
            elif tag == "insert":
                for idx in range(j1, j2):
                    lines.append({
                        "type": "add", "id": f"a{idx + 1}",
                        "old_line": None, "new_line": idx + 1,
                        "text": new_lines[idx],
                    })
                    new_side_lines.append(new_lines[idx])
                    added += 1
                    new_count += 1
            elif tag == "replace":
                for idx in range(i1, i2):
                    lines.append({
                        "type": "del", "id": f"d{idx + 1}",
                        "old_line": idx + 1, "new_line": None,
                        "text": old_lines[idx],
                    })
                    deleted += 1
                    old_count += 1
                for idx in range(j1, j2):
                    lines.append({
                        "type": "add", "id": f"a{idx + 1}",
                        "old_line": None, "new_line": idx + 1,
                        "text": new_lines[idx],
                    })
                    new_side_lines.append(new_lines[idx])
                    added += 1
                    new_count += 1
        groups.append({
            "id": f"h{index}",
            "old_i1": first[1],
            "old_i2": last[2],
            "new_side_lines": new_side_lines,
            "old_start": old_start,
            "old_lines": old_count,
            "new_start": new_start,
            "new_lines": new_count,
            "lines": lines,
            "added": added,
            "deleted": deleted,
        })
    return groups


def _hunks(old_text: str, new_text: str, *, context: int = 0) -> tuple[list[dict], int, int]:
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    hunks: list[dict] = []
    added = deleted = 0
    for group in _hunk_groups(old_lines, new_lines, context=context):
        added += int(group["added"])
        deleted += int(group["deleted"])
        hunks.append({
            "id": group["id"],
            "old_start": group["old_start"],
            "old_lines": group["old_lines"],
            "new_start": group["new_start"],
            "new_lines": group["new_lines"],
            "lines": group["lines"],
        })
    return hunks, added, deleted


def list_hunks(old_text: str, new_text: str, *, context: int = 0) -> list[dict[str, Any]]:
    """返回带稳定 id（h0, h1...）的 hunk 列表。"""
    return _hunks(old_text, new_text, context=context)[0]


def all_changed_line_ids(old_text: str, new_text: str, *, context: int = 0) -> list[str]:
    """返回所有变更行（add/del）的稳定 id 列表，顺序与 Diff 展示一致。"""
    groups = _hunk_groups(old_text.splitlines(), new_text.splitlines(), context=context)
    ids: list[str] = []
    for group in groups:
        for line in group["lines"]:
            if line["type"] in ("add", "del") and line.get("id"):
                ids.append(str(line["id"]))
    return ids


def selection_covers_all(
    old_text: str, new_text: str, selected_ids: set[str], *, context: int = 0,
) -> bool:
    """判断选择集合（hunk id 或行 id 的并集）是否覆盖全部变更行。"""
    groups = _hunk_groups(old_text.splitlines(), new_text.splitlines(), context=context)
    for group in groups:
        if group["id"] in selected_ids:
            continue
        for line in group["lines"]:
            if line["type"] in ("add", "del") and line.get("id") not in selected_ids:
                return False
    return True


def apply_selection(
    old_text: str, new_text: str, selected_ids: set[str], *, context: int = 0,
) -> str:
    """把选中的 hunk 或单个变更行（add/del 行 id）应用到基础文本，生成部分合并结果。"""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    groups = _hunk_groups(old_lines, new_lines, context=context)
    result: list[str] = []
    pos = 0
    for group in groups:
        i1, i2 = int(group["old_i1"]), int(group["old_i2"])
        result.extend(old_lines[pos:i1])
        if group["id"] in selected_ids:
            result.extend(group["new_side_lines"])
        else:
            for line in group["lines"]:
                kind = line["type"]
                line_id = line.get("id")
                if kind == "same":
                    result.append(line["text"])
                elif kind == "del":
                    if line_id not in selected_ids:
                        result.append(line["text"])
                elif kind == "add":
                    if line_id in selected_ids:
                        result.append(line["text"])
        pos = i2
    result.extend(old_lines[pos:])
    newline = "\r\n" if "\r\n" in (new_text or old_text) else "\n"
    merged = newline.join(result)
    if (new_text or old_text).endswith(("\n", "\r")) and result:
        merged += newline
    return merged


def apply_rejection(
    old_text: str, new_text: str, rejected_ids: set[str], *, context: int = 0,
) -> str:
    """把选中的 hunk 或变更行排除（拒绝），其余变更保留，生成收窄后的目标文本。"""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    groups = _hunk_groups(old_lines, new_lines, context=context)
    result: list[str] = []
    pos = 0
    for group in groups:
        i1, i2 = int(group["old_i1"]), int(group["old_i2"])
        result.extend(old_lines[pos:i1])
        if group["id"] in rejected_ids:
            result.extend(old_lines[i1:i2])
        else:
            for line in group["lines"]:
                kind = line["type"]
                line_id = line.get("id")
                if kind == "same":
                    result.append(line["text"])
                elif kind == "del":
                    if line_id in rejected_ids:
                        result.append(line["text"])
                elif kind == "add":
                    if line_id not in rejected_ids:
                        result.append(line["text"])
        pos = i2
    result.extend(old_lines[pos:])
    newline = "\r\n" if "\r\n" in (new_text or old_text) else "\n"
    merged = newline.join(result)
    if (new_text or old_text).endswith(("\n", "\r")) and result:
        merged += newline
    return merged


def apply_selected_hunks(
    old_text: str, new_text: str, selected_ids: set[str], *, context: int = 0,
) -> str:
    """把选中 hunk 应用到基础文本，生成部分合并结果文本（P1 兼容入口）。"""
    return apply_selection(old_text, new_text, selected_ids, context=context)


def compute_diff(
    old_bytes: bytes | None,
    new_bytes: bytes | None,
    *,
    change_type: str,
    old_path: str | None = None,
    new_path: str | None = None,
    file_id: str | None = None,
) -> dict[str, Any]:
    """计算文件变更 Diff：文本返回结构化行级 hunk；二进制返回变更说明。"""
    binary = (
        (old_bytes is not None and is_binary_content(old_path or new_path, old_bytes))
        or (new_bytes is not None and is_binary_content(old_path or new_path, new_bytes))
    )
    result: dict[str, Any] = {
        "file_id": file_id,
        "change_type": change_type,
        "old_path": old_path,
        "new_path": new_path,
        "binary": binary,
        "added_lines": 0,
        "deleted_lines": 0,
        "hunks": [],
        "message": "",
    }
    if binary:
        labels = {
            "added": "新增加二进制文件",
            "modified": "二进制文件已替换",
            "deleted": "二进制文件已删除",
            "renamed": "二进制文件已重命名",
        }
        message = labels.get(change_type, "二进制文件已变更")
        if change_type == "renamed":
            message += f"（{old_path or ''} → {new_path or ''}）"
        result["message"] = message
        return result

    old_text = decode_text(old_bytes) if old_bytes is not None else ""
    new_text = decode_text(new_bytes) if new_bytes is not None else ""
    if old_text is None or new_text is None:
        result["binary"] = True
        result["message"] = "二进制文件已变更"
        return result
    hunks, added, deleted = _hunks(old_text, new_text)
    result["hunks"] = hunks
    result["added_lines"] = added
    result["deleted_lines"] = deleted
    if change_type == "added":
        result["message"] = f"新增文件（{len(new_text.splitlines())} 行）"
    elif change_type == "deleted":
        result["message"] = f"删除文件（原 {len(old_text.splitlines())} 行）"
    elif change_type == "renamed":
        if not hunks:
            result["message"] = f"重命名：{old_path} → {new_path}（内容未变化）"
        else:
            result["message"] = f"重命名：{old_path} → {new_path}，内容同时修改"
    elif not hunks:
        result["message"] = "内容未变化"
    else:
        result["message"] = f"+{added} / -{deleted}"
    return result
