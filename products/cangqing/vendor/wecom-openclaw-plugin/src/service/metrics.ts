/**
 * 进程内指标：计数器 + 直方图（保留最近 N 个样本）。
 *
 * 不引入 Prometheus 客户端依赖；多副本时各进程独立统计，聚合交给采集端。
 * 供 GET /v1/status（JSON）与 GET /metrics（Prometheus 文本）使用。
 */

const HISTOGRAM_MAX_SAMPLES = 1000;

/** 告警阈值：可按部署规模再调 */
export const ALERT_THRESHOLDS = {
  inboundPending: 100,
  deliveryDead: 10,
  outboundDead: 10,
  callbackP95Ms: 1000,
} as const;

export type HistogramSnapshot = {
  count: number;
  avg: number;
  p50: number;
  p95: number;
  p99: number;
  max: number;
};

export type Alert = {
  code: string;
  severity: "warning" | "critical";
  message: string;
  value: number;
};

function labelsToKey(name: string, labels?: Record<string, string>): string {
  if (!labels) return name;
  const entries = Object.entries(labels)
    .filter(([, value]) => value !== undefined)
    .sort(([a], [b]) => a.localeCompare(b));
  if (entries.length === 0) return name;
  const rendered = entries
    .map(([key, value]) => `${key}="${String(value).replace(/"/g, '\\"')}"`)
    .join(",");
  return `${name}{${rendered}}`;
}

function percentile(sorted: number[], quantile: number): number {
  if (sorted.length === 0) return 0;
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil(quantile * sorted.length) - 1));
  return sorted[index]!;
}

export class MetricsRegistry {
  private readonly counters = new Map<string, number>();
  private readonly histograms = new Map<string, number[]>();

  inc(name: string, labels?: Record<string, string>, value = 1): void {
    const key = labelsToKey(name, labels);
    this.counters.set(key, (this.counters.get(key) ?? 0) + value);
  }

  counter(name: string, labels?: Record<string, string>): number {
    return this.counters.get(labelsToKey(name, labels)) ?? 0;
  }

  observe(name: string, value: number): void {
    if (!Number.isFinite(value) || value < 0) return;
    const samples = this.histograms.get(name) ?? [];
    samples.push(value);
    if (samples.length > HISTOGRAM_MAX_SAMPLES) samples.shift();
    this.histograms.set(name, samples);
  }

  histogram(name: string): HistogramSnapshot {
    const samples = this.histograms.get(name) ?? [];
    if (samples.length === 0) {
      return { count: 0, avg: 0, p50: 0, p95: 0, p99: 0, max: 0 };
    }
    const sorted = [...samples].sort((a, b) => a - b);
    const sum = sorted.reduce((acc, value) => acc + value, 0);
    return {
      count: sorted.length,
      avg: Number((sum / sorted.length).toFixed(2)),
      p50: percentile(sorted, 0.5),
      p95: percentile(sorted, 0.95),
      p99: percentile(sorted, 0.99),
      max: sorted[sorted.length - 1]!,
    };
  }

  snapshot(): {
    counters: Record<string, number>;
    histograms: Record<string, HistogramSnapshot>;
  } {
    const counters: Record<string, number> = {};
    for (const [key, value] of this.counters) counters[key] = value;
    const histograms: Record<string, HistogramSnapshot> = {};
    for (const name of this.histograms.keys()) histograms[name] = this.histogram(name);
    return { counters, histograms };
  }

  reset(): void {
    this.counters.clear();
    this.histograms.clear();
  }

  /** Prometheus 文本格式，summary 类型用于耗时分布 */
  toPrometheus(): string {
    const lines: string[] = [];
    for (const [key, value] of this.counters) {
      lines.push(`${key} ${value}`);
    }
    for (const name of this.histograms.keys()) {
      const stats = this.histogram(name);
      if (stats.count === 0) continue;
      lines.push(`# TYPE ${name} summary`);
      lines.push(`${name}{quantile="0.5"} ${stats.p50}`);
      lines.push(`${name}{quantile="0.95"} ${stats.p95}`);
      lines.push(`${name}{quantile="0.99"} ${stats.p99}`);
      lines.push(`${name}_count ${stats.count}`);
      lines.push(`${name}_sum ${Number((stats.avg * stats.count).toFixed(2))}`);
    }
    return `${lines.join("\n")}\n`;
  }
}

export const metrics = new MetricsRegistry();

function countOf(stats: Record<string, unknown>, group: string, status: string): number {
  const bucket = stats[group];
  if (!bucket || typeof bucket !== "object") return 0;
  const value = (bucket as Record<string, unknown>)[status];
  return typeof value === "number" ? value : 0;
}

/** 依据当前队列与回调时延给出可操作告警，供 /v1/status 顶层返回 */
export function computeAlerts(
  stats: Record<string, unknown>,
  snapshot: { histograms: Record<string, HistogramSnapshot> } = metrics.snapshot(),
): Alert[] {
  const alerts: Alert[] = [];

  const inboundPending = countOf(stats, "inbound", "PENDING");
  if (inboundPending > ALERT_THRESHOLDS.inboundPending) {
    alerts.push({
      code: "INBOUND_BACKLOG",
      severity: "critical",
      message: `入站积压 ${inboundPending} 条，worker 可能停止或订阅不可达`,
      value: inboundPending,
    });
  }

  const deliveryDead = countOf(stats, "delivery", "DEAD");
  if (deliveryDead > 0) {
    alerts.push({
      code: "DELIVERY_DEAD_LETTER",
      severity: deliveryDead > ALERT_THRESHOLDS.deliveryDead ? "critical" : "warning",
      message: `存在 ${deliveryDead} 条死信投递，可通过 /v1/deliveries 查询并重放`,
      value: deliveryDead,
    });
  }

  const outboundDead = countOf(stats, "outbound", "DEAD");
  if (outboundDead > 0) {
    alerts.push({
      code: "OUTBOUND_DEAD_LETTER",
      severity: outboundDead > ALERT_THRESHOLDS.outboundDead ? "critical" : "warning",
      message: `存在 ${outboundDead} 条出站死信，可通过 /v1/outbound-jobs 查询并重放`,
      value: outboundDead,
    });
  }

  const callbackP95 = snapshot.histograms["wecom_callback_duration_ms"]?.p95 ?? 0;
  if (callbackP95 > ALERT_THRESHOLDS.callbackP95Ms) {
    alerts.push({
      code: "CALLBACK_SLOW",
      severity: "warning",
      message: `回调 P95 ${callbackP95}ms 超过 ${ALERT_THRESHOLDS.callbackP95Ms}ms`,
      value: callbackP95,
    });
  }

  return alerts;
}
