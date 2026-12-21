import { XMLParser } from "fast-xml-parser";

/**
 * 服务自带的企微回调 XML 解析。
 *
 * 刻意不复用插件侧的 `src/agent` / `src/shared`：服务必须能在移除 OpenClaw 插件后
 * 独立运行，协议细节在这里保留一份最小实现。
 */

const xmlParser = new XMLParser({
  ignoreAttributes: false,
  trimValues: true,
  processEntities: false,
  parseTagValue: false,
  parseAttributeValue: false,
});

export type WeComXmlMessage = Record<string, unknown>;

function asText(value: unknown): string {
  if (value == null) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean" || typeof value === "bigint") {
    return String(value);
  }
  if (Array.isArray(value)) return value.map(asText).filter(Boolean).join("\n");
  if (typeof value === "object") {
    const obj = value as Record<string, unknown>;
    if (typeof obj["#text"] === "string") return obj["#text"];
    if (typeof obj["_text"] === "string") return obj["_text"];
    if (typeof obj["text"] === "string") return obj["text"];
    try {
      return JSON.stringify(obj);
    } catch {
      return String(value);
    }
  }
  return String(value);
}

/** 从响应/回调 XML 中提取 Encrypt 字段（兼容带与不带 CDATA） */
export function extractEncryptFromXml(xml: string): string {
  const match = /<Encrypt><!\[CDATA\[(.*?)\]\]><\/Encrypt>/s.exec(xml);
  if (match?.[1]) return match[1];
  const altMatch = /<Encrypt>(.*?)<\/Encrypt>/s.exec(xml);
  if (!altMatch?.[1]) {
    throw new Error("Invalid XML: missing Encrypt field");
  }
  return altMatch[1];
}

export function parseXml(xml: string): WeComXmlMessage {
  const parsed = xmlParser.parse(xml) as Record<string, unknown> | undefined;
  return (parsed?.xml ?? parsed ?? {}) as WeComXmlMessage;
}

export function extractMsgType(msg: WeComXmlMessage): string {
  return String(msg.MsgType ?? "").toLowerCase();
}

export function extractFromUser(msg: WeComXmlMessage): string {
  return String(msg.FromUserName ?? "");
}

export function extractChatId(msg: WeComXmlMessage): string | undefined {
  return msg.ChatId ? String(msg.ChatId) : undefined;
}

function extractScalar(msg: WeComXmlMessage, keys: string[]): string | undefined {
  for (const key of keys) {
    const raw = msg[key];
    if (raw == null) continue;
    const text = asText(raw).trim();
    if (text) return text;
  }
  return undefined;
}

/** MsgId 用于去重，兼容大小写差异 */
export function extractMsgId(msg: WeComXmlMessage): string | undefined {
  return extractScalar(msg, ["MsgId", "MsgID", "msgid", "msgId"]);
}

/** 事件类型统一小写，便于比较（如 template_card_event） */
export function extractEvent(msg: WeComXmlMessage): string {
  return extractScalar(msg, ["Event", "event"])?.toLowerCase() ?? "";
}

/** 模板卡片按钮回调的按钮 key；普通菜单 click 事件也用 EventKey */
export function extractEventKey(msg: WeComXmlMessage): string | undefined {
  return extractScalar(msg, ["EventKey", "eventKey"]);
}

/** button_interaction 卡片的 task_id，可用于校验回调与待确认操作是否一致 */
export function extractTaskId(msg: WeComXmlMessage): string | undefined {
  return extractScalar(msg, ["TaskId", "TaskID", "taskId"]);
}

/** 媒体消息的 MediaId（图片/语音/视频/文件），兼容大小写 */
export function extractMediaId(msg: WeComXmlMessage): string | undefined {
  return extractScalar(msg, ["MediaId", "MediaID", "mediaid", "mediaId"]);
}

export function extractFileName(msg: WeComXmlMessage): string | undefined {
  return extractScalar(msg, ["FileName", "Filename", "fileName", "filename"]);
}

export function extractFormat(msg: WeComXmlMessage): string | undefined {
  return extractScalar(msg, ["Format", "format"]);
}

export function extractPicUrl(msg: WeComXmlMessage): string | undefined {
  return extractScalar(msg, ["PicUrl", "picUrl", "PicURL"]);
}

export type QuoteMessage = {
  msg_type: string;
  text: string;
  media_id?: string;
};

/** 引用消息：不同回调形态字段名不同，做一次宽松归一化 */
export function extractQuote(msg: WeComXmlMessage): QuoteMessage | undefined {
  const raw = msg.Quote ?? msg.QuoteMsg ?? msg.quote;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return undefined;
  const quote = raw as WeComXmlMessage;
  return {
    msg_type: extractMsgType(quote) || "unknown",
    text: extractContent(quote),
    ...(extractMediaId(quote) ? { media_id: extractMediaId(quote) } : {}),
  };
}

export type MixedItem = {
  msg_type: string;
  text: string;
  media_id?: string;
};

/** 图文混排：兼容 Mixed.MsgItem / MsgItem / Mixed 数组 */
export function extractMixed(msg: WeComXmlMessage): MixedItem[] | undefined {
  const raw = msg.Mixed ?? msg.mixed ?? msg.MsgItem ?? msg.msg_item;
  if (!raw) return undefined;
  const items = Array.isArray(raw)
    ? raw
    : (() => {
        if (typeof raw !== "object") return [];
        const obj = raw as WeComXmlMessage;
        const nested = obj.MsgItem ?? obj.msg_item;
        return Array.isArray(nested) ? nested : [];
      })();
  if (items.length === 0) return undefined;
  return items.map((item) => {
    const record = (item && typeof item === "object" ? item : {}) as WeComXmlMessage;
    return {
      msg_type: extractMsgType(record) || "unknown",
      text: extractContent(record),
      ...(extractMediaId(record) ? { media_id: extractMediaId(record) } : {}),
    };
  });
}

/** 按消息类型提取可用于分发的文本表示 */
export function extractContent(msg: WeComXmlMessage): string {
  const msgType = extractMsgType(msg);
  switch (msgType) {
    case "text":
      return asText(msg.Content);
    case "voice":
      return asText(msg.Recognition) || "[语音消息]";
    case "image":
      return `[图片] ${asText(msg.PicUrl)}`;
    case "file":
      return "[文件消息]";
    case "video":
      return "[视频消息]";
    case "location":
      return `[位置] ${asText(msg.Label)} (${asText(msg.Location_X)}, ${asText(msg.Location_Y)})`;
    case "link":
      return `[链接] ${asText(msg.Title)}\n${asText(msg.Description)}\n${asText(msg.Url)}`;
    case "event":
      return `[事件] ${asText(msg.Event)} - ${asText(msg.EventKey)}`;
    default:
      return `[${msgType || "未知消息类型"}]`;
  }
}
