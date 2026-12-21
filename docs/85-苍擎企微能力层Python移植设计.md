# 苍擎企微能力层 Python 移植设计（核心六类）

> 元数据：状态=设计已确认；P0/P1/回调路由/P2 账号与授权/边界 1/边界 4 部门树同步/P1 主工作区只读镜像/P2 元数据补全/P3a 工作区续聊/§23 Node MCP 工具集/§24 身份注入/§25 外部会话聚合/§26 流式与写操作确认 均已实现 | owner=苍擎线 | 日期=2026-12-17
> 范围：消息、通讯录、日程、会议（含会议室）、待办、审批；账号形态与成员授权
> 上游参考：`D:\project\wecom-openclaw-plugin-main\wecom-openclaw-plugin-main`（MIT，仅作协议规格与测试样例；§23 起企微工具改为挂载仓内 `vendor/wecom-openclaw-plugin` 的 Node MCP 工具集，部署镜像需带 Node + vendor，见 `products/cangqing/deploy/Dockerfile`；D4 已于 2026-12-17 拍板方案 A：继续 Node vendor，镜像已补并容器内验证 22 个工具）
> 关联：`docs/24-渠道消息运行时.md`、`docs/23-连接器框架.md`

---

## 1. 目标与非目标

**目标**

1. 去掉 Node 运行时：核心六类能力以原生 Python 实现，不依赖 Node 进程与 MCP。
2. 复用苍擎现有员工、会话、身份、租户、审计、审批（`interrupt`）与 `channel_outbox`。
3. 支持两种企微形态：
   - 企业自建应用（管理员配置，团队使用，含应用内机器人收发消息）；
   - 个人智能机器人（用户弹窗填 `bot_id/secret`，按用户启停，可做功能操作）。
4. 控制台能显示每类能力的可用状态与最近错误，不暴露密钥。

**非目标（后续再评估）**

- 文档、邮件、智能表格、打卡、汇报、人事、微信客服；
- 复刻 Node 的 REST、MCP、SQLite 存储、订阅投递、控制台页面；
- 企微侧流式输出（控制台流式另行设计）。

**关键取舍**

- 核心六类只移植 **app-plane（自建应用凭据）** 客户端；机器人模式只做消息通道，功能操作统一走自建应用能力层。个人机器人是否跨企业主体，另行决策。
- 原生工具优先于 MCP：单进程、审批/审计不割裂、无额外端口。MCP 仅保留给第三方连接器。

---

## 2. 总体结构

```
cangqing_product/runtime/wecom/
  __init__.py
  errors.py          WecomError(code/message/hint)、错误码映射
  client.py          access_token 缓存、HTTP、超时、token 失效重试
  crypto.py          回调验签 + AES 解密（WXBizMsgCrypt）
  media.py           媒体上传/下载（multipart / 二进制）
  contacts.py        通讯录：成员/部门/标签
  schedule.py        日历 / 日程
  meeting.py         预约会议
  meetingroom.py     会议室与预定
  todo.py            待办
  approval.py        审批模板/提交/列表/详情
  message.py         应用消息发送（文本/markdown/卡片/媒体）
  capabilities.py    能力状态报告（控制台展示）
```

工具装配：`kernel/runner/builtin_tools.py` 根据员工 pack 的 `tools.wecom` 白名单注册原生 `ToolSpec`，写入语义与只读语义分开；写工具通过 `interrupt()` 走人工确认。

通道：保留现有 `WecomChannel`（机器人 WS）；新增 `mode=app` 分支与回调入口，二者统一产出
`ChannelEnvelope(channel="wecom", raw={account_id, mode, chat_type, msg_id, ...})`。

---

## 3. 配置与数据模型

### 3.1 渠道账号

`channel_account` 增加：

| 字段 | 说明 |
|---|---|
| `mode` | `app` / `bot` |
| `visibility` | `private` / `shared`（个人机器人多人使用） |
| `owner_user_id` | 已有字段，个人机器人启用 |

凭据字段（加密存储，`CredentialCipher`）：

| 模式 | 字段 |
|---|---|
| app | `corp_id`、`agent_id`、`app_secret`、`callback_token`、`encoding_aes_key`、`contacts_secret?`、`default_cal_id?`、`default_meeting_admin_userid?` |
| bot | `bot_id`、`bot_secret`、`bot_name?`、`group_policy?`、`allow_from?`、`employee_id`、`project_id?` |

### 3.2 关联字段

- `channel_identity`：增加 `account_id`、`corp_id`、`status`、`verified_at`、`verified_via`；唯一键改为 `(tenant, channel, account_id, external_user_id)`。
- `session`：增加 `account_id`、`chat_type`；会话可见性按账号 owner / 成员判定。
- `channel_outbox`：增加 `account_id`、`session_id`，供会话页展示主动消息。
- 新增 `channel_account_member(account_id, user_id, role, granted_by, created_at)`，角色 `owner/manager/member`。

---

## 4. 核心六类移植清单

### 4.1 消息

| 项 | 内容 |
|---|---|
| 上游 | `wecom-client.ts`、`message-tools.ts`、`inbound.ts`、`xml.ts`、`media.ts` |
| 应用接口 | `POST /cgi-bin/gettoken`；`POST /cgi-bin/message/send`；`POST /cgi-bin/appchat/send`；`POST /cgi-bin/media/upload`；`GET /cgi-bin/media/get` |
| 机器人 | 继续用现有 Python `wecom-aibot-sdk` WS；发送走 SDK |
| 工具动作 | `send` / `reply` / `send_to_user` / `send_to_chat` / `reachability_check`；应用侧 `send_media` / `send_card` / `upload_media`（群发 `push` 暂缓） |
| 风险 | 发送写操作；建议默认由 `channel_outbox` 统一发送，模型工具仅保留“发到指定会话/用户”且需确认 |
| 回调 | app 模式需要公网回调；bot 模式 WS 不需要 |

### 4.2 通讯录

| 项 | 内容 |
|---|---|
| 上游 | `contacts-app.ts`、`contacts-tools.ts`、`directory-http.ts` |
| 只读接口 | `GET /cgi-bin/user/get`、`GET /cgi-bin/user/simplelist`、`GET /cgi-bin/user/list`、`GET /cgi-bin/department/list`、`GET /cgi-bin/tag/list` |
| 写接口（二期） | `user/create|update|delete|batchdelete`、`department/*`、`tag/*`、`batch/invite`、导出 |
| 工具 | `wecom.contacts.search`、`wecom.contacts.get`、`wecom.directory.tree` |
| 风险 | 只读先上线；写操作默认关闭，需管理员显式开启 |

### 4.3 日程

| 项 | 内容 |
|---|---|
| 上游 | `schedule-app.ts`、`schedule-tools.ts` |
| 接口 | `/cgi-bin/oa/calendar/add|update|get|del`；`/cgi-bin/oa/schedule/add|update|add_attendees|del_attendees|get_by_calendar|get|del` |
| 工具 | `wecom.schedule.calendar_*`、`wecom.schedule.*` |
| 约束 | 时间跨度/条数/重复日程 `op_mode` 按官方；`default_cal_id` 可配 |
| 风险 | 创建/更新/取消日程为写操作，需确认 |

### 4.4 会议与会议室

| 项 | 内容 |
|---|---|
| 上游 | `meeting-app.ts`、`meeting-tools.ts`、`meetingroom-app.ts`、`meetingroom-tools.ts` |
| 会议接口 | `/cgi-bin/meeting/create|update|cancel|get_info|get_user_meetingid` |
| 会议室接口 | `/cgi-bin/oa/meetingroom/add|list|edit|del|get_booking_info|book|book_by_schedule|book_by_meeting|cancel_book|bookinfo/get` |
| 工具 | `wecom.meeting.*`、`wecom.meetingroom.*` |
| 约束 | 应用只能操作自己创建的资源；需在企微管理端把应用加入对应“可调用接口的应用” |

### 4.5 待办

| 项 | 内容 |
|---|---|
| 上游 | `todo-app.ts`、`todo-tools.ts` |
| 接口 | `POST /cgi-bin/todo/get`、`POST /cgi-bin/todo/update` |
| 工具 | `wecom.todo.get`、`wecom.todo.update` |
| 约束 | 应用可见范围需包含根部门；只能读写本应用创建的待办 |

### 4.6 审批

| 项 | 内容 |
|---|---|
| 上游 | `approval-app.ts`、`approval-tools.ts` |
| 接口 | `POST /cgi-bin/oa/gettemplatedetail`、`/applyevent`、`/getapprovalinfo`、`/getapprovaldetail` |
| 工具 | `wecom.approval.template_get`、`submit`、`list`、`detail` |
| 约束 | 列表跨度 ≤ 31 天、单次 ≤ 100 条；提交人需在应用可见范围；`apply_data/summary_list` 结构严格 |
| 风险 | 提交审批为高风险写操作，默认需确认；模板控件校验在 Python 侧重做 |

---

## 5. 客户端与错误处理

- `WecomClient` 以 `(corp_id, app_secret)` 为键缓存 `access_token`，加锁避免并发刷新；提前 5 分钟过期。
- token 失效码 `40014 / 42001 / 42007`：强制刷新并重试一次；其余错误不自动重试，避免重复写。
- `WecomError` 统一暴露 `code / message / hint`；控制台只显示安全摘要。
- HTTP：`httpx.AsyncClient`，30s 超时；媒体下载单独限制大小；上传用 multipart。
- 幂等：企微发送接口无幂等键，消息统一由 `channel_outbox` 的 message id 去重；工具写操作记录 `idempotency_key` 到审计。
- 限流：按能力做令牌桶，参数可配置；默认低于官方限制。

---

## 6. 回调与加解密

- app 模式回调：`GET/POST /channels/wecom/callback`（网关转发），实现 `WXBizMsgCrypt`：
  - SHA1 验签（token、timestamp、nonce、encrypt）；
  - AES-256-CBC 解密，PKCS7，随机 16 字节 + msg_len + msg + receiveid；
  - 校验 timestamp 偏移（默认 300s）；
  - 解密后 XML 解析，产出统一入站事件。
- bot 模式继续 WS，无公网回调。
- 测试夹具从 Node `inbound.test.ts` / `xml` 相关用例提取固定向量，保证跨语言一致。

---

## 7. 工具、审批与审计

- 工具命名：`wecom.<capability>.<action>`，与 Node 的 `app-*` 聚合工具解耦。
- 只读工具：直接执行，写审计 `tool_call`。
- 写工具：通过 `interrupt()` 生成确认信息（对象、动作、关键参数、影响范围）；恢复值 `确认` 才执行。
- 外部渠道（企微会话）中的写工具：
  - 第一版：返回“需在控制台确认”，写 `pending_action`；
  - 第二版：发企微模板卡片给审批人，回调确认后执行（参考 Node 的 confirmation 机制）。
- 工具白名单：员工 pack `tools.wecom` 显式声明；默认只开只读工具。
- 控制台“能力检测”：调用 `capabilities.py` 检查凭据、权限、最近错误，不回显密钥。

---

## 8. 与通道、身份、会话的衔接

- 入站统一信封：`channel="wecom"`，`raw.account_id` 区分企业应用/个人机器人。
- 身份解析：`channel_identity` 以 `(tenant, channel, account_id, external_user_id)` 查找；未绑定返回 `anon:wecom:<account>:<userid>`。
- 会话键：`(tenant, channel, chat_id, user_id, employee_id)` 保持不变，增加 `account_id` 记录用于权限与展示。
- 出站：`ChannelManager.send` 按 `account_id` 选择 app 或 bot 传输；统一走 `channel_outbox`。
- 消息持久化与实时展示按独立设计推进（`session_message` 落库 + per-session SSE）。

---

## 9. 目录级移植清单

| Node 文件 | Python 目标 | 处理 |
|---|---|---|
| `wecom-client.ts` | `wecom/client.py` | 移植 token/发送/媒体，去掉 Node fetch 细节 |
| `errors.ts` | `wecom/errors.py` | 错误码与提示映射 |
| `xml.ts` + `inbound.ts`（crypto 部分） | `wecom/crypto.py` | 验签/解密/XML |
| `media.ts` / `bot-media.ts` | `wecom/media.py` | 上传下载、大小限制 |
| `contacts-app.ts` + `contacts-tools.ts` | `wecom/contacts.py` + 工具 | 先只读 |
| `schedule-app.ts` + `schedule-tools.ts` | `wecom/schedule.py` + 工具 | 全部动作 |
| `meeting-app.ts` + `meeting-tools.ts` | `wecom/meeting.py` + 工具 | 全部动作 |
| `meetingroom-app.ts` + `meetingroom-tools.ts` | `wecom/meetingroom.py` + 工具 | 全部动作 |
| `todo-app.ts` + `todo-tools.ts` | `wecom/todo.py` + 工具 | 全部动作 |
| `approval-app.ts` + `approval-tools.ts` | `wecom/approval.py` + 工具 | 全部动作 |
| `message-tools.ts` + `tools.ts` 发送桥 | `wecom/message.py` + 通道 | 只保留必要动作 |
| `capabilities.ts` | `wecom/capabilities.py` | 状态报告 |
| `store.ts` / `db.ts` / `rest.ts` / `mcp.ts` / `setup.ts` / `worker.ts` / 控制台页 | 不移植 | 用苍擎现有能力 |

---

## 10. 分期与验收

| 阶段 | 交付 | 验收 |
|---|---|---|
| P0 | client / errors / crypto / media；通讯录只读；应用消息发送；app 回调 | 单测（MockTransport）+ 真实凭据冒烟；无 Node 进程 |
| P1 | 日程、会议、会议室、待办、审批（读写） | 每类工具 schema/必填校验/错误码测试；写操作确认链路 |
| P2 | 控制台能力状态、个人机器人授权、会话落库与实时展示 | 按对应设计文档验收 |

每阶段要求：

- 新增 migration 同步更新 `CURRENT_VERSION` 与 `TABLES`；
- 跑 `python -m pytest tests tests_legacy -q`（分目录执行）与前端 `pnpm build`；
- 真实接口冒烟需要管理员把应用加入各能力“可调用接口的应用”，并在文档记录证据；
- 未验证的能力不得写成“已完成”。

---

## 11. 风险与边界

- 各能力依赖企微管理端授权（日程/会议/会议室/审批/待办/通讯录各自独立），缺权限时工具返回明确错误。
- app 模式入站需要公网回调；bot 模式不需要。
- 写操作在企微会话内的确认体验需要模板卡片，第一版先走控制台确认。
- 企微接口字段/错误码多，移植以 Node 测试夹具为基线；后续 API 变更由 Python 侧维护。
- Node 项目为 MIT，移植代码需在 `NOTICE`/文档保留版权与许可说明。
- 本设计不包含文档/邮件/智能表格/打卡/汇报/人事/客服；需要时按同一模式追加。

---

## 12. P0 实现记录（2026-12-14）

**已实现文件**

- `cangqing_product/runtime/wecom/errors.py`：稳定错误码、`40014/42001/42007` 刷新集合、`45009/60020` 映射。
- `cangqing_product/runtime/wecom/client.py`：token 进程级缓存、JSON/multipart/下载、token 失效重试一次、响应脱敏。
- `cangqing_product/runtime/wecom/crypto.py`：`WXBizMsgCrypt` 兼容的验签、AES-256-CBC 解密/加密、时间戳校验。
- `cangqing_product/runtime/wecom/media.py`：媒体上传/下载与类型/大小校验。
- `cangqing_product/runtime/wecom/contacts.py`：通讯录只读客户端（成员/部门/标签/搜索/详情），手机号与邮箱脱敏，索引 TTL 缓存。
- `cangqing_product/runtime/wecom/settings.py`：P0 环境变量引导（正式形态迁移到 `channel_account(mode=app)`）。
- `cangqing_product/runtime/wecom/tools.py` + `builtin_tools.py` 装配：`wecom.contacts.*` 五个只读工具。

**P0 环境变量（临时引导）**

| 变量 | 说明 |
|---|---|
| `CQ_WECOM_APP_CORP_ID` | 企业 ID（必填） |
| `CQ_WECOM_APP_SECRET` | 自建应用 Secret（必填） |
| `CQ_WECOM_APP_AGENT_ID` | 应用 AgentId（消息发送时需要） |
| `CQ_WECOM_APP_BASE_URL` | 可选，默认官方地址 |
| `CQ_WECOM_HTTP_TIMEOUT` | 可选，默认 15 秒 |
| `CQ_WECOM_DIRECTORY_TTL` | 可选，通讯录缓存秒数，默认 300 |

**通讯录工具**

- `wecom.contacts.search`
- `wecom.contacts.get_user`
- `wecom.contacts.list_departments`
- `wecom.contacts.list_users`
- `wecom.contacts.list_tags`

员工 pack 的 `tools.allowed` 显式声明后才会装配；未配置环境变量时自动跳过。

**验证**

- 新增 `tests/test_wecom_p0.py`：**12 passed**（token 缓存/刷新、错误码映射、通讯录只读与缓存、媒体上传下载、官方加密向量、工具装配）。
- 产品服务：**235 passed**；旧运行时：**534 passed, 1 skipped**。
- 未做真实企微接口冒烟：需要管理员提供自建应用凭据并把应用加入通讯录权限范围。

**P0 边界**

- 未实现应用消息发送、回调路由、日程/会议/待办/审批；按 P1 继续。
- 配置仍是环境变量引导，未落 `channel_account` 加密凭据；P1 随数据模型一起迁移。
- 工具每次调用创建一个短连接客户端（token 由进程缓存共享），通讯录索引缓存不跨调用复用；P1 可改为进程级客户端池。

---

## 13. P1 实现记录（2026-12-14）

**已实现文件**

- `wecom/message.py`：应用消息发送（单聊 `message/send`、群聊 `appchat/send`），UTF-8 2048 字节分片，文本/Markdown/媒体/模板卡片，`invaliduser` 校验。
- `wecom/actions.py`：动作表基类（路径、必填、写标记、GET/POST），日程/会议/会议室/待办/审批共用。
- `wecom/schedule.py`、`meeting.py`、`meetingroom.py`、`todo.py`、`approval.py`：官方接口动作表与调用函数。
- `wecom/callback.py`：应用回调验签、解密、URL 验证与 XML 字段解析（不含路由）。
- `wecom/tools.py`：新增 `wecom.message`、`wecom.schedule`、`wecom.meeting`、`wecom.meetingroom`、`wecom.todo`、`wecom.approval` 六个聚合工具；写动作按动作表判定。
- `builtin_tools.py`：装配时传入 `channel`，供写操作确认判定。

**写操作确认**

- `channel == "web"`：调用 LangGraph `interrupt()`，用户确认后继续；拒绝返回 `CONFIRMATION_REQUIRED`。
- 企微会话：暂不支持确认卡片，写操作直接返回 `CONFIRMATION_REQUIRED`，不会发起接口调用。
- 消息工具默认属于写操作，同样需要确认。

**工具清单**

| 工具 | 动作 |
|---|---|
| `wecom.message` | `send_to_user / send_to_chat / send_media / send_template_card` |
| `wecom.schedule` | 日历 4 个 + 日程 7 个 |
| `wecom.meeting` | 创建/修改/取消/详情/成员会议 |
| `wecom.meetingroom` | 管理 4 个 + 预定 6 个 |
| `wecom.todo` | 详情/更新 |
| `wecom.approval` | 模板/提交/列表/详情 |

**验证**

- 新增 `tests/test_wecom_p1.py`：**7 passed**（分片、收发路径、错误受理人、回调解析与 URL 验证、六类动作路径、必填校验、读写确认）。
- 产品服务：**242 passed**；旧运行时：**534 passed, 1 skipped**。
- 未做真实企微接口冒烟：需要管理员提供自建应用凭据并完成各能力“可调用接口的应用”授权。

**P1 边界**

- 回调解析已实现，但尚未挂到通道路由，也未接入 `RunnerInbox`；这是下一步通道改造。
- 写操作确认只覆盖 web 会话；企微内确认卡片（模板卡片回调）未实现。
- 配置仍是 `CQ_WECOM_APP_*` 环境变量；未落 `channel_account(mode=app)`。
- 个人机器人/自建应用的账号模型、按用户授权与会话实时展示仍按前序设计推进。

---

## 14. 回调路由接入（2026-12-14）

**新增文件**

- `wecom/inbound.py`：`WecomCallbackService`（验签/解密/字段解析、msg_id 去重、构造 `ChannelEnvelope`、调用员工并主动回复）。
- `app.py`：通道组件新增 `GET/POST /channels/wecom/callback`；GET 返回解密后的 echostr，POST 立即应答 `success`，后台任务执行员工。
- `channels.py`：产品门面新增公开转发 `/api/channels/wecom/callback`，不走控制台身份闸门。
- `console_gateway.py`：网关对 `channels/wecom/callback` 放行匿名访问，安全由回调签名兜底。

**新增环境变量**

| 变量 | 说明 |
|---|---|
| `CQ_WECOM_CALLBACK_TOKEN` | 应用回调 Token |
| `CQ_WECOM_ENCODING_AES_KEY` | 应用回调 EncodingAESKey（43 位） |
| `CQ_WECOM_EMPLOYEE_ID` | 回调默认执行员工（为空回退旧渠道配置/第一个 active 员工） |
| `CQ_WECOM_PROJECT_ID` | 回调默认项目工作区（可空） |
| `CQ_WECOM_TENANT_ID` | 回调目标租户，默认 `default` |

**回调地址**

```text
https://<网关域名>/api/channels/wecom/callback
```

**行为**

1. 验签失败 → 403；时间戳过期 → 403；未配置回调凭据 → 503。
2. 文本消息：立即返回 `success`，后台构造 `channel="wecom"` 信封并走 `RunnerInbox`；本轮 `final_text` 通过应用消息主动回复。
3. 非文本/空文本：返回 `success` 并忽略（P1 只接文本）。
4. `MsgId` 内存去重（最多 500 条）；处理失败时移除去重标记，允许企微重投。
5. 群聊：回调带 `ChatId` 时用群聊 `chat_id`，否则按单聊发送者。

**验证**

- 新增 `tests/test_wecom_callback.py`：**4 passed**（投递/回复/去重、非文本忽略、URL 验证、路由验证与事件 ack、错误签名 403）。
- 产品门面新增 GET/POST 回调转发用例。
- 产品服务：**248 passed**；旧运行时：**534 passed, 1 skipped**。

**边界**

- 未做企微内模板卡片确认；写工具在企微会话仍返回 `CONFIRMATION_REQUIRED`。
- 回调自动回复为直接发送，没有出站重试；后续接入 `channel_outbox`。
- 未处理模板卡片事件、图片/文件入站与群聊 @ 策略；需要时按 P2 扩展。
- 未做真实企微回调冒烟：需要公网回调地址与应用凭据。

---

## 15. P2 账号模型与授权（2026-12-14）

**数据模型（migration 050，PG + SQLite）**

- `channel_account` 增加 `mode`（`app` / `bot`）与 `visibility`（`private` / `shared`）。
- 新增 `channel_account_member`：`account_id / user_id / role(manager|member) / granted_by`，
  唯一键 `(tenant_id, account_id, user_id)`。
- `channel_account.owner_user_id` 正式启用：个人机器人归属人。

**权限矩阵**

| 角色 | 使用 | 查看 | 启停 | 改配置/凭据/删除 | 管理成员 |
|---|---|---|---|---|---|
| 管理员 | ✅ | ✅ | ✅ | ✅ | ✅ |
| owner | ✅ | ✅ | ✅ | ✅ | ✅ |
| manager | ✅ | ✅ | ✅ | ❌ | ✅ |
| member | ✅ | ✅ | ❌ | ❌ | ❌ |
| 企业应用（非管理员） | ✅ | ✅ | ❌ | ❌ | ❌ |

- 企业应用只能管理员创建/修改；普通成员只能创建 `bot`，且归属强制为自己。
- 私有机器人仅 owner 与管理员可见；共享机器人对成员可见。
- 企业应用对所有租户用户可见可用，但不可管理。

**API**

- `POST /api/channel-accounts`：成员创建强制 `mode=bot`、`owner_user_id=当前用户`；创建应用返回 403。
- `PATCH/DELETE /api/channel-accounts/{id}`：按矩阵校验；manager 只能启停。
- `GET/POST/DELETE /api/channel-accounts/{id}/members`：成员授权。
- `GET /api/channels`：按当前用户过滤账号，并返回 `my_role / permissions`。
- `identity_guard` 仅对 `/api/channel-accounts*` 放行成员写操作，其余管理写仍要求管理员。

**运行时**

- `ChannelManager` 跳过 `mode=app` 账号的 WS 启动；应用账号由 HTTP 回调服务处理。
- 回调服务优先读取该租户第一个启用的 `mode=app` 账号凭据；缺失时回退 `CQ_WECOM_APP_*` 环境变量。
- 账号创建/修改/删除会清理回调服务缓存，重新装配凭据。

**控制台**

- 渠道账号表新增“形态/归属/可见性”，新增账号弹窗支持应用/机器人、私有/共享。
- 应用账号提供 `corp_id / app_secret / agent_id / callback_token / encoding_aes_key / project_id` 表单。
- “成员”弹窗支持添加 manager/member、移除成员（owner 不可移除）。

**验证**

- 新增 `tests/test_channel_account_auth.py`：**4 passed**（模式/可见性、权限矩阵、成员、API 越权）。
- 产品服务：**252 passed**；旧运行时：**534 passed, 1 skipped**。
- PostgreSQL 临时库：50 个 migration 全部应用，`schema_current=True`，新列与新表核对通过。

**P2 边界**

- 普通成员仍被工作区路由挡住，尚未提供“我的机器人”前端入口；当前账号/授权先通过管理员控制台与 API 可用。
- 会话列表与消息可见性尚未按账号成员过滤（P2.5）。
- 应用账号回调目前只接文本；模板卡片事件、媒体入站、群 @ 策略未做。
- 未做真实企微冒烟与多租户前端验收。

---

## 16. P2.5 会话可见与实时展示（2026-12-14）

**数据模型（migration 051，PG + SQLite）**

- `session` 增加 `account_id`（来源渠道账号）与 `chat_type`（`single` / `group`），
  新增索引 `idx_session_account (tenant_id, account_id)`。

**会话账号绑定**

- `get_or_create_session` 新增 `account_id` / `chat_type` 参数：新建写入、已有会话
  缺失时补写（`COALESCE` / `chat_type` 仅空时补）。
- `KernelRunner.run` 透传两个参数；`RunnerInbox` 从 `envelope.raw` 读取。
- bot WS：`channel_account.runtime_credentials` 注入 `account_id`，
  `WecomChannel` 把 `account_id` 与 `chat_type`（帧内 `chattype`，缺省 `single`）
  写入信封 raw。
- app 回调：`WecomCallbackService` 增加 `account_id` 字段，`_wecom_callback_service`
  用首个启用应用账号的 id 构造，`build_envelope` 写入 raw。

**渠道会话消息落库（`session_message`）**

- `RunnerInbox._persist_turn`：非 web 渠道（wecom bot/app 等）每轮把用户消息与
  `final_text` 落 `session_message`；web 会话仍由 `/channels/web/message` 自己持久化
  （避免双写）；落库失败只告警不阻断出站回复。

**可见性（`runtime/kernel/channel_sessions.py`）**

| 用户 | 可见会话 |
|---|---|
| 管理员 | 全部 |
| `session.user_id` 本人 | 自己的会话 |
| 企业应用（mode=app） | 租户内所有成员 |
| 账号 owner / manager / member | 该账号全部会话 |
| 其他 | 不可见（私有机器人会话不开放） |

- 新端点 `GET /api/my/sessions`（kernel `/my/sessions` + 产品门面转发）：按上述矩阵
  过滤，支持 `account_id` / `limit` / `offset`，返回 `account_label` / `account_mode`。
- `GET /api/sessions/{id}/messages`：项目会话沿用项目成员校验；渠道会话新增
  可见性校验（无权返回 403）。

**per-session SSE**

- 产品层直连端点 `GET /api/sessions/{session_id}/stream`（与 `/api/audit/stream`
  同模式，避免 BFF 转发缓冲 SSE）：轮询 `session_message` 增量（间隔 1s 可调），
  `event: message` 推送 `{id, role, content, created_at}`；
- 断线续传：`Last-Event-ID`（或 `last_event_id` / `after` 参数）从最后一条消息之后
  续传，边界消息跳过不重发；连接时只推新消息，历史由 REST 拉取；
- 订阅权限与消息查看一致。

**控制台「我的机器人」**

- 工作区侧栏新增「我的机器人」入口（折叠 rail + 展开侧栏项），普通成员可用：
  `MyBotsDrawer.tsx` 三级视图——机器人列表（形态/可见性/我的角色 + 可启停）→
  按账号会话列表 → 会话消息页（REST 历史 + EventSource 实时追加）。
- 启停按 `permissions.can_operate` 控制（owner/manager/管理员可操作）。
- API 新增 `mySessions` / `sessionStreamUrl`，类型新增 `ChannelSessionItem`。

**控制台「渠道管理」简化（2026-12-14，仅前端，后端 API 不变）**

- 企业应用（`mode=app`）从账号实例升级为**渠道级「企业配置」面板**：企微渠道行
  内嵌展开（corp_id / app_secret / agent_id / 回调 Token / AESKey / 回调执行员工 /
  启用开关 + 回调地址展示），读写仍落在首个 app 账号上；无 app 账号时保存即创建。
- 机器人实例表只列 `mode=bot` 账号；新增/编辑弹窗去掉「账号类型」，固定 bot。
- 移除「消息出站」区块与主动发送入口（审计已有 message_in/out 全量留痕；
  失败重试仅保留 API `POST /api/channel-messages/{id}/retry`）。
- 企微渠道行隐藏旧版单实例「配置」弹窗（channel_config 界面不再暴露）。

**验证**

- 新增 `tests/test_channel_session_visibility.py`：**5 passed**（账号绑定幂等与补写、
  渠道轮次落库、可见性矩阵、`/api/my/sessions` 与消息 403、SSE 推送/权限/续传）。
- 产品服务：**252 + 5 = 257 passed**（`tests`）；migration 051 已在 PostgreSQL
  临时库全量应用验证（`account_id` / `chat_type` / `idx_session_account` 核对通过）。
- 前端 `pnpm build` 通过。

**P2.5 边界**

- 会话消息只落用户文本与最终回复；工具过程/流式增量不落库（审计事件已有）。
- 会话标题未自动生成（沿用 `chat_id` 展示）；群聊会话对所有成员可见，
  群内发言人不区分（后续按需求加成员级过滤）。
- 「我的机器人」入口在工作区（`ChatPage`）；管理员渠道页管理能力不变。
- 真实企微冒烟与多租户前端验收仍待补。

---

## 17. 回调地址可配置与通用回调接入规范（2026-12-15）

**控制台：回调地址可填写**

- 企微「企业配置」面板新增「对外回调地址」输入框（必填，默认当前控制台地址 + `/api/channels/wecom/callback`，右侧「用当前地址」一键回填）；
- 地址写入 `channel_account.extra.callback_url`（非密钥，明文存；其他 extra 键保留）；
- 前端 `createChannelAccount` / `updateChannelAccount` 类型补 `extra`。

**通用回调接入规范（`runtime/channels/callback.py`）**

各平台协议差异大（企微 XML+AES 验签、飞书 JSON+签名），公共层只约定四件事：

| 约定 | 说明 |
|---|---|
| 处理器协议 | `ChannelCallbackHandler.handle_request(method, params, raw_body, headers) -> CallbackResponse` |
| 处理器登记 | `register_callback_factory(channel, factory)`，`factory(tenant) -> handler \| None`（None=未配置） |
| 统一入口 | `register_callback_routes(app)`：`GET/POST /channels/{channel_name}/callback` |
| 错误语义 | `CallbackError(message, status)`：验签失败 403、未配置 503、未接入渠道 404、方法不支持 405 |
| 应答 | `CallbackResponse(body, status, media_type, background)`：`background` 为入站事件的后台协程，路由层 `create_task` 并记录异常 |

- 接入新渠道只需实现 handler + 登记工厂；路由、后台任务管理、错误映射、产品门面与网关匿名放行全部复用。
- 企微适配：`WecomCallbackService` 继承 `ChannelCallbackHandler`（`channel="wecom"`）：
  - `GET` → `verify(params, echostr)` 返回解密 echostr；
  - `POST` → 缺 employee_id 503 → `parse(raw, params)` 验签解密 → 立即回 `success` + 后台 `process(parsed)`（去重、构造信封、调员工、回复）；
  - `WecomError` 在适配层转 `CallbackError`（保留 status/message）。
- 产品门面：`channels.py` 改为通用 `/api/channels/{channel_name}/callback` 公开转发（`/api/channels/wecom/callback` 仍命中同一路由）。
- 网关：`console_gateway.py` 匿名放行改为正则 `^channels/[a-z0-9_-]+/callback$`（不再写死 wecom）。
- 清理：`app.py` 移除企微专用 GET/POST 路由、`_WECOM_CALLBACK_TASKS`、`_consume_callback_task`；`/channels/wecom/callback` 行为不变。

**验证**

- 新增 `tests/test_channel_callback.py`：**2 passed**（通用校验/事件回执+后台处理；未接入 404、未配置 503、错误状态码透传）。
- `tests/test_channels.py` 增加 `POST /api/channels/feishu/callback` 转发用例。
- 产品服务：**269 passed**（`tests`）。

---

## 18. 边界 1：渠道部门共享机器人作用域（2026-12-15）

**数据模型（migration 057，PG + SQLite）**

- `channel_account` 增加 `scope(company|department|personal)`、`department_id`、`unauth_reply`；回填旧 `mode=app → company`、`mode=bot → personal`。
- 新增统一授权表 `channel_account_grant`：`(tenant_id, account_id, principal_type=user|department, principal_id, role=use|manager, granted_by, created_at, updated_at)`，唯一键 `(tenant_id, account_id, principal_type, principal_id)`。
- 兼容读取旧 `channel_account_member`（owner/manager/member → owner/manager/use），新写入只写新表；`/members` 旧接口继续可用。
- `user_department` 增加 `source` 默认 `manual`（为边界 4 预留）。
- `db.CURRENT_VERSION = "057"`，`TABLES` 增加 `channel_account_grant`。

**权限规则**

| scope | 管理 | 使用 |
|---|---|---|
| company | `channel.company.manage`（公司级）/租户管理员 | 租户内有效用户默认可用 |
| department | 租户管理员或 `channel.department.manage` 且目标部门在 `authz` 授权范围内 | 归属部门及子部门成员，或显式授权主体 |
| personal | 归属人自助；管理员可代配并指定归属人 | 归属人 + 被授权用户/部门 |

- `owner_user_id` 支持 username / user_id，落库规范为 `auth_user.user_id`。
- 旧 `channel_config` 保留为公司级 legacy 默认配置（写接口仍仅管理员）。

**接口**

- `/channel-accounts` 创建/更新/删除按 scope + `rbac.get_authz` 校验；列表 `list_visible` 合并公司级 + 部门授权范围 + 个人归属/授权。
- 新增 `GET/PUT/DELETE /channel-accounts/{id}/grants`（支持 user/department 主体、整量替换或单个 upsert/移除）；旧 `/members` 保留兼容。
- 新增 `POST /channel-accounts/{id}/connect/{start|poll|cancel}`：非管理员只能操作自己的个人账号，连接结果通过账号级适配器只写入该账号凭据，不触碰 legacy `channel_config`。
- `POST /channels/{name}/messages`：从仅管理员改为账号可用/管理者校验（`use`/`manager`/`owner`）；未传 `account_id` 的非管理员自动选取其可用账号。

**入站鉴权与出站**

- 四个渠道 runtime 透传 `account_id`（与 `project_id`）；`RunnerInbox` 在账号作用域信封上解析 `channel_identity → auth_user`，按「scope + 授权 + 用户部门/状态」判定。
- 未绑定/未授权/停用用户返回账号 `unauth_reply`（默认「暂无使用权限」），不进入智能体执行，并写 `permission_denied`（actor=system，payload 含 reason/account_id/sender/resolved_user/scope）。
- 无账号的 legacy 信封保持旧行为（兼容历史渠道配置）。

**前端**

- `ChannelsPage`：按 scope 过滤与展示（公司/部门/个人）、新增作用域/归属部门/归属用户/未授权提示语/授权用户或部门弹窗；部门管理员仅看到授权部门范围与可管理账号。
- `MyBotsDrawer`：个人机器人完整自助（四平台创建/编辑、扫码连接、绑定智能体/项目、授权成员/部门、启停/删除、会话查看）。
- `App.tsx`：渠道菜单按 `channel.company.manage` 或 `channel.department.manage`（或 `system.manage`）显示，仅有渠道权限的角色也可进入管理后台。

**验证**

- 新增 `tests/test_channel_scope.py`（4 用例：三级 scope 权限/越权/跨租户/授权接口、账号级扫码连接只写本账号凭据、入站四渠道未绑定拦截与 `permission_denied` 审计、出站按可用账号校验）。
- 渠道相关回归：`test_channel_account_auth / test_channel_session_visibility / test_channel_outbound / test_channel_scope / test_identity_p3_step3 / test_p4_resource_grants / test_channels / test_channel_callback / test_wecom_callback` 全部通过。
- 前端 `pnpm build` 通过。

---

## 19. 边界 4：外部平台部门树自动同步（2026-12-15）

**拍板结论（按建议默认执行）**

1. 自动创建本地部门默认关闭（`auto_create=false`，只给建议映射）；
2. 外部成员未匹配到已有 `channel_identity` / `auth_user` 时不自动建账号，进入待绑定列表；
3. 外部部门删除 / 成员移出时默认保留本地 `source=channel:{channel}` 关系并标记 `stale_at`，显式 `remove_stale=true` 才删除；
4. 手工部门（`source=manual`）与其他来源关系优先，同步只替换本渠道来源的关系，不覆盖手工归属/主部门。

**数据模型（migration 058，PG + SQLite）**

- 新增 `channel_external_department`：`(tenant_id, channel, external_dept_id, external_parent_id, name, status, last_synced_at)`，主键 `(tenant_id, channel, external_dept_id)`；`status=active|stale`。
- `user_department` 复用 057 的 `source`（默认 `manual`），058 增加可空 `stale_at` 用于同步移除标记（不删除行）。
- `channel_identity` 不新增 `external_dept_ids` / `synced_at`，成员部门与同步状态由 `channel_department_binding` + `channel_external_department` 推导。
- `db.CURRENT_VERSION = "058"`，`TABLES` 增加 `channel_external_department`。

**适配器（`runtime/channels/<channel>/org_sync.py`）**

| 渠道 | 实现 | 凭据 |
|---|---|---|
| 企业微信 `wecom` | 复用 `runtime/wecom/contacts.py`（部门树 + `user/list` 成员与详情；补充解析 `main_department` / `unionid`） | `channel_account(mode=app, scope=company)` 加密凭据（`corp_id`/`app_secret`） |
| 飞书 `feishu` | 通讯录 v3 部门/成员接口（`GET /open-apis/contact/v3/departments`、`/users`，`tenant_access_token`，`has_more/page_token` 分页；权限 `contact:department.base:readonly`、`contact:user.base:readonly`） | 公司级自建应用 `app_id`/`app_secret`（`domain=feishu\|lark`） |
| 钉钉 `dingtalk` | 通讯录 v2 接口（`/topapi/v2/department/listsub` 递归、`/topapi/v2/user/list` cursor 分页） | 公司级自建应用 `client_id`/`client_secret` |
| 微信个人号 `weixin` | 明确返回“不支持企业组织同步”（400） | 不适用 |

- 凭据缺失 → `OrgSyncError(code=credentials_missing, 400)`；平台权限不足 → `permission_denied`（403）；上游其它失败 → `upstream_error`（502）。所有适配器支持注入 `httpx.AsyncClient`（MockTransport 单测）。
- 企微 HTTP 客户端默认忽略系统/环境代理（`trust_env=False`），避免 Windows 本机代理劫持导致 `请求企微接口失败：ConnectError`；需要走企业代理时设置 `CQ_WECOM_TRUST_ENV=1`（或账号凭据 `trust_env`）。网络异常消息会回退为异常类名，不再出现空错误文本。

**同步流程（`ChannelOrgSyncService`，`runtime/channels/org_sync.py`）**

1. 拉外部树（可选 `root_external_dept_id` 限子树）；不依赖运行实例，直接按公司级自建应用凭据拉取；
2. **dry-run 不写业务库**，返回计划、计数与未匹配列表；apply 时写外部部门快照（新/变更 active，缺失标 stale；成员/父部门变更输出差异报告）；
3. 部门映射优先级：`channel_department_binding` → 本地 `department.external_id`（兼容 `{channel}:{external_id}` 前缀）→ `auto_create=true` 时按拓扑自动建本地部门（`dept_id` 规则 `{channel}_{external_id}`，`external_id=channel:external_id`，父部门取映射/上一级自动创建）→ 未映射；
4. 成员匹配：`channel_identity.external_user_id` → `external_union_id` → `auth_user`；本地 `user_id` 规范到 `auth_user.user_id`；未匹配记录原因（`identity_missing` / `user_not_found`），apply 时将未绑定外部身份写入 `channel_identity`（`user_id=''` 观察态）进入待绑定列表；
5. 成员归属：仅操作 `source=channel:{channel}` 的 `user_department` 行；手工/其他来源行保留；手工主部门优先，否则按外部主部门映射（无则保持现有同步主部门/首个目标部门）；`auth_user.department_id` 镜像主部门；
6. 外部部门/成员消失：默认给同步来源行写 `stale_at`（`remove_stale=true` 才删除）；单部门/单用户异常写入 `errors` 不阻断其他写入；
7. 审计：每次调用（含 dry-run）写 `admin_action`，`action=channel_org_sync`，detail 含 `dry_run`、计数、未映射数、未匹配数、errors 数。

**接口/权限**

- `POST /channel-org/sync/{channel}`（BFF 同步暴露 `/api/channel-org/sync/{channel}` 与 `/api/kernel/channel-org/sync/{channel}` 兼容别名）：
  - body：`dry_run`（默认 `true`）、`auto_create`（默认 `false`）、`root_external_dept_id`、`default_department_id`（未映射成员兜底归属）、`remove_stale`（默认 `false`）；
  - 权限：`channel.company.manage`（公司级；租户管理员兼容）；BFF `identity_guard` 与网关 `_admin_required` 同口径放行；
  - 返回：`counts`、`department_plan`、`unmatched_members`、`unresolved_members`、`stale_departments`、`moved_departments`、`stale_memberships`、`errors`。
- `GET /channel-departments`（原 `items` 兼容）新增 `external_departments`（快照 + 映射状态）与 `sync`（`last_synced_at/active/stale/mapped/unmapped`）。

**前端**

- 入口在「组织与部门」页（`DepartmentsPage`）：工具栏「外部部门同步」打开弹窗，使用「外部同步 / 手动映射」两个 Tab 降低信息密度——外部同步页保持单行入口（渠道 + 自动建部门/移除失效关系开关 + 拉取预览/确认执行）、一行统计（外部部门/已映射/将新建/未映射/成员匹配/待绑定）、外部部门树（两列：外部部门、映射结果/去映射）、未匹配成员精简表与「去绑定用户身份」入口（跳转「用户与权限 → 外部身份」）；手动映射页保留原表单与绑定表。根部门/默认归属过滤仍在 API 支持，UI 暂不暴露。组织页对 `channel.company.manage` 角色可见「外部部门同步」，按钮按该权限禁用/启用。
- **模块划分调整（2026-12-15）**：按“对象唯一归属”拆分控制台——「用户与权限」新增「外部身份」Tab（外部用户 ↔ 苍擎账号绑定，从渠道管理移入）；「组织与部门」负责本地部门/成员与外部组织同步映射；「渠道管理」只保留平台接入状态与基础配置；「渠道管理」四个外部平台行的「配置」负责平台企业配置（企业微信/飞书/钉钉公司级自建应用凭据与回调等，微信个人号保留扫码连接与渠道配置）；工具栏「机器人与应用」按钮进入 `RobotsAppsPage`（不单独占左侧菜单），按平台 Tab（企业微信/飞书/钉钉/微信）管理各平台机器人实例的创建/编辑、绑定员工/项目、作用域、授权与启停，新增弹窗按平台展示不同凭据字段。用户所属部门文案明确为「所属部门（苍擎）」，外部部门经同步映射后落到本地部门。

**验证**

- 新增 `tests/test_channel_org_sync.py`（7 用例）：三适配器 MockTransport（部门树、分页、成员多部门、凭据缺失、权限不足、微信不支持）、dry-run 不落库、apply 映射/手工保留/未匹配观察态/审计、重复执行幂等、`remove_stale` 显式移除、自动建部门、部门移动/删除差异与 stale、403 权限与 `channel.company.manage` 角色放行、单用户异常不阻断。
- 产品服务 `pytest tests -q`：**302 passed**；`tests_legacy -q`：**534 passed, 1 skipped**；前端 `pnpm build` 通过。
- **手工验收边界**：真实企业微信/飞书/钉钉凭据联调（与既有企微/飞书/钉钉真实凭据挂起项一致，不在自动化验收内）；真实平台侧部门权限/通讯录字段以各平台后台配置为准。

## 20. P1 主工作区外部会话只读镜像（2026-12-15）

**目标与边界（用户确认）**

- 企业微信等外部平台只是入口，苍擎是会话中心：外部入口消息进入主工作区实时同步展示；用户在苍擎会话中发消息由智能体调用企微工具执行并回复在苍擎。
- 落位规则：绑定项目的外部会话归入对应项目树；未绑定项目的进入「外部会话」分组。
- P1 只做只读镜像：不在工作区向外部会话发送消息、不提供重命名/置顶/分叉/删除，不改渠道入站/出站链路。

**前端（`products/cangqing/console`）**

- 新增 `ExternalSessionPane.tsx`：主面板只读展示外部会话——头部标题（缺省回退「平台 · 单聊/群聊 · chat_id 短码」）、平台/机器人/单聊群聊/企业应用/绑定项目标签与「打开项目」入口；消息区复用主会话样式，拉历史后接 `/api/sessions/{id}/stream` SSE 增量追加，支持刷新；底部固定只读提示；不展示项目文件/团队面板。
- `ChatPage.tsx`：新增外部会话状态与加载（`GET /api/my/sessions`，分页 50、支持「加载更多」、侧栏 15 秒轻量轮询且页面隐藏时暂停）；项目树内合并显示绑定项目的外部会话并按置顶/最近活跃排序；未绑定的进入可折叠「外部会话」分组；搜索覆盖外部会话；本地已读标记（`cq:ext-read:*`）显示未读圆点；打开外部会话时切换主面板，切回项目/项目会话/新建会话时关闭外部视图。

**后端与权限（`products/cangqing/service`）**

- `GET /api/my/sessions`：过滤 `channel <> 'web'` 且 `account_id` 非空（`IS NOT NULL AND <> ''`），避免 PG 中 `account_id` 为空字符串的 web 会话/历史外部会话被当成外部会话返回，导致主工作区把项目会话显示为「控制台对话端」只读镜像（2026-12-15 修复）。
- `GET /sessions/{id}/messages`：外部渠道会话（`channel != 'web'`）即使绑定 `project_id` 也只按 `channel_sessions.session_visible` 判定，项目成员身份不再扩大可见范围（修复绑定项目后的越权边界）。
- 只读护栏：`PATCH/DELETE /sessions/{id}` 拒绝非 web 渠道会话；`ProjectStore.branch_session` 拒绝非 web 渠道会话；`_authorize_web_session(write=True)` 拒绝对外部渠道会话的写入/恢复/分支。
- 外部会话仍不进入项目会话列表（`ProjectStore.list_sessions` 仅返回 `channel='web'`），不影响项目会话统计。

**验证**

- `tests/test_channel_session_visibility.py` 新增 `test_bound_project_channel_session_keeps_channel_visibility`：覆盖绑定项目外部会话的可见性（会话归属人可读、仅项目成员 403、SSE 403）、不进入项目会话列表、控制台改名/删除/分支被拒绝。
- 产品服务 `pytest tests -q`：**310 passed**；`tests_legacy -q`：**533 passed, 1 skipped, 1 failed**（失败为本次改动前既有用例 `test_channels_service.py::test_channel_account_crud_and_identity_binding` 的 `/channel-identities/bind` 权限断言，与本次改动无关）；前端 `pnpm build` 通过。
- P1 未包含：工作区续聊外部会话与回发、群聊发送者/附件元数据（P2 需 migration）、外部入口写操作的跨端审批。
- **排查口径（企微回复「暂无使用权限」）**：入站按 `channel_identity → auth_user/静态账号目录` 解析；外部身份绑定到失效/不存在的本地用户（如旧 `dev` 账号不在当前 `CQ_AUTH_USERS` 且 `auth_user` 无记录）或 `user_id=''` 待绑定时，`permission_denied(channel_account_unauthorized)` 并回复默认「暂无使用权限」。处理：在「用户与权限 → 外部身份」重新绑定到有效目录账号（如 `admin`），或补齐本地用户目录；`scope=company` 也不会绕过身份绑定。

## 21. P2 外部消息元数据与展示补全（2026-12-15）

**数据模型（migration 060，PG + SQLite）**

- `session_message` 新增 `meta TEXT NOT NULL DEFAULT '{}'`（JSON 文本）；`db.CURRENT_VERSION = "060"`，历史消息保持 `{}` 兼容。
- `ProjectStore.append_message` 支持可选 `meta`；`messages()` 返回解析后的 `meta`；`branch_session` 复制消息时一并复制 `meta`；新增 `ensure_session_title`（仅空标题时补写，已有标题不覆盖）。

**入站元数据（`RunnerInbox`）**

- 入站用户消息写入 `meta`：`entry=channel`、`channel`、`chat_type`、`sender_id`、`sender_name`（`channel_identity.display_name` 或原始 sender 名称/ID）、`account_id`、`message_type`、附件列表（`name`/`mime_type`/`size`）。
- 附件消息落库正文使用用户原始文本（附件详情单独进 `meta`），模型侧仍收到 `[用户发送了附件]` 提示；附件单聊/群聊标题：单聊用发送者显示名，群聊优先 `chat_name`（企微机器人运行时补充透传 `sender_name`/`chat_name`），无标题时前端保持「平台 · 单聊/群聊 · chat_id 短码」回退。
- 助手回复 `meta` 记录 `entry=channel` / `channel`。

**消息接口与前端**

- `GET /api/sessions/{id}/messages` 与 per-session SSE `/api/sessions/{id}/stream` 均返回 `meta`（产品层直连 SSE 同步补齐）。
- `ExternalSessionPane`：群聊用户消息显示发送者名称（`sender_name` 优先，回退 `sender_id`）；`meta.attachments` 渲染为附件卡片（文件名、类型、大小）；附件-only 消息不渲染空文本气泡；历史无 `meta` 消息沿用原展示。侧栏会话标题随 `GET /api/my/sessions` 轮询显示联系人名/群名。

**验证**

- `tests/test_channel_session_visibility.py` 新增 2 用例：入站附件/发送者/群名元数据与会话标题落库、消息接口与 SSE 返回 `meta`；渠道权限相关测试 17 passed。
- 产品服务 `pytest tests -q`：**313 passed**；`tests_legacy -q`：**533 passed, 1 skipped, 1 failed**（失败仍为既有无关用例 `test_channels_service.py::test_channel_account_crud_and_identity_binding`）；前端 `tsc --noEmit` 与 `pnpm build` 通过。
- P2 不包含：附件在线预览/下载端点、历史无 `meta` 消息的发送者回填、工作区续聊与外部写操作审批（P3）。

## 22. P3a 工作区续聊外部会话（2026-12-15）

**拍板默认**

- 工作区向外部会话发送的回复**仅保存在苍擎，不回发企业微信**（默认不回发，后续可按账号/会话开开关）。
- 允许发送范围：能查看该外部会话的用户（渠道会话可见性：会话本人 / 账号 owner/manager/member / 管理员），不再要求项目成员身份；仅项目成员但无机器人授权仍不可发。

**后端（与主工作区同一 Core 执行链路）**

- `session_messages` 返回补齐 `id`（消息）与 `channel`（会话来源），供 BFF 判断外部会话；`ProjectStore.messages` 返回消息 `id`。
- BFF `/api/runs`：`project_id` 允许为空；`authorize_session` 对外部渠道会话（`channel` 非空且非 `web`）复用 `/sessions/{id}/messages` 的渠道可见性鉴权，不再强制项目成员校验，未绑定项目也可运行；绑定项目时取会话 `project_id` 作为 Core 执行项目。
- `CangqingKernelExecutor`：允许外部会话无 `project_id` 运行；用户/助手消息落库写 `meta.entry=workspace`（用户消息带 `sender_id/sender_name`）；`project_id` 为空时跳过项目知识库/产物逻辑；执行仍走 `KernelRunner`（`channel="web"`，可调用 `wecom.*` 工具并触发审批中断）。
- 兼容保留 `/channels/web/message|resume` 的外部会话支持（旧链路兜底）；同样保证 `meta.entry=workspace` 与同一会话 `channel/account_id/chat_type` 不变。

**前端（与主工作区同一交互）**

- `api.chat`（Core 路径）支持显式传入 `project_id`（允许空串，供未绑定项目的外部会话）。
- `ExternalSessionPane.tsx`：
  - 发送立即乐观上屏用户消息；走 `api.chat` → `/api/runs` + Core SSE，流式显示助手文本（`onDelta`）；
  - 复用主工作区 `ProcessBlock`（抽到 `ProcessBlock.tsx`）：发送中每秒轮询审计事件展示思考/模型调用/工具调用，完成后把执行链路挂到助手消息；刷新历史也会回放执行链路；
  - 审批确认卡片（Core `approval_required` → `api.resume` 续跑）、停止按钮（Core cancel）；确认卡点击确认/取消后立即收起，动作以「员工已请求人工确认 · 已确认/已取消」折叠进执行链路（`human_confirm` 步骤）并流式续跑；进行中的执行链路固定显示在消息流最下方，不再夹在中间输出之间（主工作区与外部会话一致）；
  - per-session SSE 继续接收企业微信侧新消息，并按消息 id/本地占位去重合并；
  - 输入区提示「仅保存在当前会话，不回发企业微信」。

**验证**

- `tests/test_channel_session_visibility.py` 新增 `test_workspace_can_continue_external_session`：覆盖授权用户在外部会话发消息成功（同一 session 落库、用户/助手 `meta.entry=workspace`、`channel/account_id` 保持）及无机器人授权的项目成员 403；该测试文件 10 passed。
- 产品服务 `pytest tests -q`：**314 passed**；前端 `tsc --noEmit` 与 `pnpm build` 通过。
- **2026-12-16 修复（页面不实时刷新）**：`GET /api/sessions/{id}/stream` 的循环判断原写作 `if once or request.is_disconnected:`（漏了 `await` 与括号，方法对象恒为真），导致 SSE 首轮后立即结束、浏览器 EventSource 反复重连且每次从当前时间重新开始，新消息只能刷新历史看到；改为 `if once or await request.is_disconnected():`，并给 SSE 事件补 `id: <message_id>` 使断线重连可按 `Last-Event-ID` 续传。前端已走 Core 执行链路（乐观上屏 + Core SSE 流式 + 执行链路 `ProcessBlock` + Core 审批续跑）。
- P3a 边界：暂不把工作区回复回发企业微信；外部入口触发的写操作跨端审批（P3b）、附件在线预览/下载（P3c）未做。

## 23. 企微工具改为挂载 vendor Node MCP 工具集（2026-12-15）

**变更**

- 上游原项目复制到 `products/cangqing/vendor/wecom-openclaw-plugin/`（排除 `.git/node_modules/data/dist/.env*`，原目录不动），作为可拆卸的第三方源码副本。
- Node 侧新增极简入口 `src/service/tools-stdio.ts` → `dist/src/service/tools-stdio.js`：仅运行 stdio MCP（`initialize` / `tools/list` / `tools/call`），不启动 HTTP/REST、配置向导、控制台、回调入站、worker 与机器人 WS；凭据/DB 路径由环境变量传入，不写主审计。
- 默认暴露自建应用侧 `app-*` 与只读平台工具 `wecom-resource` / `wecom-capability`；`wecom-setup`、`wecom-action`、`bot-*`、`chat-kf-*` 默认不暴露（可通过 `WECOM_MCP_TOOLS` / `WECOM_MCP_DENY_TOOLS` 调整）。机器人 WS 继续只由苍擎 `WecomChannel` 占用。
- 苍擎新增 `cangqing_product/runtime/wecom/mcp_tools.py`：复用 `McpConnector` 的 stdio 传输（Windows SelectorEventLoop 兼容），按租户惰性启动 Node 子进程；凭据来自 `channel_account(mode=app)` 加密凭据（兼容 `CQ_WECOM_APP_*` 环境变量引导），SQLite 落在 `CQ_DATA_DIR/wecom-mcp/<tenant>/wecom-mcp.db`。
- 生命周期挂到现有渠道账号保存/启停/删除（`app.py`）：仅企业微信自建应用账号启用/更新时同步进程（启动/重启/停止），服务 shutdown 统一回收；未在启动时常驻，也未新增管理接口或控制台页面。
- 工具装配（`builtin_tools.py`）：用 `wecom.<mcp工具名>` 暴露 MCP 工具（如 `wecom.app-oa`），按工具描述 `[scope]` / 动作名判定读写，写操作复用苍擎 `interrupt()` 人工确认；已删除旧的 Python 原生工具实现（`runtime/wecom/tools.py`、`actions.py`、`schedule.py`、`meeting.py`、`meetingroom.py`、`todo.py`、`approval.py`）及对应测试，避免与 Node MCP 工具重复；`client/contacts/crypto/media/message/callback/inbound/settings` 等渠道与通讯录同步所需基础模块保留。

**验证**

- Node `npm ci && npm run build:service` 通过；手工 stdio 冒烟 `initialize` + `tools/list` 返回 22 个工具。
- 苍擎 `tests/test_wecom_mcp_tools.py` 新增 3 用例（凭据映射/指纹、读写判定、读写与审批门），相关测试 **23 passed**；渠道账号/回调测试 **30 passed**。
- 边界：插件内部 L2 待确认动作（`app-message push`、`app-doc batch_upsert`）仍会返回 `CONFIRMATION_REQUIRED`，后续需在 CQ 已确认后自动接续确认；`bot-*`/`chat-kf-*` 暂不暴露；真实企业凭据联调待用户侧验证。

## 24. 会话内企微工具当前用户身份注入（2026-12-16）

**问题**：主工作区会话（`channel=web`）调用企微 MCP 工具时没有当前用户身份，
软件工具要求显式 userid 参数时模型只能反问用户；外部身份绑定
（`admin ↔ LiuJiaHui`）此前只用于外部渠道入站解析。

**原则**：身份只在苍擎侧解析与注入，用于调用 MCP 工具集；Node MCP 插件
（`vendor/wecom-openclaw-plugin`）与 stdio 子进程保持无用户状态的纯工具集，不改动。

**改动（仅苍擎 Python 运行时）**

- `channels/identity.py`：新增 `UserIdentityStore.resolve_local_external(channel, local_user)`，
  用 `user_ref_set` 展开 username ↔ `auth_user.user_id` 后反查 `channel_identity`
  （取最近更新一条）；未绑定/旧库返回 None。
- `kernel/runner/builtin_tools.py`：企微工具装配传入 `db` 与当前 `user_id`。
- `wecom/mcp_tools.py`：`build_wecom_mcp_tools(..., db, user_id)` 解析当前用户绑定的
  企微 userid：
  - 在各企微工具 `description` 追加当前用户企微身份提示（已绑定给出 userid/姓名并要求
    本人语义参数直接使用；未绑定提示先到「用户与权限 → 外部身份」绑定）；
  - 调用前仅对「本人」字段做缺省兜底填充：`app-oa.approval_submit.creator_userid`、
    `app-meeting.meeting_create.admin_userid`、`app-meeting.meeting_list_by_user.userid`；
    不覆盖显式传值，不填 attendees 等面向他人的参数。

**验证**

- `tests/test_wecom_mcp_tools.py` 新增反向映射（username/user_id 两种写法）与工具说明注入/
  本人字段兜底用例；`tests/test_wecom_mcp_tools.py tests/test_wecom_approval_id.py` 8 passed。
- 产品服务 `pytest tests -q`：**317 passed**。

## 25. 外部会话按对话聚合与主工作区统一（2026-12-16）

**问题**
- 外部渠道会话在苍擎侧按 `(channel, chat_id, user_id, employee_id)` 建会话：同一群聊不同发言人、
  同一会话在外部身份重新绑定后都会被拆成多个 session；出站发送也不落会话，无法按对话管理。
- 外部会话视图独立实现简化消息区与输入框，与主工作区能力不一致。

**参照**
- nanobot：会话键 `channel:chat_id`，外部会话按对话窗口聚合。
- OpenClaw：会话键包含 `channel + account + peer`，群聊按群、单聊按联系人。

**后端**

- 新增 migration `062_external_conversation_session.sql`（PG + SQLite，`db.CURRENT_VERSION = "062"`）：
  - 移除旧唯一约束 `session_tenant_chat_uq`（SQLite 重建 `session` 表移除内联唯一约束）；
  - web 会话保留 `(tenant_id, channel, chat_id, user_id, employee_id)` 部分唯一索引；
  - 外部渠道建 `idx_session_conversation (tenant_id, channel, COALESCE(account_id, ''), chat_id)` 查询索引。
- `kernel/runner/sessions.py` `get_or_create_session`：外部渠道按「渠道 + 账号 + chat_id」定位/复用
  会话（账号精确匹配优先，兼容并接管 `account_id` 为空的历史会话）；群聊共享同一会话、身份重新绑定
  不分裂；web 会话保持原用户维度唯一。
- 渠道入站：
  - 微信：消息带 `group_id` 时 `chat_id = group_id`、`chat_type = group`，单聊按发送者；
  - 飞书、钉钉、企微统一产出 `chat_type = single | group`（钉钉 `conversationType=2` 视为群聊）。
- 主动出站落会话：`ChannelOutboxStore` 成功投递后调用
  `kernel/channel_sessions.record_outbound_message`，按渠道/账号/chat_id 创建或复用外部会话并追加
  出站消息（`meta.entry=channel`、`meta.direction=outbound`）；后续该 chat 入站消息继续落入同一会话，
  覆盖控制台主动发送、定时任务推送与重试。

**前端（与主工作区统一）**

- 移除独立 `ExternalSessionPane`，外部会话直接复用 `ChatPage` 主面板状态、消息渲染与输入框：
  - 消息：Markdown 代码块与复制、消息复制、附件卡片、产出文件、执行链路 `ProcessBlock`、人工确认卡片、
    团队过程、处理记录入口；
  - 输入框：草稿持久化、待发送队列/插队、@ 指定员工（含候选人弹层）、附件上传/拖拽/粘贴、项目文件、
    「完全访问」提示、模型与推理等级面板、团队协作开关、发送/停止按钮、流式输出与 Core 审批续跑；
  - 外部会话头部保留会话标签：`外部会话` + 平台 + 机器人账号 + `单聊/群聊` + `企业应用`（按需），
    并保留绑定项目入口；侧栏继续以平台标签/群聊标签标识外部会话。
  - 外部侧新消息继续通过 `/api/sessions/{id}/stream` SSE 实时合并，并按消息 id / 待替换占位去重；
    工作区发送走与项目会话一致的 Core `/api/runs` 链路（`project_id` 可为空）。
- 边界：未绑定项目的外部会话无法上传到项目工作区、打开项目文件或发起团队协作/创建分支（对应按钮置灰/
  隐藏）；绑定项目后与项目会话完全一致。工作区回复仍只保存在苍擎，不回发外部平台（沿用 P3a 口径）。

**验证**

- 新增 `tests/test_external_conversation_sessions.py`（5 用例）：群聊多发言人共享会话、身份重新绑定复用、
  不同会话/不同账号隔离、接管历史无账号会话、web 会话保持用户维度、主动出站创建/复用会话并落消息、
  outbox 投递后落会话；`tests/test_channel_weixin.py` 新增微信群聊 `group_id` 用例。
- 产品服务 `pytest tests -q`：**336 passed**；前端 `pnpm build` 通过。

## 26. 外部渠道会话流式展示与写操作会话内确认（2026-12-16）

**问题**
- 外部平台（企微/微信）触发的一轮对话，控制台只在整轮结束（`RunnerInbox._persist_turn`）
  一次性落用户消息与最终回复，per-session SSE 期间无更新，流式输出与执行链路不可见；
- 外部渠道调用企微写工具时 `_confirm_write` 直接返回 `CONFIRMATION_REQUIRED`（「写操作需在
  控制台会话中人工确认；当前渠道暂不支持确认卡片」），模型只能回复用户无法创建，用户也无法在
  当前外部会话内完成确认。

**后端改动**
- `ProjectStore.append_message` 返回消息 id，新增 `update_message`（更新同一条 `session_message`
  正文/meta，不改 `created_at` 与排序）。
- `RunnerInbox` 外部渠道：提前解析/创建会话（与 `KernelRunner` 同一会话键）并**先落用户消息**；
  助手回复经 `model_observer` 增量写入同一条消息（`meta.streaming=true`，默认 300ms 节流，
  环境变量 `CQ_CHANNEL_STREAM_PERSIST_INTERVAL_MS` 可调），收尾更新为最终正文并去掉
  `streaming` 标记；失败只告警不影响模型与出站。企微 `reply_stream` 行为不变。
- `GET /api/sessions/{id}/stream`：查询补 `ORDER BY created_at, id`，按「消息 id → 内容+meta 快照」
  去重，已推送消息内容变化时按同一 id 再次推送；`Last-Event-ID` 仅跳过首次回放。
- 人工确认：`wecom/mcp_tools.py::_confirm_write` 不再按渠道直接拒绝，所有渠道统一走
  `interrupt()`；`KernelRunner.pending_interrupts(session_id)` 查询挂起中断；
  `kernel/runner/confirm.py` 提供确认/取消关键词分类与确认提示拼装。
  - 外部渠道写操作中断后，`RunnerInbox` 把中断载荷转成**简洁中文摘要**发回渠道（不暴露
    内部工具名与原始 JSON，如 `请确认是否创建企业微信日程「开会」？` + `• 时间 / 参与人 /
    提醒 / 备注` 行 + `回复「确认」继续执行，或回复「取消」放弃。`）；摘要由
    `confirmation.summarize_confirmation` 生成，日程/会议等已知结构输出友好字段，未知结构走
    通用字段兜底。
  - 下一轮入站消息为确认/取消关键词时调用 `runner.resume(session_id, "确认"/"取消", channel=渠道)`
    续跑同一会话（并补写 `message_in` 审计，payload 带 `confirmation=true`）；其他内容返回
    「当前有待确认的操作：…，请先回复「确认」继续执行或「取消」放弃」，不触发新模型轮次。
  - 控制台回复同样续跑：`CangqingKernelExecutor` 在 `resume is None` 时先查挂起中断，回复
    「确认」/「取消」走 `runner.resume(..., channel="web")`，其他内容直接回提醒（不调模型）。
  - 外部确认提示落库时 `session_message.meta` 带 `kind=confirmation_request` 与
    `confirmation:{heading, lines}`，供控制台渲染确认卡片。
- 写操作取消后工具向模型返回 `CONFIRMATION_REQUIRED`（未确认，未执行）；确认后才调用企微接口。

**前端改动（`products/cangqing/console`）**
- 外部会话 SSE 合并改为按消息 id 就地更新（同一 id 内容/meta 变化即刷新），不再丢弃更新事件；
  「我的机器人」会话弹窗同步支持。
- 外部会话收到渠道入站用户消息时启动执行链路轮询（`ProcessBlock`「正在处理」实时步骤），
  助手最终消息（`meta.streaming !== true`）到达后收尾并把本轮步骤挂到该助手消息下；
  流式正文出现时执行链路自动收起（与主工作区一致）。
- 控制台侧确认提示渲染为确认卡片（标题 + 摘要行 + 「确认并继续 / 取消」按钮），按钮走
  工作区 `/api/runs` 续跑；外部平台侧仍为文本确认（微信个人号/企微机器人当前无交互卡片能力），
  文案已去除工具名与原始 JSON。

**验证**
- 新增 `tests/test_channel_stream_confirm.py`（4 用例）：确认辅助函数、用户消息先落库+助手流式
  同 id 更新+收尾去 streaming 标记、渠道内确认续跑/提醒/取消与审计；`test_wecom_mcp_tools.py`
  改写外发写操作门为新行为（确认后执行、取消不执行）；`test_channel_session_visibility.py`
  新增 SSE 流式消息更新用例；`test_kernel_e2e.py` 新增 `pending_interrupts` 中断/恢复用例；
  `test_cangqing_core_executor.py` 新增控制台回复确认/提醒用例。
- 产品服务 `pytest tests -q`：**377 passed**；前端 `pnpm build`（`tsc --noEmit` + vite）通过。
- `tests_legacy -q`：**537 passed, 1 skipped, 1 failed**（失败为既有无关用例
  `test_channels_service.py::test_channel_account_crud_and_identity_binding` 的权限断言）。
- 边界：工作区确认/取消后的回复仍只保存在苍擎、不回发外部平台（沿用 P3a）；插件内部 L2 待确认动作
  （`app-message push`、`app-doc batch_upsert`）仍需后续自动接续确认，本轮未改 vendor。


## 1. 运行可观测（谁在跑、花了多少、卡在哪）
场景 A：运行失败后定位问题 用户反馈“刚才那单没跑通”。管理员打开运行链路，看到模型步和工具步：`kb.search` 成功，`skill.run` 报错并带错误摘要，不再需要翻聊天记录猜原因。

场景 B：查看成本与用量 月底/项目复盘时看板：运行数、Token 总量、平均/P95 延迟、工具失败率；回答“这个员工这周调了多少次模型、哪些工具最慢最常失败”。

场景 C：向客户/领导证明执行过程 验收或审计时点开某次运行「查看链路」：从开始到结束每一步、工具调用、耗时、Token 都可见；还能导出 OTel JSON 导入公司现有监控平台。

场景 D：核对是否有异常调用 排查“为什么突然慢/贵/失败多”时，对比成功与失败 trace 的 span 差异，判断是模型慢、工具超时还是外部接口出错。

## 2. 审核队列（需要人拍板时停下来等人）
场景 A：Agent 执行高风险动作前要确认 员工在对话中要“删除项目文件 / 发群消息 / 提交审批”等关键动作，调用`human_review.ask` 暂停并生成待审任务；管理员在「审核队列」看到待审、选择方案并提交，运行才继续；拒绝必须写原因，记录谁在何时批/拒。

场景 B：多方案选择（不只是通过/拒绝） Agent 不确定用哪种处理方式时，发起“方案 A / 方案 B / 其他自由输入”卡片式问题；多问题审批还能分项回答，例如“选模板 + 填参数”。

场景 C：集中处理待审，不翻聊天记录 多个会话同时卡在等待人工确认时，管理员在审核队列一处看到所有 pending、等待时长，批量提交或拒绝；超时未处理的可以一键关闭，避免长期挂起。

场景 D：留痕追责 事后查“这个操作谁批的、为什么拒绝”，审核记录带审核人、时间、选项、原因，并写入审计事件流。

## 3. 评测中心（改完东西，怎么证明没变差）
场景 A：换模型/改提示词前回归 准备 20 条真实业务问答样本；改提示词或换模型后点「运行评测」，报告显示通过率 85%，基线 90%（↓5%），并列出哪几条样本变差了，决定是否上线。

场景 B：知识库调整后验效果 切了新切分/重排/嵌入模型后跑 RAG 评测集，看`recall@5` 、`citation_acc` 、`faithfulness` 是否提升，而不是凭感觉说“好像准了”。

场景 C：技能/工作流改动验收 新增或修改技能后，用对应评测集跑一遍，确认期望输出仍满足规则；评分规则支持必含关键词、禁用词、正则、JSON 字段等。

场景 D：发版门禁与交付证据 给评测集设最低通过率（如 80%），不达标报告标红「门禁未通过」；报告带模型、提示词版本、知识库版本和延迟/成本，可直接作为版本发布或客户验收的依据。

场景 E：收集问题样本持续积累 把线上失败案例/人工修正案例加进评测集，下次改动前自动重跑，防“以前能做好、现在变差”。