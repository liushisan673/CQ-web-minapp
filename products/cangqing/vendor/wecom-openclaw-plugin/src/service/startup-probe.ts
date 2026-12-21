import type { ServiceConfig } from "./config.js";

/**
 * 启动期自检与订阅地址可达性预检。
 *
 * - runStartupProbe：用企业凭据探测 gettoken + agent/get，用于在启动期发现
 *   凭据错误、可信 IP 未配置等问题；失败只告警，WECOM_STARTUP_PROBE=strict 时抛错。
 * - probeSubscriptionUrl：对订阅目标做 HEAD（失败退 GET）探测，确认地址可达；
 *   任何 HTTP 响应都算可达，网络错误才算失败。仅告警，不阻断订阅创建。
 */

export type StartupProbeStep = { name: string; ok: boolean; detail?: string };

export type StartupProbeResult = {
  ok: boolean;
  steps: StartupProbeStep[];
};

export type SubscriptionProbeResult = {
  reachable: boolean;
  error?: string;
};

const PROBE_TIMEOUT_MS = 5_000;

export function startupProbeEnabled(config: ServiceConfig): boolean {
  return (
    config.enabled &&
    config.startupProbe !== "off" &&
    Boolean(config.corpId && config.appSecret && config.agentId)
  );
}

export async function runStartupProbe(
  config: ServiceConfig,
  fetchImpl: typeof fetch = fetch,
): Promise<StartupProbeResult> {
  const baseUrl = "https://qyapi.weixin.qq.com";
  const steps: StartupProbeStep[] = [];

  let token: string | null = null;
  try {
    const url = `${baseUrl}/cgi-bin/gettoken?corpid=${encodeURIComponent(
      config.corpId,
    )}&corpsecret=${encodeURIComponent(config.appSecret)}`;
    const response = await fetchImpl(url, { signal: AbortSignal.timeout(PROBE_TIMEOUT_MS) });
    const json = (await response.json()) as { errcode?: number; errmsg?: string; access_token?: string };
    if (response.ok && json.errcode === 0 && json.access_token) {
      token = json.access_token;
      steps.push({ name: "gettoken", ok: true });
    } else {
      steps.push({
        name: "gettoken",
        ok: false,
        detail: `HTTP ${response.status} ${json.errcode ?? ""} ${json.errmsg ?? ""}`.trim(),
      });
    }
  } catch (err) {
    steps.push({ name: "gettoken", ok: false, detail: err instanceof Error ? err.message : String(err) });
  }

  if (token) {
    try {
      const url = `${baseUrl}/cgi-bin/agent/get?access_token=${encodeURIComponent(token)}&agentid=${config.agentId}`;
      const response = await fetchImpl(url, { signal: AbortSignal.timeout(PROBE_TIMEOUT_MS) });
      const json = (await response.json()) as { errcode?: number; errmsg?: string };
      if (response.ok && json.errcode === 0) {
        steps.push({ name: "agent_get", ok: true });
      } else {
        steps.push({
          name: "agent_get",
          ok: false,
          detail: `HTTP ${response.status} ${json.errcode ?? ""} ${json.errmsg ?? ""}`.trim(),
        });
      }
    } catch (err) {
      steps.push({
        name: "agent_get",
        ok: false,
        detail: err instanceof Error ? err.message : String(err),
      });
    }
  } else {
    steps.push({ name: "agent_get", ok: false, detail: "skipped: gettoken 失败" });
  }

  return { ok: steps.every((step) => step.ok), steps };
}

export async function probeSubscriptionUrl(
  url: string,
  fetchImpl: typeof fetch = fetch,
  timeoutMs = PROBE_TIMEOUT_MS,
): Promise<SubscriptionProbeResult> {
  for (const method of ["HEAD", "GET"] as const) {
    try {
      const response = await fetchImpl(url, {
        method,
        signal: AbortSignal.timeout(timeoutMs),
        headers: { "user-agent": "wecom-capability-service" },
      });
      // 任何 HTTP 响应都说明地址可达；4xx/5xx 只代表对端状态，不阻断订阅
      await response.arrayBuffer().catch(() => undefined);
      return { reachable: true };
    } catch (err) {
      if (method === "GET") {
        return { reachable: false, error: err instanceof Error ? err.message : String(err) };
      }
    }
  }
  return { reachable: false, error: "unreachable" };
}
