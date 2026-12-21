# 与 Z-Torque 社区版的对接说明

Z-Torque 不再内置企微专用代码。它只提供两样通用能力：

1. **通用入站 Webhook**：`POST /webhooks/{id}`，签名方式、字段路径、回写地址全部由控制台配置；
2. **连接器（REST / MCP）**：把本服务的 REST 接口或 MCP 工具注册给智能体使用。

企微侧知识（回调、验签、事件订阅、消息发送）全部保留在本服务。两边通过 Webhook 订阅 + REST 调用对接。

## 1. 本服务侧：创建事件订阅

先确认本服务已启动且 `/healthz` 正常，调用方具备 `admin.manage` scope。

```bash
curl -X POST "$WECOM_SERVICE_BASE_URL/v1/subscriptions" \
  -H "Authorization: Bearer $CALLER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://<z-torque-host>/webhooks/<webhook-id>",
    "secret": "<创建 Webhook 时返回的 secret>",
    "event_types": ["wecom.message.received"]
  }'
```

支持的事件类型（与 `ALLOWED_EVENTS` 一致）：

- `wecom.message.received`（自建应用）
- `wecom.bot.message.received`（智能机器人）
- `wecom.kf.message.received`（微信客服）
- `wecom.bot.template_card.event`（模板卡片事件）
- `wecom.message.sent`（出站消息回环）

投递报文头与签名：

| 头 | 值 |
| --- | --- |
| `x-wecom-event` | 事件类型 |
| `x-wecom-event-id` | 事件 ID |
| `x-wecom-timestamp` | Unix 秒 |
| `x-wecom-signature` | `sha256=HMAC_SHA256(secret, "{timestamp}.{rawBody}").hex()` |

投递体（自建应用文本消息示例）：

```json
{
  "event_id": "in_xxx",
  "event_type": "wecom.message.received",
  "tenant_id": "...",
  "corp_id": "...",
  "conversation_key": "wecom:<corp>:user:<userid>",
  "external_user_id": "<userid>",
  "external_chat_id": "",
  "msg_type": "text",
  "text": "用户消息"
}
```

## 2. Z-Torque 侧：创建通用 Webhook

在控制台「Webhooks」页新建，选择已发布的智能体；创建成功后**只回显一次 secret**，把它填到上面订阅的 `secret`。

| 字段 | 值 |
| --- | --- |
| `auth_mode` | `HMAC` |
| `signature_header` | `X-Wecom-Signature` |
| `timestamp_header` | `X-Wecom-Timestamp` |
| `event_id_header` | `X-Wecom-Event-Id` |
| `signature_algorithm` | `SHA256` |
| `signature_encoding` | `HEX` |
| `signature_prefix` | `sha256=` |
| `signature_template` | `{timestamp}.{body}` |
| `timestamp_tolerance_seconds` | `300`（与本服务 `WECOM_CALLBACK_MAX_SKEW_SECONDS` 对齐） |
| `message_path` | `text` |
| `conversation_key_path` | `conversation_key` |
| `event_id_path` | `event_id` |
| `media_path` | `media`（不需要媒体时留空） |
| `reply_url` | `$WECOM_SERVICE_BASE_URL/v1/adapters/partner/reply` |
| `reply_token` | 具备 `message.send` scope 的调用方令牌 |
| `reply_account_path` | `external_user_id` |
| `reply_peer_path` | `conversation_key` |

回调地址为创建结果里的 `inbound_path`：`https://<z-torque-host>/webhooks/<webhook-id>`。

模板卡片事件没有 `text` 字段，可单独建一个 Webhook 并把 `message_path` 设为 `event_type`；
或在卡片事件回调体中补一个文本字段后再投递。

## 3. 回复链路（二选一）

### 方式 A：Webhook 自动回写（推荐）

任务终态后，Z-Torque 向 `reply_url` POST 如下报文：

```json
{ "accountId": "<external_user_id>", "peerId": "<conversation_key>", "text": "...", "contextToken": "<event_id>" }
```

本服务的 `POST /v1/adapters/{adapter}/reply`（或 `POST /v1/adapters/reply`）把它映射为统一回复：`peerId` 作为 `conversation_key`（为空时回退 `accountId`），`contextToken` 作为幂等键。`adapter` 段只用于区分来源，不参与业务逻辑，任意平台都可以复用。Z-Torque 侧无需任何企微专用代码。

### 方式 B：智能体通过连接器主动回复

在 Z-Torque 控制台新建 REST 连接器，指向本服务 `BASE_URL`，认证头填调用方令牌，发现并注册 `POST /v1/reply`（或 MCP 工具 `wecom_message_send`）。智能体在流程里调用该工具即可；若使用此方式，需在 Z-Torque 的 `INBOUND_WEBHOOK_REPLY_SENT_TOOLS` 中列出这些工具名，避免任务终态时再走 `reply_url` 重复发送。

## 4. 媒体

- 入站媒体：本服务 worker 会把临时加密媒体下载解密后写入 payload 的 `media.filePath`；Z-Torque 的 `media_path=media`、`media_source_path=filePath` 即可读取，媒体根目录通过 `INBOUND_MEDIA_ROOTS` 配置。
- 出站媒体：如智能体需要把本地文件发回企微，先调 `POST /api/z-torque/files/{id}/bridge-export` 导出到共享卷；发送工具名由 Z-Torque 的 `BRIDGE_MEDIA_SEND_TOOL` 配置，容器内路径由 `BRIDGE_MEDIA_CONTAINER_ROOT` 配置。

## 5. 密钥与运维

- 订阅 `secret` 与 Webhook 签名密钥必须一致；轮换时在 Z-Torque 调 Webhook 轮换接口并更新本服务订阅。
- 投递失败由本服务 `deliveries` / `outbound-jobs` 重试与重放，Z-Torque 侧只做幂等（`x-wecom-event-id` + `event_id`）。
- 事件过滤在本服务订阅的 `event_types` 完成，Z-Torque 不感知事件类型。
