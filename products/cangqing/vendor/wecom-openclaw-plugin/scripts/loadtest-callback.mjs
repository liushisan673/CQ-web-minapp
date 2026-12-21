#!/usr/bin/env node
/**
 * 回调压测脚本（P95 < 1 秒验收用）。
 *
 * 用 WECOM_CALLBACK_TOKEN / WECOM_ENCODING_AES_KEY 构造合法签名与密文，
 * 以并发方式向 /wecom/callback 发送唯一 MsgId 的文本消息，统计延迟分位与失败数。
 *
 * 用法：
 *   WECOM_CALLBACK_TOKEN=xxx WECOM_ENCODING_AES_KEY=xxx WECOM_CORP_ID=wwxxx \
 *     node scripts/loadtest-callback.mjs
 *
 * 可选环境变量：
 *   TARGET_URL        默认 http://127.0.0.1:3000/wecom/callback
 *   LOADTEST_TOTAL    总请求数，默认 200
 *   LOADTEST_CONCURRENCY 并发数，默认 10
 *   LOADTEST_FROM_USER 发送者 userid（需已绑定或策略放行），默认 loadtest_user
 *   LOADTEST_TIMEOUT_MS 单请求超时，默认 5000
 *
 * 退出码：P95 >= 1000ms 或存在失败请求时为 1。
 */

import crypto from "node:crypto";
import { WecomCrypto } from "@wecom/aibot-node-sdk";

const TOKEN = process.env.WECOM_CALLBACK_TOKEN ?? "";
const AES_KEY = process.env.WECOM_ENCODING_AES_KEY ?? "";
const CORP_ID = process.env.WECOM_CORP_ID ?? "ww_loadtest";
const TARGET_URL = process.env.TARGET_URL ?? "http://127.0.0.1:3000/wecom/callback";
const TOTAL = Number(process.env.LOADTEST_TOTAL ?? 200);
const CONCURRENCY = Math.max(1, Number(process.env.LOADTEST_CONCURRENCY ?? 10));
const FROM_USER = process.env.LOADTEST_FROM_USER ?? "loadtest_user";
const TIMEOUT_MS = Number(process.env.LOADTEST_TIMEOUT_MS ?? 5000);
const P95_BUDGET_MS = 1000;

if (!TOKEN || !AES_KEY) {
  console.error("缺少 WECOM_CALLBACK_TOKEN 或 WECOM_ENCODING_AES_KEY");
  process.exit(2);
}

const wecom = new WecomCrypto(TOKEN, AES_KEY, CORP_ID);

function buildPayload(seq) {
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = crypto.randomUUID().replace(/-/g, "").slice(0, 16);
  const msgId = `lt_${timestamp}_${seq}_${crypto.randomUUID().slice(0, 8)}`;
  const plain = [
    "<xml>",
    `<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>`,
    `<FromUserName><![CDATA[${FROM_USER}]]></FromUserName>`,
    `<CreateTime>${timestamp}</CreateTime>`,
    "<MsgType><![CDATA[text]]></MsgType>",
    "<Content><![CDATA[loadtest]]></Content>",
    `<MsgId>${msgId}</MsgId>`,
    "<AgentID>1000002</AgentID>",
    "</xml>",
  ].join("");
  const { encrypt, signature } = wecom.encrypt(plain, timestamp, nonce);
  const body = `<xml><ToUserName><![CDATA[${CORP_ID}]]></ToUserName><Encrypt><![CDATA[${encrypt}]]></Encrypt><AgentID>1000002</AgentID></xml>`;
  const url = `${TARGET_URL}?msg_signature=${signature}&timestamp=${timestamp}&nonce=${nonce}`;
  return { url, body, msgId };
}

function percentile(sorted, p) {
  if (sorted.length === 0) return 0;
  const index = Math.min(sorted.length - 1, Math.ceil((p / 100) * sorted.length) - 1);
  return sorted[Math.max(0, index)];
}

async function main() {
  const latencies = [];
  const failures = [];
  const statuses = new Map();
  let seq = 0;
  const startedAt = Date.now();

  async function worker() {
    while (true) {
      const current = seq++;
      if (current >= TOTAL) return;
      const { url, body, msgId } = buildPayload(current);
      const begin = performance.now();
      try {
        const response = await fetch(url, {
          method: "POST",
          headers: { "content-type": "text/xml" },
          body,
          signal: AbortSignal.timeout(TIMEOUT_MS),
        });
        latencies.push(performance.now() - begin);
        statuses.set(response.status, (statuses.get(response.status) ?? 0) + 1);
        if (response.status !== 200) {
          failures.push({ msgId, status: response.status });
        }
        await response.arrayBuffer().catch(() => undefined);
      } catch (err) {
        latencies.push(performance.now() - begin);
        failures.push({ msgId, error: err instanceof Error ? err.message : String(err) });
      }
    }
  }

  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, TOTAL) }, () => worker()));

  const elapsedMs = Date.now() - startedAt;
  const sorted = latencies.slice().sort((a, b) => a - b);
  const summary = {
    total: TOTAL,
    concurrency: CONCURRENCY,
    elapsed_ms: elapsedMs,
    throughput_rps: Number((TOTAL / (elapsedMs / 1000)).toFixed(1)),
    p50_ms: Number(percentile(sorted, 50).toFixed(1)),
    p95_ms: Number(percentile(sorted, 95).toFixed(1)),
    p99_ms: Number(percentile(sorted, 99).toFixed(1)),
    max_ms: Number((sorted[sorted.length - 1] ?? 0).toFixed(1)),
    statuses: Object.fromEntries(statuses),
    failures: failures.length,
    failure_samples: failures.slice(0, 5),
  };
  console.log(JSON.stringify(summary, null, 2));

  if (failures.length > 0 || summary.p95_ms >= P95_BUDGET_MS) {
    process.exitCode = 1;
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(2);
});
