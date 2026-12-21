/**
 * 智能机器人（aibot）入站媒体下载与解密。
 *
 * Bot 消息（image/file/video）附带的媒体 URL 返回的是 AES-256-CBC 加密内容：
 * 密钥由 WECOM_BOT_ENCODING_AES_KEY（43 位 base64）解码得到，IV 取密钥前 16 字节，
 * PKCS#7 按 32 字节块填充（与消息体一致的企微扩展块大小）。
 * 解密复用 @wecom/aibot-node-sdk 的 decryptFile。
 */
import { request } from "undici";
import { fileTypeFromBuffer } from "file-type";
import { decryptFile } from "@wecom/aibot-node-sdk";

export type BotMediaResult = {
  buffer: Buffer;
  /** 解密后从内容检测到的 MIME；检测失败时退回下载响应头（归一化） */
  contentType?: string;
  /** 来源：下载响应 Content-Disposition 解析出的文件名 */
  fileName?: string;
  /** 下载 URL（Bot 媒体 URL 为企微临时地址，落盘后建议以本地 /v1/media/{id} 替代） */
  sourceUrl?: string;
};

export type BotMediaFetchParams = { timeoutMs: number; maxBytes: number };

export type BotMediaFetchResponse = {
  status: number;
  buffer: Buffer;
  contentType?: string;
  contentDisposition?: string;
  url: string;
};

export type BotMediaFetcher = (
  url: string,
  params: BotMediaFetchParams,
) => Promise<BotMediaFetchResponse>;

export const BOT_MEDIA_TIMEOUT_MS = 15_000;

/** 默认下载上限，可被 config.mediaMaxBytes 覆盖 */
export const BOT_MEDIA_MAX_BYTES = 20 * 1024 * 1024;

function headerOf(value: string | string[] | undefined): string | undefined {
  const raw = (Array.isArray(value) ? value[0] : value ?? "").trim();
  return raw || undefined;
}

/** 归一化 MIME（去掉参数部分） */
function normalizeMime(contentType?: string): string | undefined {
  const raw = String(contentType ?? "").trim();
  if (!raw) return undefined;
  return raw.split(";")[0]?.trim().toLowerCase() || undefined;
}

/** 从 Content-Disposition 提取文件名（优先 filename*，RFC 5987） */
function extractFilenameFromContentDisposition(disposition?: string): string | undefined {
  const raw = String(disposition ?? "").trim();
  if (!raw) return undefined;

  const star = raw.match(/filename\*\s*=\s*([^;]+)/i);
  if (star?.[1]) {
    const value = star[1].trim().replace(/^UTF-8''/i, "").replace(/^"(.*)"$/, "$1");
    try {
      const decoded = decodeURIComponent(value);
      if (decoded.trim()) return decoded.trim();
    } catch {
      /* ignore */
    }
    if (value.trim()) return value.trim();
  }

  const plain = raw.match(/filename\s*=\s*([^;]+)/i);
  if (plain?.[1]) {
    const value = plain[1].trim().replace(/^"(.*)"$/, "$1").trim();
    if (value) return value;
  }
  return undefined;
}

/** 聚合响应体，超过 maxBytes 立即失败，避免大文件占用内存 */
export async function aggregateBody(
  body: AsyncIterable<Uint8Array>,
  maxBytes: number,
): Promise<Buffer> {
  const chunks: Buffer[] = [];
  let total = 0;
  for await (const chunk of body) {
    total += chunk.byteLength;
    if (total > maxBytes) {
      throw new Error(`bot media exceeds ${maxBytes} bytes`);
    }
    chunks.push(Buffer.from(chunk));
  }
  return Buffer.concat(chunks);
}

/** 默认 fetcher：undici request + 手动跟随重定向（最多 3 次）+ 超时 + 大小上限 */
export const defaultBotMediaFetcher: BotMediaFetcher = async (url, { timeoutMs, maxBytes }) => {
  let current = url;
  for (let redirects = 0; ; redirects++) {
    const res = await request(current, {
      headersTimeout: timeoutMs,
      bodyTimeout: timeoutMs,
    });
    const location = headerOf(res.headers.location);
    if (
      res.statusCode >= 300 &&
      res.statusCode <= 399 &&
      location &&
      redirects < 3
    ) {
      // 必须消费掉响应体才能复用连接
      await aggregateBody(res.body, maxBytes);
      current = new URL(location, current).toString();
      continue;
    }
    return {
      status: res.statusCode,
      buffer: await aggregateBody(res.body, maxBytes),
      contentType: headerOf(res.headers["content-type"]),
      contentDisposition: headerOf(res.headers["content-disposition"]),
      url: current,
    };
  }
};

/** 解密 Bot 媒体内容并从内容检测 MIME */
export async function decryptBotMedia(
  encrypted: Buffer,
  encodingAESKey: string,
): Promise<{ buffer: Buffer; contentType?: string }> {
  if (!encrypted || encrypted.length === 0) {
    throw new Error("bot media is empty");
  }
  let buffer: Buffer;
  try {
    buffer = decryptFile(encrypted, encodingAESKey.trim());
  } catch (err) {
    throw new Error(`bot media decrypt failed: ${err instanceof Error ? err.message : String(err)}`);
  }
  if (buffer.length === 0) {
    throw new Error("bot media decrypt failed: empty content");
  }
  let contentType: string | undefined;
  try {
    const detected = await fileTypeFromBuffer(buffer);
    contentType = detected?.mime;
  } catch {
    /* 检测失败不阻塞，退回响应头 */
  }
  return { buffer, contentType };
}

/** 下载并解密 Bot 入站媒体 */
export async function downloadAndDecryptBotMedia(
  url: string,
  encodingAESKey: string,
  opts?: { maxBytes?: number; timeoutMs?: number; fetcher?: BotMediaFetcher },
): Promise<BotMediaResult> {
  const fetcher = opts?.fetcher ?? defaultBotMediaFetcher;
  const response = await fetcher(url, {
    timeoutMs: opts?.timeoutMs ?? BOT_MEDIA_TIMEOUT_MS,
    maxBytes: opts?.maxBytes ?? BOT_MEDIA_MAX_BYTES,
  });
  if (response.status < 200 || response.status >= 300) {
    throw new Error(`bot media download failed: HTTP ${response.status}`);
  }
  const { buffer, contentType: detected } = await decryptBotMedia(response.buffer, encodingAESKey);
  return {
    buffer,
    contentType: detected ?? normalizeMime(response.contentType),
    fileName: extractFilenameFromContentDisposition(response.contentDisposition),
    sourceUrl: response.url || url,
  };
}
