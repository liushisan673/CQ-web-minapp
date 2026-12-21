import { ServiceError } from "./errors.js";

/**
 * 微信客服（微信客服 API）能力契约。
 *
 * 与智能表格/文档同一原则：真实实现通过 ToolDeps.kf 注入，未注入时显式失败。
 * 客服消息的入站回调（kf_msg_or_event + sync_msg）尚未接入，当前只提供
 * 发消息、查询会话状态与转人工三项对外能力。
 */

export type KfServiceStateValue = 0 | 1 | 2 | 3 | 4;

export type KfState = {
  serviceState: number;
  servicerUserId?: string;
};

export type KfSendResult = {
  msgId?: string;
};

export type KfStateInput = {
  openKfId: string;
  externalUserId: string;
};

export type KfSendTextInput = KfStateInput & {
  text: string;
};

/** 客服发送多媒体：media_id 来自企微临时素材上传（如 `POST /v1/media/upload`） */
export type KfSendMediaInput = KfStateInput & {
  mediaType: KfMediaType;
  mediaId: string;
  /** video 消息可选标题/描述 */
  title?: string;
  description?: string;
};

export type KfTransferInput = KfStateInput & {
  serviceState: KfServiceStateValue;
  servicerUserId?: string;
};

export type KfMediaType = "image" | "voice" | "video" | "file";

export type KfInboundMedia = {
  mediaId: string;
  mediaType: KfMediaType;
  fileName?: string;
};

export type KfInboundMessage = {
  msgId: string;
  openKfId: string;
  externalUserId: string;
  /** 3 = 客户发送；4 = 接待人员；5 = 系统。入站只分发 3 */
  origin: number;
  msgType: string;
  text: string;
  media?: KfInboundMedia;
  sendTime?: number;
};

export type KfMediaDownload = {
  buffer: Buffer;
  contentType?: string;
  filename?: string;
};

/** 客服账号：用于发现 open_kf_id，避免只能从回调里拿 */
export type KfAccount = {
  openKfId: string;
  name?: string;
  avatar?: string;
};

export type KfSyncInput = {
  cursor?: string;
  /** 回调事件里的 Token，10 分钟内有效 */
  token?: string;
  limit?: number;
};

export type KfSyncResult = {
  messages: KfInboundMessage[];
  nextCursor: string;
  hasMore: boolean;
};

export interface KfClient {
  getServiceState(input: KfStateInput): Promise<KfState>;
  sendText(input: KfSendTextInput): Promise<KfSendResult>;
  /** 发送图片/语音/视频/文件（kf/send_msg，msgtype = mediaType） */
  sendMedia(input: KfSendMediaInput): Promise<KfSendResult>;
  transfer(input: KfTransferInput): Promise<KfState>;
  syncMessages(input: KfSyncInput): Promise<KfSyncResult>;
  /** 下载客服入站媒体（图片/语音/视频/文件），用 KF secret 的 access_token */
  downloadMedia(input: { mediaId: string }): Promise<KfMediaDownload>;
  /** 获取客服账号列表（kf/account/list） */
  listAccounts(input?: { offset?: number; limit?: number }): Promise<KfAccount[]>;
  /** 通用调用：按官方 kf/* 路径透传参数（账号/接待/统计/知识库等扩展接口） */
  call(
    path: string,
    body?: Record<string, unknown>,
    method?: "GET" | "POST",
  ): Promise<Record<string, unknown>>;
}

/** 默认实现：明确失败，不猜测客服接口 */
export class UnavailableKfClient implements KfClient {
  async getServiceState(): Promise<KfState> {
    throw unavailable();
  }

  async sendText(): Promise<KfSendResult> {
    throw unavailable();
  }

  async sendMedia(): Promise<KfSendResult> {
    throw unavailable();
  }

  async transfer(): Promise<KfState> {
    throw unavailable();
  }

  async syncMessages(): Promise<KfSyncResult> {
    throw unavailable();
  }

  async downloadMedia(): Promise<KfMediaDownload> {
    throw unavailable();
  }

  async listAccounts(): Promise<KfAccount[]> {
    throw unavailable();
  }

  async call(): Promise<Record<string, unknown>> {
    throw unavailable();
  }
}

export function createUnavailableKfClient(): KfClient {
  return new UnavailableKfClient();
}

function unavailable(): ServiceError {
  return new ServiceError(
    "KF_UNAVAILABLE",
    "微信客服能力未启用；配置 WECOM_KF_SECRET 后由服务注入真实客户端",
  );
}
