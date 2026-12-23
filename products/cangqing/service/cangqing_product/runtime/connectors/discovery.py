"""动态工具发现（docs/88 §5.3，P0-C2）。

首期不引入 Embedding 语义召回、不增加额外大模型调用：
- 规则匹配：工具名精确命中、平台/连接器别名（可配置）、分类关键词；
- 确定性词法匹配（复用技能目录的分词思路）；
- 元数据过滤（Provider / 分类 / 权限由调用方在前后执行）。

预留可插拔 ``DiscoveryAdapter`` 协议，未来语义召回替换/叠加不影响上层。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from cangqing_product.runtime.connectors.registry import ToolMetadata

DEFAULT_TOP_K = 8
DEFAULT_MIN_SCORE = 4
ENV_ALIASES = "CQ_TOOL_DISCOVERY_ALIASES"
ENV_MIN_SCORE = "CQ_TOOL_DISCOVERY_MIN_SCORE"
ENV_TOP_K = "CQ_TOOL_DISCOVER_TOP_K"

_GREETING_RE = re.compile(
    r"^\s*(?:你好|您好|嗨|哈喽|hi|hello|hey|在吗|早上好|下午好|晚上好|谢谢|感谢|好的|嗯|ok)[\s!！。,.，~～]*$",
    re.I,
)

_DEFAULT_ALIASES: dict[str, list[str]] = {
    "wecom": ["企业微信", "企微", "wecom", "微信"],
    "crm": ["crm", "客户关系", "客户"],
    "erp": ["erp", "订单", "发票", "回款", "报表"],
    "erpnext": ["erpnext", "erp"],
    "ding": ["钉钉", "dingtalk", "ding"],
    "dingtalk": ["钉钉", "dingtalk"],
    "fei": ["飞书", "feishu", "lark"],
    "feishu": ["飞书", "feishu", "lark"],
}

_CATEGORY_KEYWORDS: dict[str, list[str]] = {
    "approval": ["审批", "approval", "请假", "报销"],
    "meeting": ["会议", "日程", "日历", "calendar", "meeting", "schedule"],
    "contacts": ["通讯录", "联系人", "组织", "成员", "contact", "department"],
    "file": ["文件", "文档", "附件", "下载", "上传", "file", "doc"],
    "knowledge": ["知识库", "检索", "资料", "kb"],
    "crm": ["客户", "crm", "customer"],
    "erp": ["订单", "报表", "发票", "回款", "erp"],
}


def discover_top_k() -> int:
    raw = str(os.environ.get(ENV_TOP_K, str(DEFAULT_TOP_K)) or "").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_TOP_K


def _min_score() -> int:
    raw = str(os.environ.get(ENV_MIN_SCORE, str(DEFAULT_MIN_SCORE)) or "").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_MIN_SCORE


def _aliases() -> dict[str, list[str]]:
    merged = {key: list(values) for key, values in _DEFAULT_ALIASES.items()}
    raw = str(os.environ.get(ENV_ALIASES, "") or "").strip()
    if not raw:
        return merged
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return merged
    if not isinstance(data, dict):
        return merged
    for key, value in data.items():
        if isinstance(value, str):
            merged[str(key).lower()] = [value]
        elif isinstance(value, list):
            merged[str(key).lower()] = [str(item) for item in value if str(item).strip()]
    return merged


def _terms(text: str) -> set[str]:
    lowered = (text or "").lower()
    result: set[str] = set(re.findall(r"[a-z0-9_][a-z0-9_.-]*", lowered))
    result.update(re.findall(r"[\u4e00-\u9fff]+[a-z0-9_.-]*", lowered))
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", lowered):
        result.add(run)
        result.update(run[i : i + 2] for i in range(len(run) - 1))
    return {item for item in result if item}


def is_trivial_query(query: str) -> bool:
    """自然问候/寒暄在规则层直接判定无需外部工具。"""
    text = str(query or "").strip()
    if not text:
        return True
    if _GREETING_RE.fullmatch(text):
        return True
    return False


@dataclass
class DiscoveryCandidate:
    meta: ToolMetadata
    score: int
    reason: str = "lexical"
    matched_terms: list[str] = field(default_factory=list)


class DiscoveryAdapter(Protocol):
    def discover(
        self,
        *,
        query: str,
        tools: list[ToolMetadata],
        provider: str | None = None,
        category: str | None = None,
        top_k: int | None = None,
    ) -> list[DiscoveryCandidate]: ...


class RuleLexicalAdapter:
    """首期规则 + 元数据过滤 + 确定性词法召回。"""

    def alias_map(self) -> dict[str, list[str]]:
        return _aliases()

    def _provider_aliases(self, meta: ToolMetadata, aliases: dict[str, list[str]]) -> list[str]:
        values: list[str] = []
        for key in (
            str(meta.connector_id or "").lower(),
            str(meta.provider or "").lower(),
        ):
            if key and key in aliases:
                values.extend(aliases[key])
            if key:
                values.append(key)
        # 同名前缀（如 server 名即工具前缀）
        prefix = str(meta.tool_name or "").split(".", 1)[0].lower()
        if prefix and prefix in aliases:
            values.extend(aliases[prefix])
        seen: set[str] = set()
        out: list[str] = []
        for item in values:
            text = str(item or "").strip()
            if len(text) < 2 or text.lower() in seen:
                continue
            seen.add(text.lower())
            out.append(text)
        return out

    def _score(
        self, meta: ToolMetadata, query: str, query_lower: str, query_terms: set[str],
        aliases: dict[str, list[str]],
    ) -> DiscoveryCandidate | None:
        tool_name = str(meta.tool_name or "")
        tool_lower = tool_name.lower()
        raw_name = tool_name.split(".", 1)[1] if "." in tool_lower else tool_lower
        score = 0
        reasons: list[str] = []
        matched: set[str] = set()

        if (tool_lower and tool_lower in query_lower) or (raw_name and raw_name in query_lower):
            score += 100
            reasons.append("exact_name")

        provider_hit = False
        for alias in self._provider_aliases(meta, aliases):
            if alias.lower() in query_lower:
                provider_hit = True
                matched.add(alias)
        if provider_hit:
            score += 40
            reasons.append("provider_alias")

        category = str(meta.tool_category or "")
        category_hit = False
        for keyword in _CATEGORY_KEYWORDS.get(category, []):
            if keyword.lower() in query_lower:
                category_hit = True
                matched.add(keyword)
        if category_hit:
            score += 25
            reasons.append("category")

        name_terms = _terms(tool_name)
        desc_terms = _terms(meta.description or "")
        capability_terms = _terms(meta.capability or "")
        name_overlap = query_terms & name_terms
        desc_overlap = query_terms & desc_terms
        # capability 通常包含 description 前缀，避免同一词重复计分导致误召回
        cap_overlap = query_terms & (capability_terms - desc_terms - name_terms)
        score += 5 * len(name_overlap) + 3 * len(desc_overlap) + len(cap_overlap)
        matched.update(name_overlap)
        matched.update(desc_overlap)
        matched.update(cap_overlap)
        if name_overlap or desc_overlap or cap_overlap:
            reasons.append("lexical")

        if score < _min_score() or not reasons:
            return None
        return DiscoveryCandidate(
            meta=meta,
            score=score,
            reason="+".join(reasons),
            matched_terms=sorted(matched)[:8],
        )

    def discover(
        self,
        *,
        query: str,
        tools: list[ToolMetadata],
        provider: str | None = None,
        category: str | None = None,
        top_k: int | None = None,
    ) -> list[DiscoveryCandidate]:
        text = str(query or "").strip()
        if not text or not tools:
            return []
        provider_filter = str(provider or "").strip().lower()
        category_filter = str(category or "").strip().lower()
        filtered: list[ToolMetadata] = []
        for meta in tools:
            if provider_filter and provider_filter not in (
                str(meta.provider).lower(), str(meta.connector_id).lower(),
            ):
                continue
            if category_filter and str(meta.tool_category).lower() != category_filter:
                continue
            filtered.append(meta)
        if not filtered:
            return []
        query_lower = text.lower()
        if is_trivial_query(text):
            # 纯问候不触发外部工具；显式工具名仍按精确命中兜底
            filtered_explicit = [
                meta for meta in filtered
                if str(meta.tool_name or "").lower() in query_lower
            ]
            if not filtered_explicit:
                return []
            filtered = filtered_explicit
        query_terms = _terms(text)
        if not query_terms and not filtered:
            return []
        aliases = self.alias_map()
        candidates: list[DiscoveryCandidate] = []
        for meta in filtered:
            candidate = self._score(meta, text, query_lower, query_terms, aliases)
            if candidate is not None:
                candidates.append(candidate)
        candidates.sort(key=lambda item: (-item.score, item.meta.tool_name))
        limit = discover_top_k() if top_k is None else max(1, int(top_k))
        return candidates[:limit]


def default_discovery_adapter() -> RuleLexicalAdapter:
    return RuleLexicalAdapter()
