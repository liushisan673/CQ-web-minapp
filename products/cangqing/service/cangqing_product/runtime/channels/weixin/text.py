"""文本格式化：Markdown → 微信纯文本降级（移植自 weixin 的 markdown.ts）。

默认 plain 模式去掉 **粗体** / *斜体* / `代码` / 表格竖线 / 代码围栏，保留 URL 与
链接地址；markdown 模式仅收敛过长的标题（#####/######）与 CJK 强调标记。
"""

from __future__ import annotations

import re

OutputFormat = str  # "plain" | "markdown"

_TOKENS_RE = re.compile(
    r"```[\s\S]*?(?:```|$)|`[^`\n]*`|!?\[|"
    r"(?:[a-z][a-z\d+.-]*://|mailto:)[^\s<>`]+",
    re.IGNORECASE,
)
_TAIL_RE = re.compile(
    r"^(?:\s+(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|\((?:\\.|[^)\\])*\)))?\s*\)"
)
_CJK_RE = re.compile(r"[\u2E80-\u9FFF\uAC00-\uD7AF\uF900-\uFAFF]")


def _closing_delimiter(text: str, start: int, open_ch: str, close_ch: str) -> int:
    depth = 1
    i = start + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _read_link(text: str, start: int) -> dict | None:
    image = text[start] == "!"
    label_start = start + (2 if image else 1)
    label_end = _closing_delimiter(text, label_start - 1, "[", "]")
    if label_end < 0 or label_end + 1 >= len(text) or text[label_end + 1] != "(":
        return None

    cursor = label_end + 2
    while cursor < len(text) and text[cursor].isspace():
        cursor += 1
    if cursor >= len(text):
        return None
    if text[cursor] == "<":
        end = text.find(">", cursor + 1)
        if end < 0:
            return None
        url = text[cursor + 1:end]
        cursor = end + 1
    else:
        url_start = cursor
        while cursor < len(text) and not text[cursor].isspace() and text[cursor] != ")":
            if text[cursor] == "\\":
                cursor += 2
            elif text[cursor] == "(":
                end = _closing_delimiter(text, cursor, "(", ")")
                if end < 0:
                    return None
                cursor = end + 1
            else:
                cursor += 1
        url = text[url_start:cursor]

    tail = _TAIL_RE.match(text[cursor:])
    if not tail:
        return None
    return {
        "image": image,
        "label": text[label_start:label_end],
        "url": re.sub(r"\\([\\()\[\]])", r"\1", url),
        "end": cursor + tail.end(),
    }


def markdown_to_plain_text(text: str) -> str:
    return format_message_text(text, "plain")


def format_message_text(text: str, fmt: OutputFormat = "plain") -> str:
    """保留受支持的 Markdown 或生成可读纯文本，始终保护 URL 不被格式清理破坏。"""
    raw = str(text or "")
    if fmt == "markdown":
        result = raw
    else:
        result = re.sub(
            r"```[^\n]*\n?([\s\S]*?)```",
            lambda m: m.group(1).strip(),
            raw,
        )

    prefix = "\uE000"
    while prefix in raw:
        prefix += "\uE000"
    values: list[str] = []

    def protect(value: str) -> str:
        values.append(value)
        return f"{prefix}{len(values) - 1}\uE001"

    output = ""
    previous_end = 0
    pos = 0
    while True:
        match = _TOKENS_RE.search(result, pos)
        if match is None:
            break
        start = match.start()
        token = match.group(0)
        pos = match.end()
        if token.startswith("`"):
            inner = token if fmt == "markdown" else token[1:-1]
            output += result[previous_end:start] + protect(inner)
        elif token.endswith("["):
            link = _read_link(result, start)
            if link is None:
                continue
            label = markdown_to_plain_text(link["label"])
            if fmt == "markdown":
                value = result[start:link["end"]]
            elif not label or label == link["url"]:
                value = link["url"]
            else:
                value = f"{label}\n{link['url']}"
            output += result[previous_end:start] + (
                "" if link["image"] else protect(value)
            )
            pos = link["end"]
        else:
            url = token
            before = output + result[previous_end:start]
            line = before[before.rfind("\n") + 1:]
            open_markers: set[str] = set()
            for marker in re.findall(r"\*{1,3}|_{1,3}|~~", line):
                if marker in open_markers:
                    open_markers.remove(marker)
                else:
                    open_markers.add(marker)
            for marker in open_markers:
                if url.endswith(marker):
                    url = url[:-len(marker)]
                    pos -= len(marker)
            output += result[previous_end:start] + protect(url)
        previous_end = pos

    result = output + result[previous_end:]

    if fmt == "markdown":
        result = re.sub(r"^( {0,3})#{5,6} ", r"\1", result, flags=re.M)
        result = re.sub(
            r"(?<!\*)\*\*\*([^\n]+?)\*\*\*(?!\*)",
            lambda m: m.group(1) if _CJK_RE.search(m.group(1)) else m.group(0),
            result,
        )
        result = re.sub(
            r"(?<!_)___([^\n]+?)___(?!_)",
            lambda m: m.group(1) if _CJK_RE.search(m.group(1)) else m.group(0),
            result,
        )
        result = re.sub(
            r"(?<!\*)\*(?!\*)([^*\n]+?)\*(?!\*)",
            lambda m: m.group(1) if _CJK_RE.search(m.group(1)) else m.group(0),
            result,
        )
        result = re.sub(
            r"(?<!_)_(?!_)([^_\n]+?)_(?!_)",
            lambda m: m.group(1) if _CJK_RE.search(m.group(1)) else m.group(0),
            result,
        )
    else:
        result = re.sub(r"^\|[\s:|-]+\|$", "", result, flags=re.M)
        result = re.sub(
            r"^\|(.+)\|$",
            lambda m: "  ".join(
                cell.strip() for cell in m.group(1).split("|")
            ),
            result,
            flags=re.M,
        )
        result = re.sub(r"\*\*(.+?)\*\*", r"\1", result)
        result = re.sub(r"\*(.+?)\*", r"\1", result)
        result = re.sub(r"__(.+?)__", r"\1", result)
        result = re.sub(r"_(.+?)_", r"\1", result)
        result = re.sub(r"~~(.+?)~~", r"\1", result)
        result = re.sub(r"`(.+?)`", r"\1", result)

    return re.sub(
        re.escape(prefix) + r"(\d+)\uE001",
        lambda m: values[int(m.group(1))],
        result,
    )
