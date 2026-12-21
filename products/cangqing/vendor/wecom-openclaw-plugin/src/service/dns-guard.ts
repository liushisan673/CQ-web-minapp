import { lookup } from "node:dns/promises";
import { isIP } from "node:net";
import { ServiceError } from "./errors.js";

/**
 * 订阅投递目标的 DNS 防护。
 *
 * 创建订阅时只校验了字面地址；DNS 记录可能在之后被换成内网/云元数据 IP（DNS rebinding）。
 * 投递前重新解析并拒绝私有地址，缩小「校验通过后地址被篡改」的窗口。
 * 本地调试由 WECOM_ALLOW_INSECURE_SUBSCRIPTIONS 显式放行。
 */

const PRIVATE_IPV4_RANGES: Array<[number, number]> = [
  [0x00000000, 0x00ffffff], // 0.0.0.0/8
  [0x0a000000, 0x0affffff], // 10.0.0.0/8
  [0x7f000000, 0x7fffffff], // 127.0.0.0/8
  [0xa9fe0000, 0xa9feffff], // 169.254.0.0/16
  [0xac100000, 0xac1fffff], // 172.16.0.0/12
  [0xc0a80000, 0xc0a8ffff], // 192.168.0.0/16
  [0x64400000, 0x647fffff], // 100.64.0.0/10
  [0xc6120000, 0xc613ffff], // 198.18.0.0/15
];

function ipv4ToInt(address: string): number {
  const parts = address.split(".").map((item) => Number(item));
  return (((parts[0]! * 256 + parts[1]!) * 256 + parts[2]!) * 256 + parts[3]!) >>> 0;
}

export function isPrivateAddress(address: string): boolean {
  const host = address.toLowerCase().replace(/^\[|\]$/g, "");
  const mapped = /^::ffff:(\d+\.\d+\.\d+\.\d+)$/.exec(host);
  if (mapped) return isPrivateAddress(mapped[1]!);
  const version = isIP(host);
  if (version === 4) {
    const value = ipv4ToInt(host);
    return PRIVATE_IPV4_RANGES.some(([start, end]) => value >= start && value <= end);
  }
  if (version === 6) {
    return (
      host === "::" ||
      host === "::1" ||
      host.startsWith("fc") ||
      host.startsWith("fd") ||
      host.startsWith("fe80")
    );
  }
  return host === "localhost" || host.endsWith(".local");
}

export type DnsGuardOptions = {
  allowInsecure?: boolean;
  /** 便于测试注入；默认 node:dns/promises.lookup */
  resolver?: (hostname: string) => Promise<string[]>;
};

export async function assertPublicDeliveryTarget(
  rawUrl: string,
  options: DnsGuardOptions = {},
): Promise<void> {
  if (options.allowInsecure) return;
  let url: URL;
  try {
    url = new URL(rawUrl);
  } catch {
    throw new ServiceError("INVALID_REQUEST", "订阅地址不是合法 URL");
  }
  const hostname = url.hostname.replace(/^\[|\]$/g, "");
  if (isIP(hostname)) {
    if (isPrivateAddress(hostname)) {
      throw new ServiceError("INVALID_REQUEST", "订阅地址指向内网或云元数据地址，拒绝投递");
    }
    return;
  }
  const resolve =
    options.resolver ??
    (async (host: string) => {
      const addresses = await lookup(host, { all: true, verbatim: true });
      return addresses.map((item) => item.address);
    });
  let addresses: string[];
  try {
    addresses = await resolve(hostname);
  } catch (err) {
    throw new ServiceError(
      "WECOM_API_ERROR",
      `订阅地址解析失败：${err instanceof Error ? err.message : String(err)}`,
    );
  }
  if (addresses.length === 0) {
    throw new ServiceError("WECOM_API_ERROR", "订阅地址解析结果为空");
  }
  const blocked = addresses.find((address) => isPrivateAddress(address));
  if (blocked) {
    throw new ServiceError("INVALID_REQUEST", "订阅地址解析到内网地址，拒绝投递（疑似 DNS rebinding）");
  }
}
