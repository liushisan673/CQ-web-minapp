/**
 * SSE 客户端骨架（M0）：wx.request enableChunked + 分帧解析 + 中止 + 重连骨架。
 * 依据 M0 文档：仅做基础能力，M1 接入对话链路时再填充业务状态机。
 */
import { ENV_CONFIG } from '../config/env';
import { getStoredAccessToken } from './request';

export interface SSEEvent {
  id?: string;
  event: string;
  data: string;
}

export interface SSEParser {
  feed(chunk: string): void;
  reset(): void;
}

function parseBlock(block: string): SSEEvent | null {
  if (!block) {
    return null;
  }
  let id: string | undefined;
  let event = 'message';
  const dataLines: string[] = [];
  block.split('\n').forEach((line) => {
    if (!line || line.startsWith(':')) {
      return;
    }
    const colonIndex = line.indexOf(':');
    const field = colonIndex === -1 ? line : line.slice(0, colonIndex);
    let value = colonIndex === -1 ? '' : line.slice(colonIndex + 1);
    if (value.startsWith(' ')) {
      value = value.slice(1);
    }
    if (field === 'data') {
      dataLines.push(value);
    } else if (field === 'event') {
      event = value || 'message';
    } else if (field === 'id') {
      id = value;
    }
  });
  if (dataLines.length === 0 && event === 'message') {
    return null;
  }
  return {
    id,
    event,
    data: dataLines.join('\n'),
  };
}

export function createSSEParser(onEvent: (event: SSEEvent) => void): SSEParser {
  let buffer = '';
  return {
    feed(chunk: string) {
      buffer += chunk.replace(/\r\n/g, '\n');
      let index = buffer.indexOf('\n\n');
      while (index >= 0) {
        const block = buffer.slice(0, index);
        buffer = buffer.slice(index + 2);
        const parsed = parseBlock(block);
        if (parsed) {
          onEvent(parsed);
        }
        index = buffer.indexOf('\n\n');
      }
    },
    reset() {
      buffer = '';
    },
  };
}

/** 不依赖 TextDecoder 的 UTF-8 解码（兼容小程序各基础库） */
export function decodeUtf8(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let result = '';
  let i = 0;
  while (i < bytes.length) {
    const byte1 = bytes[i++];
    if (byte1 < 0x80) {
      result += String.fromCharCode(byte1);
    } else if (byte1 >= 0xc0 && byte1 < 0xe0 && i < bytes.length) {
      const byte2 = bytes[i++];
      result += String.fromCharCode(((byte1 & 0x1f) << 6) | (byte2 & 0x3f));
    } else if (byte1 >= 0xe0 && byte1 < 0xf0 && i + 1 < bytes.length) {
      const byte2 = bytes[i++];
      const byte3 = bytes[i++];
      result += String.fromCharCode(((byte1 & 0x0f) << 12) | ((byte2 & 0x3f) << 6) | (byte3 & 0x3f));
    } else if (byte1 >= 0xf0 && byte1 < 0xf8 && i + 2 < bytes.length) {
      const byte2 = bytes[i++];
      const byte3 = bytes[i++];
      const byte4 = bytes[i++];
      let codePoint = ((byte1 & 0x07) << 18) | ((byte2 & 0x3f) << 12) | ((byte3 & 0x3f) << 6) | (byte4 & 0x3f);
      codePoint -= 0x10000;
      result += String.fromCharCode(0xd800 + (codePoint >> 10), 0xdc00 + (codePoint & 0x3ff));
    } else {
      result += '\ufffd';
    }
  }
  return result;
}

export interface SSEStreamOptions {
  lastEventId?: string;
  headers?: Record<string, string>;
  withAuth?: boolean;
  autoReconnect?: boolean;
  onEvent: (type: string, payload: unknown, id?: string) => void;
  onError?: (error: Error) => void;
  onClose?: () => void;
}

const TERMINAL_EVENTS = new Set(['completed', 'failed', 'cancelled']);

export function streamSSE(path: string, options: SSEStreamOptions): { abort: () => void } {
  const baseUrl = ENV_CONFIG.apiBaseUrl;
  const url = `${baseUrl.replace(/\/$/, '')}${path.startsWith('/') ? path : `/${path}`}`;
  let aborted = false;
  let terminalReceived = false;
  let attempt = 0;
  let lastEventId = options.lastEventId;
  let currentTask: WechatMiniprogram.RequestTask | null = null;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;

  const connect = () => {
    if (aborted) {
      return;
    }
    if (!baseUrl) {
      options.onError?.(new Error('当前环境未配置接口地址'));
      options.onClose?.();
      return;
    }
    const header: Record<string, string> = {
      Accept: 'text/event-stream',
      ...(options.headers || {}),
    };
    if (options.withAuth !== false) {
      const token = getStoredAccessToken();
      if (token) {
        header.Authorization = `Bearer ${token}`;
      }
    }
    if (lastEventId) {
      header['Last-Event-ID'] = lastEventId;
    }

    let ended = false;
    const finish = (error?: Error) => {
      if (ended) {
        return;
      }
      ended = true;
      if (aborted) {
        options.onClose?.();
        return;
      }
      if (error) {
        options.onError?.(error);
      }
      const shouldRetry =
        !terminalReceived && options.autoReconnect !== false && attempt < ENV_CONFIG.sseRetryMax;
      if (shouldRetry) {
        attempt += 1;
        const delay = ENV_CONFIG.sseRetryBaseDelayMs * Math.pow(2, attempt - 1);
        retryTimer = setTimeout(connect, delay);
        return;
      }
      options.onClose?.();
    };

    const parser = createSSEParser((event) => {
      if (event.id) {
        lastEventId = event.id;
      }
      if (TERMINAL_EVENTS.has(event.event)) {
        terminalReceived = true;
      }
      let payload: unknown = event.data;
      if (event.data) {
        try {
          payload = JSON.parse(event.data);
        } catch (error) {
          payload = event.data;
        }
      }
      options.onEvent(event.event, payload, event.id);
    });

    currentTask = wx.request({
      url,
      method: 'GET',
      header,
      timeout: ENV_CONFIG.sseTimeoutMs,
      enableChunked: true,
      success: (res) => {
        if ((res.statusCode || 0) >= 400) {
          finish(new Error(`流式连接失败（${res.statusCode}）`));
          return;
        }
        finish();
      },
      fail: (err) => {
        finish(new Error((err && err.errMsg) || '流式连接中断'));
      },
    });

    try {
      currentTask.onChunkReceived((res) => {
        if (aborted) {
          return;
        }
        parser.feed(decodeUtf8(res.data));
      });
    } catch (error) {
      finish(new Error('当前基础库不支持流式分片接收'));
    }
  };

  connect();

  return {
    abort() {
      aborted = true;
      if (retryTimer) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }
      if (currentTask) {
        try {
          currentTask.abort();
        } catch (error) {
          // 忽略取消异常
        }
      }
    },
  };
}
