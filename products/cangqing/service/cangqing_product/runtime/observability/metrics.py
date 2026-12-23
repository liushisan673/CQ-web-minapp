"""P0-A 运行期性能指标收集器（docs/88 §11.1）。

目标：在不改变业务行为的前提下，为每次 Run 收集阶段耗时、计数与三类首字/总耗时
指标（First Model Delta / User-visible TTFT / Total Latency），结束时一次性汇总写入
现有 ``run_trace.meta`` 与结构化日志；禁止逐 delta 同步写库，不记录正文/凭据。

所有打点默认开启，可通过 ``CQ_PERF_METRICS_ENABLED=0`` 整体关闭；关闭时不会创建
收集器，各埋点函数退化为空操作。
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import time
from typing import Any, Iterator

logger = logging.getLogger("cangqing_product.runtime.observability.metrics")

ENV_ENABLED = "CQ_PERF_METRICS_ENABLED"
ENV_TRACE_META = "CQ_PERF_METRICS_TRACE_META"
ENV_LOG = "CQ_PERF_METRICS_LOG"
ENV_MAX_UNINJECTED = "CQ_PERF_MAX_UNINJECTED_RECORDS"
DEFAULT_MAX_UNINJECTED = 50
SCHEMA_VERSION = 1

#: 单次 Run 最多保留的模型首 delta 采样数，避免多轮工具回环无限增长
MAX_FIRST_DELTA_SAMPLES = 20


def _env_flag(name: str, default: str = "1") -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        raw = default
    return str(raw).strip().lower() not in ("0", "false", "no", "off", "")


def metrics_enabled() -> bool:
    return _env_flag(ENV_ENABLED, "1")


def trace_meta_enabled() -> bool:
    return metrics_enabled() and _env_flag(ENV_TRACE_META, "1")


def log_enabled() -> bool:
    return metrics_enabled() and _env_flag(ENV_LOG, "1")


def _max_uninjected() -> int:
    raw = os.environ.get(ENV_MAX_UNINJECTED, "")
    if not str(raw).strip():
        return DEFAULT_MAX_UNINJECTED
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_MAX_UNINJECTED


def wall_now_ms() -> float:
    return time.time() * 1000.0


def mono_now_ms() -> float:
    return time.perf_counter() * 1000.0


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

    return (
        pick("prompt_tokens", "input_tokens", "tokens_in"),
        pick("completion_tokens", "output_tokens", "tokens_out"),
    )


def _ms(value: float) -> float:
    return round(max(0.0, float(value)), 3)


class RunMetrics:
    """单次 Run 的指标收集器（按 Run/任务隔离，禁止跨 Run 共享）。"""

    def __init__(
        self,
        *,
        run_id: str = "",
        session_id: str = "",
        employee_id: str = "",
        tenant_id: str = "",
        request_received_ms: float | None = None,
        anchor_source: str = "executor",
    ) -> None:
        self.run_id = str(run_id or "")
        self.session_id = str(session_id or "")
        self.employee_id = str(employee_id or "")
        self.tenant_id = str(tenant_id or "")
        self.started_mono_ms = mono_now_ms()
        self.started_wall_ms = wall_now_ms()
        if request_received_ms is not None:
            try:
                self.request_received_ms = float(request_received_ms)
            except (TypeError, ValueError):
                self.request_received_ms = self.started_wall_ms
                anchor_source = "executor"
        else:
            self.request_received_ms = self.started_wall_ms
            anchor_source = "executor"
        self.anchor_source = anchor_source

        self.timings: dict[str, float] = {}
        self.counters: dict[str, int | float] = {
            "tool_calls": 0,
            "tool_call_failures": 0,
            "tool_schema_refresh_count": 0,
            "prompt_tokens": 0,
            "output_tokens": 0,
        }
        self.tools: dict[str, Any] = {
            "discovered": 0,
            "injected": 0,
            "schema_chars": 0,
            "schema_tokens_est": 0,
            "not_injected": [],
            "not_injected_total": 0,
        }
        self.planning: dict[str, Any] = {
            "triggered": False,
            "model_calls": 0,
            "success": 0,
            "timeout": 0,
            "degraded": 0,
            "skipped": 0,
            "declined": 0,
        }
        self.model: dict[str, Any] = {
            "calls": 0,
            "prompt_tokens": 0,
            "output_tokens": 0,
            "first_delta_ms": None,
            "first_delta_kind": "",
            "first_delta_samples_ms": [],
        }
        self.db: dict[str, Any] = {
            "queries": 0,
            "executes": 0,
            "transactions": 0,
            "duration_ms": 0.0,
        }
        self.connectors: dict[str, Any] = {
            "starts": 0,
            "start_duration_ms": 0.0,
            "start_failures": 0,
            "resident_count": 0,
        }
        self.anchors: dict[str, Any] = {
            "request_received_source": self.anchor_source,
            "user_visible_ttft_fallback": False,
            "first_visible_delta_kind": "",
            "trace_id": "",
        }
        self._message_in_mono: float | None = None
        self._first_visible_mono: float | None = None
        self._last_visible_mono: float | None = None
        self._visible_delta_count = 0
        self._model_call_active = False
        self._model_request_sent_mono: float | None = None
        self._model_delta_recorded = False

    # ------------------------------------------------------------ 基础打点
    @classmethod
    def from_request(cls, context: Any) -> "RunMetrics | None":
        if not metrics_enabled():
            return None
        request = getattr(context, "request", None)
        metadata = getattr(request, "metadata", None)
        metadata = metadata if isinstance(metadata, dict) else {}
        perf = metadata.get("_perf")
        perf = perf if isinstance(perf, dict) else {}
        metrics = cls(
            run_id=str(getattr(context, "run_id", "") or ""),
            session_id=str(
                getattr(request, "conversation_id", "")
                or metadata.get("session_id")
                or ""
            ),
            employee_id=str(metadata.get("employee_id") or ""),
            tenant_id=str(getattr(request, "tenant_id", "") or ""),
            request_received_ms=perf.get("request_received_ms"),
            anchor_source="bff" if perf.get("request_received_ms") else "executor",
        )
        for key in ("auth_duration_ms", "session_load_duration_ms"):
            value = perf.get(key)
            if isinstance(value, (int, float)) and value >= 0:
                name = "auth_duration" if key.startswith("auth") else "session_load_duration"
                metrics.add_timing(name, value)
        return metrics

    def add_timing(self, name: str, duration_ms: float | None) -> None:
        if duration_ms is None:
            return
        self.timings[name] = _ms(self.timings.get(name, 0.0) + float(duration_ms))

    def inc(self, name: str, delta: int | float = 1) -> None:
        self.counters[name] = self.counters.get(name, 0) + delta

    @contextlib.contextmanager
    def measure(self, name: str) -> Iterator[None]:
        started = mono_now_ms()
        try:
            yield
        finally:
            self.add_timing(name, mono_now_ms() - started)

    # ------------------------------------------------------------ 数据库计数
    def record_db_operation(self, kind: str, duration_ms: float) -> None:
        if kind == "query":
            self.db["queries"] = int(self.db["queries"]) + 1
        elif kind in ("execute", "executemany"):
            self.db["executes"] = int(self.db["executes"]) + 1
        self.db["duration_ms"] = _ms(float(self.db["duration_ms"]) + max(0.0, float(duration_ms)))

    def record_db_transaction(self) -> None:
        self.db["transactions"] = int(self.db["transactions"]) + 1

    def record_db_duration(self, duration_ms: float) -> None:
        self.db["duration_ms"] = _ms(float(self.db["duration_ms"]) + max(0.0, float(duration_ms)))

    # ------------------------------------------------------------ 工具与连接器
    def record_schema_fetch(self, duration_ms: float) -> None:
        self.add_timing("tool_schema_duration", duration_ms)
        self.inc("tool_schema_refresh_count")

    def set_tool_schema_stats(
        self, *, discovered: int, injected: int, chars: int, tokens_est: int
    ) -> None:
        self.tools["discovered"] = max(0, int(discovered))
        self.tools["injected"] = max(0, int(injected))
        self.tools["schema_chars"] = max(0, int(chars))
        self.tools["schema_tokens_est"] = max(0, int(tokens_est))

    def record_not_injected(self, name: str, reason: str) -> None:
        self.tools["not_injected_total"] = int(self.tools["not_injected_total"]) + 1
        limit = _max_uninjected()
        entries = self.tools["not_injected"]
        if len(entries) < limit:
            entries.append({"tool": str(name)[:200], "reason": str(reason)[:64]})

    def record_connector_start(self, duration_ms: float, *, success: bool = True) -> None:
        self.connectors["starts"] = int(self.connectors["starts"]) + 1
        self.connectors["start_duration_ms"] = _ms(
            float(self.connectors["start_duration_ms"]) + max(0.0, float(duration_ms))
        )
        if not success:
            self.connectors["start_failures"] = int(self.connectors["start_failures"]) + 1

    def record_connector_resident(self, count: int) -> None:
        self.connectors["resident_count"] = max(
            int(self.connectors.get("resident_count") or 0), max(0, int(count))
        )

    def record_tool_call(self, *, failed: bool = False) -> None:
        self.inc("tool_calls")
        if failed:
            self.inc("tool_call_failures")

    # ------------------------------------------------------------ 规划器
    def record_planning_triggered(self) -> None:
        self.planning["triggered"] = True

    def record_planning_model_call(self) -> None:
        self.planning["model_calls"] = int(self.planning["model_calls"]) + 1

    def record_usage(self, usage: Any) -> None:
        prompt_tokens, output_tokens = _usage_tokens(usage)
        if prompt_tokens or output_tokens:
            self.model["prompt_tokens"] = int(self.model["prompt_tokens"]) + prompt_tokens
            self.model["output_tokens"] = int(self.model["output_tokens"]) + output_tokens
            self.inc("prompt_tokens", prompt_tokens)
            self.inc("output_tokens", output_tokens)

    def record_planning_outcome(self, kind: str) -> None:
        if kind in ("success", "timeout", "degraded", "skipped", "declined"):
            self.planning[kind] = int(self.planning.get(kind) or 0) + 1

    # ------------------------------------------------------------ 模型
    def begin_model_call(self) -> None:
        self.model["calls"] = int(self.model["calls"]) + 1
        self._model_call_active = True
        self._model_request_sent_mono = None
        self._model_delta_recorded = False

    def mark_model_request_sent(self) -> None:
        if self._model_call_active:
            self._model_request_sent_mono = mono_now_ms()

    def mark_model_first_delta(self, kind: str = "content") -> None:
        if (
            not self._model_call_active
            or self._model_delta_recorded
            or self._model_request_sent_mono is None
        ):
            return
        delta_ms = _ms(mono_now_ms() - self._model_request_sent_mono)
        self._model_delta_recorded = True
        if self.model["first_delta_ms"] is None:
            self.model["first_delta_ms"] = delta_ms
            self.model["first_delta_kind"] = str(kind or "content")
        samples = self.model["first_delta_samples_ms"]
        if len(samples) < MAX_FIRST_DELTA_SAMPLES:
            samples.append(delta_ms)

    def end_model_call(
        self, duration_ms: float, *, usage: Any = None, kind: str = "main"
    ) -> None:
        self.add_timing("model_request_duration", duration_ms)
        prompt_tokens, output_tokens = _usage_tokens(usage)
        if prompt_tokens or output_tokens:
            self.model["prompt_tokens"] = int(self.model["prompt_tokens"]) + prompt_tokens
            self.model["output_tokens"] = int(self.model["output_tokens"]) + output_tokens
            self.inc("prompt_tokens", prompt_tokens)
            self.inc("output_tokens", output_tokens)
        if kind == "main":
            self._model_call_active = False
            self._model_request_sent_mono = None

    # ------------------------------------------------------------ 可见首字
    def mark_message_in(self) -> None:
        self._message_in_mono = mono_now_ms()

    def mark_visible_delta(self) -> None:
        now_mono = mono_now_ms()
        self._visible_delta_count += 1
        if self._first_visible_mono is None:
            self._first_visible_mono = now_mono
            self.timings["user_visible_ttft"] = _ms(
                wall_now_ms() - self.request_received_ms
            )
            self.anchors["first_visible_delta_kind"] = "model_delta"
        self._last_visible_mono = now_mono

    def mark_visible_message_fallback(self) -> None:
        if self._first_visible_mono is not None:
            return
        self.anchors["user_visible_ttft_fallback"] = True
        self.anchors["first_visible_delta_kind"] = "model_message"
        self.timings["user_visible_ttft"] = _ms(
            wall_now_ms() - self.request_received_ms
        )
        now_mono = mono_now_ms()
        self._first_visible_mono = now_mono
        self._last_visible_mono = now_mono

    def set_trace(self, trace_id: str | None) -> None:
        self.anchors["trace_id"] = str(trace_id or "")

    # ------------------------------------------------------------ 汇总
    def snapshot(self, *, outcome: str = "completed") -> dict[str, Any]:
        timings = {key: _ms(value) for key, value in self.timings.items()}
        if self._message_in_mono is not None:
            timings["runtime_prepare_duration"] = _ms(
                self._message_in_mono - self.started_mono_ms
            )
        if self._first_visible_mono is not None:
            last = self._last_visible_mono if self._last_visible_mono is not None else self._first_visible_mono
            timings["generation_duration"] = _ms(last - self._first_visible_mono)
        # 固定输出全部阶段键，未发生的阶段为 0，便于报告统一消费
        for key in (
            "auth_duration",
            "session_load_duration",
            "runtime_prepare_duration",
            "tool_discovery_duration",
            "tool_schema_duration",
            "tool_injection_duration",
            "planning_duration",
            "prompt_build_duration",
            "model_request_duration",
            "generation_duration",
            "persistence_duration",
        ):
            timings.setdefault(key, 0.0)
        timings["execution_duration"] = _ms(mono_now_ms() - self.started_mono_ms)
        if self.model.get("first_delta_ms") is not None:
            timings["first_model_delta"] = _ms(float(self.model["first_delta_ms"]))
        timings["total_latency"] = _ms(wall_now_ms() - self.request_received_ms)
        timings["request_to_executor_start"] = _ms(
            self.started_wall_ms - self.request_received_ms
        )
        return {
            "schema_version": SCHEMA_VERSION,
            "outcome": str(outcome or ""),
            "run_id": self.run_id,
            "session_id": self.session_id,
            "employee_id": self.employee_id,
            "tenant_id": self.tenant_id,
            "timings_ms": timings,
            "counters": dict(self.counters),
            "tools": {
                **self.tools,
                "not_injected": list(self.tools.get("not_injected") or []),
            },
            "planning": dict(self.planning),
            "model": {
                **self.model,
                "first_delta_samples_ms": list(
                    self.model.get("first_delta_samples_ms") or []
                ),
            },
            "db": dict(self.db),
            "connectors": dict(self.connectors),
            "anchors": {
                **self.anchors,
                "request_received_ms": round(self.request_received_ms, 3),
                "visible_delta_count": self._visible_delta_count,
            },
        }

    def finalize(
        self, *, outcome: str = "completed", extra: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        summary = self.snapshot(outcome=outcome)
        if extra:
            summary.update(extra)
        if log_enabled():
            try:
                logger.info(
                    "cq.perf.run %s",
                    json.dumps(summary, ensure_ascii=False, separators=(",", ":")),
                )
            except Exception:  # noqa: BLE001 - 日志失败不影响业务
                pass
        return summary


_CURRENT_METRICS: contextvars.ContextVar[RunMetrics | None] = contextvars.ContextVar(
    "cq_current_run_metrics", default=None
)


def current_metrics() -> RunMetrics | None:
    return _CURRENT_METRICS.get()


def set_current_metrics(metrics: RunMetrics | None):
    return _CURRENT_METRICS.set(metrics)


def reset_current_metrics(token: Any) -> None:
    _CURRENT_METRICS.reset(token)


# ---------------------------------------------------------------- 模块级安全埋点
def metrics_inc(name: str, delta: int | float = 1) -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.inc(name, delta)


def metrics_add_timing(name: str, duration_ms: float | None) -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.add_timing(name, duration_ms)


def metrics_mark_message_in() -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.mark_message_in()


def metrics_mark_visible_delta() -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.mark_visible_delta()


def metrics_mark_visible_message_fallback() -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.mark_visible_message_fallback()


def metrics_mark_model_request_sent() -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.mark_model_request_sent()


def metrics_mark_model_first_delta(kind: str = "content") -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.mark_model_first_delta(kind)


def record_db_operation(kind: str, duration_ms: float) -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.record_db_operation(kind, duration_ms)


def record_db_transaction() -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.record_db_transaction()


def record_db_duration(duration_ms: float) -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.record_db_duration(duration_ms)


def record_tool_schema_fetch(duration_ms: float) -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.record_schema_fetch(duration_ms)


def record_not_injected(name: str, reason: str) -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.record_not_injected(name, reason)


def record_connector_start(duration_ms: float, *, success: bool = True) -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.record_connector_start(duration_ms, success=success)


def record_connector_resident(count: int) -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.record_connector_resident(count)


def record_tool_call(*, failed: bool = False) -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.record_tool_call(failed=failed)


def record_planning_triggered() -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.record_planning_triggered()


def record_planning_model_call() -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.record_planning_model_call()


def record_planning_outcome(kind: str) -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.record_planning_outcome(kind)


def record_usage(usage: Any) -> None:
    metrics = _CURRENT_METRICS.get()
    if metrics is not None:
        metrics.record_usage(usage)
