"""G4 运行可观测：trace/span 落库、OTel 导出与 Prometheus 指标。"""

from cangqing_product.runtime.observability.metrics import (
    RunMetrics,
    current_metrics,
    metrics_enabled,
    reset_current_metrics,
    set_current_metrics,
)
from cangqing_product.runtime.observability.trace import (
    TraceRecorder,
    current_trace_id,
    record_current_span,
    reset_current_trace,
    set_current_trace,
)

__all__ = [
    "RunMetrics",
    "TraceRecorder",
    "current_metrics",
    "current_trace_id",
    "metrics_enabled",
    "record_current_span",
    "reset_current_metrics",
    "reset_current_trace",
    "set_current_metrics",
    "set_current_trace",
]
