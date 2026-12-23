"""运行可观测（docs/44 §3）。

- ``run_trace`` / ``run_span``：一次运行（模型回合）一条 trace，模型/工具调用
  各一条 span；大文本只存摘要哈希，正文仍由 checkpointer / 消息表承载；
- 运行期通过 contextvar 绑定当前 trace，``AuditedModel`` / ``AuditedTool`` 在
  原有留痕 finally 中顺手记录 span，不改 graph 代码；
- 支持导出 OTLP JSON（可接 Langfuse/Collector 等外部可观测栈）与 Prometheus
  文本格式指标。
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import math
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.jsonutil import json_load
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

_CURRENT_TRACE_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "cq_current_trace_id", default=None
)


def set_current_trace(trace_id: str | None):
    return _CURRENT_TRACE_ID.set(trace_id)


def reset_current_trace(token: Any) -> None:
    _CURRENT_TRACE_ID.reset(token)


def current_trace_id() -> str | None:
    return _CURRENT_TRACE_ID.get()


def digest(value: Any) -> str:
    """摘要哈希（sha256 前 16 位），避免大文本落 trace。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        try:
            value = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        except Exception:  # noqa: BLE001
            value = str(value)
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:16]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _usage_tokens(usage: Any) -> tuple[int, int]:
    if not isinstance(usage, dict):
        return 0, 0
    def pick(*keys: str) -> int:
        for key in keys:
            try:
                value = int(usage.get(key) or 0)
            except (TypeError, ValueError):
                value = 0
            if value:
                return value
        return 0

    tokens_in = pick("prompt_tokens", "input_tokens", "tokens_in")
    tokens_out = pick("completion_tokens", "output_tokens", "tokens_out")
    return tokens_in, tokens_out


class TraceRecorder:
    """trace/span 落库与查询（DB 错误不阻断业务调用）。"""

    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)

    # ---------------------------------------------------------------- 写入
    def start_run(
        self,
        *,
        session_id: str = "",
        employee_id: str = "",
        project_id: str = "",
        channel: str = "",
        model: str = "",
        prompt_version: str = "",
        run_id: str = "",
        meta: dict[str, Any] | None = None,
    ) -> str:
        trace_id = uuid.uuid4().hex
        now = _now_iso()
        try:
            self.db.execute(
                "INSERT INTO run_trace (id, tenant_id, run_id, session_id, employee_id, "
                "project_id, channel, model, prompt_version, status, started_at, meta) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    trace_id, self.tenant_id, run_id or trace_id, session_id, employee_id,
                    project_id or "", channel or "", model or "", prompt_version or "",
                    "running", now, json.dumps(meta or {}, ensure_ascii=False),
                ),
            )
        except Exception:  # noqa: BLE001 - 观测失败不影响运行
            return ""
        return trace_id

    def finish_run(
        self,
        trace_id: str,
        *,
        status: str = "completed",
        error: str = "",
        meta: dict[str, Any] | None = None,
    ) -> None:
        if not trace_id:
            return
        try:
            rows = self.db.query(
                "SELECT COALESCE(SUM(tokens_in),0), COALESCE(SUM(tokens_out),0), "
                "COALESCE(SUM(cost),0) FROM run_span WHERE tenant_id = ? AND trace_id = ?",
                (self.tenant_id, trace_id),
            )
            tokens_in, tokens_out, cost = (rows[0] if rows else (0, 0, 0))
            tokens_in, tokens_out = int(tokens_in or 0), int(tokens_out or 0)
            current = self.db.query(
                "SELECT meta FROM run_trace WHERE tenant_id = ? AND id = ?",
                (self.tenant_id, trace_id),
            )
            merged = dict(json_load(current[0][0], {}) if current else {})
            if isinstance(merged, dict) and meta:
                merged.update(meta)
            self.db.execute(
                "UPDATE run_trace SET status = ?, ended_at = ?, tokens_in = ?, tokens_out = ?, "
                "total_tokens = ?, cost = ?, error = ?, meta = ? "
                "WHERE tenant_id = ? AND id = ?",
                (
                    status, _now_iso(), tokens_in, tokens_out, tokens_in + tokens_out,
                    float(cost or 0), error[:1000] if error else "",
                    json.dumps(merged, ensure_ascii=False), self.tenant_id, trace_id,
                ),
            )
        except Exception:  # noqa: BLE001
            pass

    def merge_meta(self, trace_id: str, meta: dict[str, Any] | None) -> None:
        """把指标汇总合并进既有 run_trace.meta（不新增字段/Migration）。"""
        if not trace_id or not meta:
            return
        try:
            current = self.db.query(
                "SELECT meta FROM run_trace WHERE tenant_id = ? AND id = ?",
                (self.tenant_id, trace_id),
            )
            if not current:
                return
            merged = dict(json_load(current[0][0], {}) or {})
            merged.update(meta)
            self.db.execute(
                "UPDATE run_trace SET meta = ? WHERE tenant_id = ? AND id = ?",
                (json.dumps(merged, ensure_ascii=False), self.tenant_id, trace_id),
            )
        except Exception:  # noqa: BLE001 - 观测失败不影响业务
            pass

    def record_span(
        self,
        *,
        kind: str,
        name: str,
        trace_id: str | None = None,
        parent_id: str = "",
        duration_ms: int = 0,
        status: str = "ok",
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost: float = 0.0,
        input_sample: Any = None,
        output_sample: Any = None,
        input_digest: str = "",
        output_digest: str = "",
        error: str = "",
        meta: dict[str, Any] | None = None,
        run_id: str = "",
    ) -> str:
        tid = trace_id or current_trace_id()
        if not tid:
            return ""
        span_id = uuid.uuid4().hex
        try:
            self.db.execute(
                "INSERT INTO run_span (id, tenant_id, trace_id, run_id, parent_id, kind, name, "
                "input_digest, output_digest, status, duration_ms, tokens_in, tokens_out, "
                "cost, error, meta, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    span_id, self.tenant_id, tid, run_id or "", parent_id or "", kind, name or "",
                    input_digest or digest(input_sample), output_digest or digest(output_sample),
                    status, int(duration_ms or 0), int(tokens_in or 0), int(tokens_out or 0),
                    float(cost or 0), (error or "")[:1000],
                    json.dumps(meta or {}, ensure_ascii=False), _now_iso(),
                ),
            )
        except Exception:  # noqa: BLE001
            return ""
        return span_id

    # ---------------------------------------------------------------- 查询
    def _row_to_trace(self, row: tuple) -> dict[str, Any]:
        return {
            "id": row[0],
            "run_id": row[1],
            "session_id": row[2],
            "employee_id": row[3],
            "project_id": row[4],
            "channel": row[5],
            "model": row[6],
            "prompt_version": row[7],
            "status": row[8],
            "started_at": str(row[9] or ""),
            "ended_at": str(row[10] or "") if row[10] else "",
            "tokens_in": int(row[11] or 0),
            "tokens_out": int(row[12] or 0),
            "total_tokens": int(row[13] or 0),
            "cost": float(row[14] or 0),
            "error": row[15] or "",
            "meta": json_load(row[16], {}),
        }

    _TRACE_COLUMNS = (
        "id, run_id, session_id, employee_id, project_id, channel, model, "
        "prompt_version, status, started_at, ended_at, tokens_in, tokens_out, "
        "total_tokens, cost, error, meta"
    )

    def list_traces(
        self,
        *,
        limit: int = 50,
        session_id: str | None = None,
        employee_id: str | None = None,
        status: str | None = None,
        since: str | None = None,
    ) -> list[dict[str, Any]]:
        conds, params = ["tenant_id = ?"], [self.tenant_id]
        if session_id:
            conds.append("session_id = ?")
            params.append(session_id)
        if employee_id:
            conds.append("employee_id = ?")
            params.append(employee_id)
        if status:
            conds.append("status = ?")
            params.append(status)
        if since:
            conds.append("started_at >= ?")
            params.append(since)
        sql = (
            f"SELECT {self._TRACE_COLUMNS} FROM run_trace WHERE "
            + " AND ".join(conds)
            + " ORDER BY started_at DESC LIMIT ?"
        )
        params.append(max(1, min(int(limit or 50), 500)))
        try:
            rows = self.db.query(sql, tuple(params))
        except Exception:  # noqa: BLE001 - 旧库未迁移时返回空
            return []
        return [self._row_to_trace(r) for r in rows]

    def get_trace(self, trace_ref: str) -> dict[str, Any] | None:
        try:
            rows = self.db.query(
                f"SELECT {self._TRACE_COLUMNS} FROM run_trace "
                "WHERE tenant_id = ? AND (id = ? OR run_id = ?) "
                "ORDER BY started_at DESC LIMIT 1",
                (self.tenant_id, trace_ref, trace_ref),
            )
        except Exception:  # noqa: BLE001
            return None
        if not rows:
            return None
        trace = self._row_to_trace(rows[0])
        spans = self.db.query(
            "SELECT id, parent_id, kind, name, input_digest, output_digest, status, "
            "duration_ms, tokens_in, tokens_out, cost, error, meta, created_at "
            "FROM run_span WHERE tenant_id = ? AND trace_id = ? ORDER BY created_at",
            (self.tenant_id, trace["id"]),
        )
        trace["spans"] = [
            {
                "id": r[0],
                "parent_id": r[1],
                "kind": r[2],
                "name": r[3],
                "input_digest": r[4],
                "output_digest": r[5],
                "status": r[6],
                "duration_ms": int(r[7] or 0),
                "tokens_in": int(r[8] or 0),
                "tokens_out": int(r[9] or 0),
                "cost": float(r[10] or 0),
                "error": r[11] or "",
                "meta": json_load(r[12], {}),
                "created_at": str(r[13] or ""),
            }
            for r in spans
        ]
        return trace

    # ---------------------------------------------------------------- 导出
    def export_otel(self, trace_ref: str) -> dict[str, Any] | None:
        """导出 OTLP JSON（resourceSpans/scopeSpans），可导入外部可观测栈。"""
        trace = self.get_trace(trace_ref)
        if trace is None:
            return None
        def ns(ts: str) -> str:
            if not ts:
                return "0"
            try:
                parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return str(int(parsed.timestamp() * 1_000_000_000))
            except ValueError:
                return "0"

        start_ns = ns(trace["started_at"])
        end_ns = ns(trace["ended_at"] or trace["started_at"])
        trace_id = str(trace["id"]).ljust(32, "0")[:32]
        spans = []
        for span in trace["spans"]:
            span_id = hashlib.md5(str(span["id"]).encode("utf-8")).hexdigest()[:16]
            created = ns(span["created_at"])
            spans.append({
                "traceId": trace_id,
                "spanId": span_id,
                "name": f"{span['kind']}:{span['name']}",
                "kind": 1,
                "startTimeUnixNano": created,
                "endTimeUnixNano": str(int(created) + int(span["duration_ms"]) * 1_000_000),
                "attributes": [
                    {"key": "cq.kind", "value": {"stringValue": span["kind"]}},
                    {"key": "cq.status", "value": {"stringValue": span["status"]}},
                    {"key": "cq.duration_ms", "value": {"intValue": str(span["duration_ms"])}},
                    {"key": "cq.tokens_in", "value": {"intValue": str(span["tokens_in"])}},
                    {"key": "cq.tokens_out", "value": {"intValue": str(span["tokens_out"])}},
                    *([{"key": "cq.error", "value": {"stringValue": span["error"]}}] if span["error"] else []),
                ],
                "status": {
                    "code": 2 if span["status"] not in ("ok", "interrupted") else 1,
                    **({"message": span["error"]} if span["error"] else {}),
                },
            })
        return {
            "resourceSpans": [{
                "resource": {"attributes": [
                    {"key": "service.name", "value": {"stringValue": "cangqing-runtime"}},
                    {"key": "cq.tenant_id", "value": {"stringValue": self.tenant_id}},
                    {"key": "cq.employee_id", "value": {"stringValue": trace["employee_id"]}},
                    {"key": "cq.session_id", "value": {"stringValue": trace["session_id"]}},
                ]},
                "scopeSpans": [{
                    "scope": {"name": "cangqing.observability", "version": "1.0.0"},
                    "spans": [{
                        "traceId": trace_id,
                        "spanId": hashlib.md5(trace_id.encode("utf-8")).hexdigest()[:16],
                        "name": "run",
                        "kind": 1,
                        "startTimeUnixNano": start_ns,
                        "endTimeUnixNano": end_ns,
                        "attributes": [
                            {"key": "cq.run_id", "value": {"stringValue": trace["run_id"]}},
                            {"key": "cq.model", "value": {"stringValue": trace["model"]}},
                            {"key": "cq.status", "value": {"stringValue": trace["status"]}},
                            {"key": "cq.total_tokens", "value": {"intValue": str(trace["total_tokens"])}},
                            {"key": "cq.cost", "value": {"doubleValue": trace["cost"]}},
                        ],
                        "status": {"code": 2 if trace["status"] == "failed" else 1},
                    }, *spans],
                }],
            }]
        }

    # ---------------------------------------------------------------- 看板
    @staticmethod
    def _percentile(values: list[int], p: float) -> int:
        if not values:
            return 0
        ordered = sorted(values)
        index = min(len(ordered) - 1, max(0, int(math.ceil(p / 100.0 * len(ordered))) - 1))
        return int(ordered[index])

    def dashboard(self, *, days: int = 7) -> dict[str, Any]:
        try:
            since = (datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))).isoformat()
            traces = self.db.query(
                "SELECT status, tokens_in, tokens_out, total_tokens, cost, started_at, ended_at "
                "FROM run_trace WHERE tenant_id = ? AND started_at >= ?",
                (self.tenant_id, since),
            )
            spans = self.db.query(
                "SELECT kind, name, status, duration_ms, tokens_in, tokens_out, cost, created_at "
                "FROM run_span WHERE tenant_id = ? AND created_at >= ?",
                (self.tenant_id, since),
            )
            reviews = self.db.query(
                "SELECT status, created_at, decided_at FROM human_review WHERE tenant_id = ?",
                (self.tenant_id,),
            )
        except Exception:  # noqa: BLE001
            traces, spans, reviews = [], [], []

        total_runs = len(traces)
        by_status: dict[str, int] = {}
        tokens_in = tokens_out = 0
        total_cost = 0.0
        for status, t_in, t_out, _total, cost, _start, _end in traces:
            by_status[str(status)] = by_status.get(str(status), 0) + 1
            tokens_in += int(t_in or 0)
            tokens_out += int(t_out or 0)
            total_cost += float(cost or 0)
        completed = by_status.get("completed", 0) + by_status.get("interrupted", 0)

        durations: list[int] = []
        tool_total = tool_fail = 0
        tool_stats: dict[str, dict[str, int]] = {}
        for kind, name, status, duration_ms, _ti, _to, _cost, _created in spans:
            durations.append(int(duration_ms or 0))
            if str(kind) == "tool":
                tool_total += 1
                entry = tool_stats.setdefault(str(name), {"calls": 0, "failed": 0, "total_ms": 0})
                entry["calls"] += 1
                entry["total_ms"] += int(duration_ms or 0)
                if str(status) != "ok":
                    tool_fail += 1
                    entry["failed"] += 1

        pending = 0
        rejected = 0
        decided = 0
        waits: list[float] = []
        for status, created_at, decided_at in reviews:
            status = str(status)
            if status == "pending":
                pending += 1
            elif status == "rejected":
                rejected += 1
                decided += 1
            elif status == "submitted":
                decided += 1
            if decided_at and created_at:
                try:
                    start = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
                    end = datetime.fromisoformat(str(decided_at).replace("Z", "+00:00"))
                    if start.tzinfo is None:
                        start = start.replace(tzinfo=timezone.utc)
                    if end.tzinfo is None:
                        end = end.replace(tzinfo=timezone.utc)
                    waits.append(max(0.0, (end - start).total_seconds()))
                except ValueError:
                    pass

        recent = self.list_traces(limit=20)
        return {
            "window_days": max(1, int(days)),
            "runs": {
                "total": total_runs,
                "by_status": by_status,
                "success_rate": round(completed / total_runs, 4) if total_runs else 0.0,
            },
            "tokens": {"in": tokens_in, "out": tokens_out, "total": tokens_in + tokens_out},
            "cost": round(total_cost, 6),
            "latency_ms": {
                "p50": self._percentile(durations, 50),
                "p95": self._percentile(durations, 95),
                "max": max(durations) if durations else 0,
            },
            "tools": {
                "calls": tool_total,
                "failed": tool_fail,
                "failure_rate": round(tool_fail / tool_total, 4) if tool_total else 0.0,
                "top": sorted(
                    (
                        {
                            "name": name,
                            "calls": stat["calls"],
                            "failed": stat["failed"],
                            "avg_ms": int(stat["total_ms"] / stat["calls"]) if stat["calls"] else 0,
                        }
                        for name, stat in tool_stats.items()
                    ),
                    key=lambda item: (-item["failed"], -item["calls"]),
                )[:10],
            },
            "reviews": {
                "pending": pending,
                "decided": decided,
                "rejected": rejected,
                "reject_rate": round(rejected / decided, 4) if decided else 0.0,
                "avg_wait_seconds": round(sum(waits) / len(waits), 2) if waits else 0.0,
            },
            "recent_traces": recent,
        }

    # -------------------------------------------------------------- Prometheus
    def prometheus_text(self) -> str:
        try:
            trace_rows = self.db.query(
                "SELECT status, COUNT(*), COALESCE(SUM(tokens_in),0), COALESCE(SUM(tokens_out),0), "
                "COALESCE(SUM(cost),0) FROM run_trace WHERE tenant_id = ? GROUP BY status",
                (self.tenant_id,),
            )
            span_rows = self.db.query(
                "SELECT kind, name, status, COUNT(*), COALESCE(SUM(duration_ms),0) "
                "FROM run_span WHERE tenant_id = ? GROUP BY kind, name, status",
                (self.tenant_id,),
            )
            pending_rows = self.db.query(
                "SELECT COUNT(*) FROM human_review WHERE tenant_id = ? AND status = 'pending'",
                (self.tenant_id,),
            )
            eval_rows = self.db.query(
                "SELECT COUNT(*), COALESCE(AVG(pass_rate),0) FROM eval_run "
                "WHERE tenant_id = ? AND status = 'completed'",
                (self.tenant_id,),
            )
        except Exception:  # noqa: BLE001
            trace_rows, span_rows, pending_rows, eval_rows = [], [], [], []

        def esc(value: str) -> str:
            return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")

        lines = [
            "# HELP cangqing_runs_total 运行总数（按状态）",
            "# TYPE cangqing_runs_total counter",
        ]
        tokens_in = tokens_out = 0
        cost = 0.0
        for status, count, t_in, t_out, total_cost in trace_rows:
            status = str(status)
            lines.append(f'cangqing_runs_total{{status="{esc(status)}"}} {int(count)}')
            tokens_in += int(t_in or 0)
            tokens_out += int(t_out or 0)
            cost += float(total_cost or 0)
        lines += [
            "# HELP cangqing_tokens_total token 总量（按方向）",
            "# TYPE cangqing_tokens_total counter",
            f'cangqing_tokens_total{{direction="in"}} {tokens_in}',
            f'cangqing_tokens_total{{direction="out"}} {tokens_out}',
            "# HELP cangqing_cost_total 累计成本（如模型配置了单价）",
            "# TYPE cangqing_cost_total counter",
            f"cangqing_cost_total {cost}",
            "# HELP cangqing_spans_total span 数量与总耗时",
            "# TYPE cangqing_spans_total counter",
        ]
        for kind, name, status, count, duration_sum in span_rows:
            labels = (
                f'kind="{esc(kind)}",name="{esc(name)}",status="{esc(status)}"'
            )
            lines.append(f"cangqing_spans_total{{{labels}}} {int(count)}")
            lines.append(f"cangqing_span_duration_ms_sum{{{labels}}} {int(duration_sum or 0)}")
        pending = int(pending_rows[0][0]) if pending_rows else 0
        eval_count = int(eval_rows[0][0]) if eval_rows else 0
        eval_avg = float(eval_rows[0][1] or 0) if eval_rows else 0.0
        lines += [
            "# HELP cangqing_reviews_pending 待人工审核数量",
            "# TYPE cangqing_reviews_pending gauge",
            f"cangqing_reviews_pending {pending}",
            "# HELP cangqing_eval_runs_completed 已完成评测次数",
            "# TYPE cangqing_eval_runs_completed counter",
            f"cangqing_eval_runs_completed {eval_count}",
            "# HELP cangqing_eval_pass_rate_avg 平均评测通过率（最近全部已完成运行）",
            "# TYPE cangqing_eval_pass_rate_avg gauge",
            f"cangqing_eval_pass_rate_avg {round(eval_avg, 4)}",
        ]
        return "\n".join(lines) + "\n"


def record_current_span(
    db: Database,
    *,
    kind: str,
    name: str,
    duration_ms: int = 0,
    status: str = "ok",
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost: float = 0.0,
    input_sample: Any = None,
    output_sample: Any = None,
    error: str = "",
    meta: dict[str, Any] | None = None,
    tenant_id: str | None = None,
) -> str:
    """在当前 trace 上下文里记一条 span；无 trace 或落库失败静默跳过。"""
    if not current_trace_id():
        return ""
    try:
        return TraceRecorder(db, tenant_id=tenant_id).record_span(
            kind=kind, name=name, duration_ms=duration_ms, status=status,
            tokens_in=tokens_in, tokens_out=tokens_out, cost=cost,
            input_sample=input_sample, output_sample=output_sample,
            error=error, meta=meta,
        )
    except Exception:  # noqa: BLE001
        return ""
