/** 首页 → 对话页的一次性输入传递（内存态，不落本地存储、不放 URL 敏感内容）。 */
export interface ChatAttachment {
  path: string;
  name: string;
  size?: number;
}

export interface PendingChatInput {
  text: string;
  level: string;
  attachments: ChatAttachment[];
}

const pending = new Map<string, PendingChatInput>();
let seq = 0;

export function putPendingChatInput(input: PendingChatInput): string {
  seq += 1;
  const id = `pending-${Date.now()}-${seq}`;
  pending.set(id, input);
  return id;
}

export function takePendingChatInput(id: string): PendingChatInput | null {
  if (!id) {
    return null;
  }
  const value = pending.get(id) || null;
  pending.delete(id);
  return value;
}
