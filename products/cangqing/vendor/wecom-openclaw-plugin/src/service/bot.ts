import { ServiceError } from "./errors.js";

/**
 * 智能机器人（aibot）能力契约。
 *
 * 与智能表格/文档/客服同一原则：真实实现通过 ToolDeps.bot 注入，未注入时显式失败。
 * 主动发送走企微智能机器人 WebSocket 通道（aibot_send_msg，由 bot-ws.ts 封装 SDK）；
 * 入站走 HTTP JSON 回调（bot-inbound.ts）。
 */

export type BotSendInput = {
  /** 单聊为企微 userid，群聊为 chatid */
  chatId: string;
  /** 会话类型：single 单聊 / group 群聊 */
  chatType: "single" | "group";
  /** 消息内容（文本或 markdown 源码）；发送卡片时可省略 */
  content: string;
  /** 是否使用 markdown 消息类型，默认 true（与插件层 Bot 出站一致） */
  markdown?: boolean;
  /** 模板卡片内容（msgtype=template_card）；提供时忽略 content/markdown，整卡发送不分片 */
  card?: Record<string, unknown>;
};

export type BotSendResult = {
  /** 服务端返回的请求 ID（用于排查），可能为空 */
  reqId?: string;
};

/** 智能机器人媒体类型，与 SDK 的 WeComMediaType 一致 */
export type BotMediaType = "image" | "voice" | "video" | "file";

/**
 * 主动发送媒体。
 *
 * aibot 的媒体消息必须使用机器人通道自己上传得到的临时 media_id，
 * 因此这里直接传本地文件内容，由 WS 客户端先 uploadMedia 再 sendMediaMessage。
 */
export type BotSendMediaInput = {
  chatId: string;
  chatType: "single" | "group";
  mediaType: BotMediaType;
  /** 文件内容（调用方已完成 base64 解码与大小校验） */
  buffer: Buffer;
  /** 文件名，用于 aibot 上传与视频展示 */
  fileName: string;
  /** 视频标题，仅 mediaType=video 生效（≤128 字节，超出由企微截断） */
  title?: string;
  /** 视频描述，仅 mediaType=video 生效（≤512 字节，超出由企微截断） */
  description?: string;
};

export type BotCardUpdateInput = {
  /** 卡片回调事件的 req_id（来自 WS 事件帧）；企微要求事件后 5 秒内响应 */
  reqId: string;
  /** 更新后的完整卡片内容，task_id 需与回调一致 */
  card: Record<string, unknown>;
  /** 需要替换卡片的用户列表；省略则替换所有用户 */
  userIds?: string[];
};

export interface BotClient {
  /** 连接是否就绪（WS 实现）；不可用实现恒为 false */
  readonly connected: boolean;
  sendMessage(input: BotSendInput): Promise<BotSendResult>;
  /** 先上传临时素材再发送媒体消息（WS 通道，aibot_send_msg） */
  sendMedia(input: BotSendMediaInput): Promise<BotSendResult>;
  /** 更新已发送的模板卡片（WS 通道，response_type=update_template_card） */
  updateTemplateCard(input: BotCardUpdateInput): Promise<void>;
}

/** 默认实现：明确失败，不猜测智能机器人接口 */
export class UnavailableBotClient implements BotClient {
  get connected(): boolean {
    return false;
  }

  async sendMessage(): Promise<BotSendResult> {
    throw unavailable();
  }

  async sendMedia(): Promise<BotSendResult> {
    throw unavailable();
  }

  async updateTemplateCard(): Promise<void> {
    throw unavailable();
  }
}

export function createUnavailableBotClient(): BotClient {
  return new UnavailableBotClient();
}

function unavailable(): ServiceError {
  return new ServiceError(
    "BOT_UNAVAILABLE",
    "智能机器人能力未启用；配置 WECOM_BOT_ID 与 WECOM_BOT_SECRET 后由服务注入 WS 客户端",
  );
}
