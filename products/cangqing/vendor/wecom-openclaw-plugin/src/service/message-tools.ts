import type { AuthContext } from "./auth.js";
import { ServiceError } from "./errors.js";

/**
 * 消息类聚合 MCP 工具。
 *
 * - `wecom-message`：跨通道消息网关，自建应用与智能机器人都复用；
 * - `app-message`：自建应用专属（卡片、媒体上传/发送、L2 群发）；
 * - `bot-message`：智能机器人专属（文本/卡片、媒体发送）。
 *
 * 实际发送、幂等、会话建档与审计仍由 tools.ts 中的既有内核完成，
 * 这里只做 action 路由与参数校验，避免出现两套发送语义。
 */

type Ctx = { auth: AuthContext };

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
};

export type MessageBridges = {
  send: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  reply: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  sendToUser: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  sendToChat: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  reachabilityCheck: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  sendMedia: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  sendCard: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  uploadMedia: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  push: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  botSend: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  botSendMedia: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
};

type MessageActionSpec = {
  bridge: keyof MessageBridges;
  scope: string;
  required?: string[];
  requiredAny?: string[];
  hint: string;
};

const SHARED_SEND_HINT =
  "conversation_key、text、markdown?、idempotency_key?；服务端按会话记录自动选择应用消息或智能机器人";

const MESSAGE_ACTIONS: Record<string, MessageActionSpec> = {
  send: {
    bridge: "send",
    scope: "message.send",
    required: ["conversation_key", "text"],
    hint: SHARED_SEND_HINT,
  },
  reply: {
    bridge: "reply",
    scope: "message.send",
    required: ["conversation_key", "text"],
    hint:
      "conversation_key、text、channel?(app|wecom_bot)、idempotency_key?；推荐智能体回复已有会话时使用，" +
      "kf 会话自动走微信客服通道",
  },
  send_to_user: {
    bridge: "sendToUser",
    scope: "message.send",
    required: ["user_id", "text"],
    hint:
      "user_id、text、markdown?、channel?(app|wecom_bot)、idempotency_key?、client_message_id?、" +
      "origin?、causation_id?、preflight?、hop?",
  },
  send_to_chat: {
    bridge: "sendToChat",
    scope: "message.send",
    required: ["text"],
    requiredAny: ["chat_id", "group_name"],
    hint:
      "chat_id 或 group_name（至少一个）、text、markdown?、channel?(app|wecom_bot)、idempotency_key?、" +
      "client_message_id?、origin?、causation_id?、preflight?、hop?",
  },
  reachability_check: {
    bridge: "reachabilityCheck",
    scope: "message.send",
    hint:
      "channel?(app|wecom_bot)、user_ids?[]、group_names?[]；发送前批量探测可达性，只读不发送",
  },
};

const APP_MESSAGE_ACTIONS: Record<string, MessageActionSpec> = {
  send_media: {
    bridge: "sendMedia",
    scope: "message.send",
    required: ["conversation_key", "media_id", "media_type"],
    hint: "conversation_key、media_id、media_type(image|voice|video|file)、idempotency_key?",
  },
  send_card: {
    bridge: "sendCard",
    scope: "message.send",
    required: ["conversation_key", "template_card"],
    hint: "conversation_key、template_card{card_type 必填}、idempotency_key?",
  },
  upload_media: {
    bridge: "uploadMedia",
    scope: "media.write",
    required: ["media_type", "file_name", "content_base64"],
    hint: "media_type(image|voice|video|file)、file_name、content_base64；返回 media_id",
  },
  push: {
    bridge: "push",
    scope: "message.push",
    required: ["text", "idempotency_key"],
    hint:
      "text、idempotency_key、users?[]、departments?[]、tags?[]、chat_ids?[]、markdown?；" +
      "L2 高风险，返回 CONFIRMATION_REQUIRED 与 action_id，需管理员确认后发送",
  },
};

const BOT_MESSAGE_ACTIONS: Record<string, MessageActionSpec> = {
  send: {
    bridge: "botSend",
    scope: "message.send",
    required: ["chat_id"],
    requiredAny: ["text", "card"],
    hint:
      "chat_id、text 或 card（至少一个）、chat_type?(single|group)、markdown?、idempotency_key?",
  },
  send_media: {
    bridge: "botSendMedia",
    scope: "message.send",
    required: ["chat_id", "media_type", "file_name", "content_base64"],
    hint:
      "chat_id、media_type(image|voice|video|file)、file_name、content_base64、chat_type?、" +
      "title?、description?、idempotency_key?",
  },
};

export function createMessageCategoryTools(bridges: MessageBridges): ToolDefinition[] {
  return [
    createCategoryTool(bridges, {
      name: "wecom-message",
      intro:
        "企业微信统一消息网关：自建应用与智能机器人共用。按 conversation_key / user_id / chat_id 路由，" +
        "服务端自动选择应用消息、智能机器人或微信客服通道。用 action 选择动作，参数放 payload。",
      actions: MESSAGE_ACTIONS,
    }),
    createCategoryTool(bridges, {
      name: "app-message",
      intro:
        "企业微信自建应用消息：卡片、媒体上传/发送与 L2 主动群发。用 action 选择动作，参数放 payload。" +
        "群发不会直接发送，返回 action_id，需管理员确认。",
      actions: APP_MESSAGE_ACTIONS,
    }),
    createCategoryTool(bridges, {
      name: "bot-message",
      intro:
        "企业微信智能机器人消息：文本/模板卡片与图片、语音、视频、文件发送。用 action 选择动作，参数放 payload。",
      actions: BOT_MESSAGE_ACTIONS,
    }),
  ];
}

function createCategoryTool(
  bridges: MessageBridges,
  config: { name: string; intro: string; actions: Record<string, MessageActionSpec> },
): ToolDefinition {
  return {
    name: config.name,
    description: buildDescription(config.intro, config.actions),
    inputSchema: {
      type: "object",
      additionalProperties: false,
      properties: {
        action: {
          type: "string",
          enum: Object.keys(config.actions),
          description: "要执行的消息动作",
        },
        payload: {
          type: "object",
          additionalProperties: true,
          description: "按动作说明传参；字段名见各 action 说明",
        },
      },
      required: ["action"],
    },
    handler: async (rawArgs, ctx) => {
      const args = asRecord(rawArgs);
      const action = String(args.action ?? "").trim();
      const spec = config.actions[action];
      if (!spec) {
        throw new ServiceError(
          "INVALID_REQUEST",
          `不支持的 action：${action || "(空)"}；可选：${Object.keys(config.actions).join(" / ")}`,
        );
      }
      const payload = { ...asRecord(args.payload ?? {}) };
      validateRequired(action, spec, payload);
      return bridges[spec.bridge](payload, ctx);
    },
  };
}

function buildDescription(
  intro: string,
  actions: Record<string, MessageActionSpec>,
): string {
  const lines = Object.entries(actions).map(
    ([action, spec]) => `- ${action} [${spec.scope}]：${spec.hint}`,
  );
  return `${intro}\n\n可选 action：\n${lines.join("\n")}`;
}

function validateRequired(
  action: string,
  spec: MessageActionSpec,
  payload: Record<string, unknown>,
): void {
  for (const key of spec.required ?? []) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }
  if (!spec.requiredAny?.length) return;
  const present = spec.requiredAny.some((key) => {
    const value = payload[key];
    if (value === undefined || value === null || value === "") return false;
    if (Array.isArray(value)) return value.length > 0;
    return true;
  });
  if (!present) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 至少需要提供：${spec.requiredAny.join(" / ")}`,
    );
  }
}

function asRecord(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ServiceError("INVALID_REQUEST", "payload 必须是对象");
  }
  return value as Record<string, unknown>;
}
