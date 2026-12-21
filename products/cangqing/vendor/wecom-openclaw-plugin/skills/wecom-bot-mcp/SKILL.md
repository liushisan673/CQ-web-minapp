---
name: wecom-bot-mcp
description: 企业微信「智能机器人」通道 MCP 工具集，覆盖机器人文档、表格、智能文档、智能表格、文档权限、邮件、日程、待办、会议，以及机器人消息发送。用户要求通过智能机器人操作企微文档/表格、查询日程会议、管理待办、收发机器人邮件或向单聊/群聊发消息时使用。不用于自建应用通道（app-*）与微信客服（chat-kf-*）。
---

# 企业微信智能机器人 MCP 技能

本技能挂载企业微信能力服务（MCP server：`wecom-capability-service`）中所有 **robot/bot-plane** 工具，共 14 个。

## 1. 调用协议

- 所有工具统一入参：`{ "action": "<动作名>", "payload": { ... } }`。
- 工具名固定，动作名见工具描述里的 `action` 枚举；字段级说明也在工具描述中。
- 只通过 MCP 工具调用，禁止用 HTTP、curl、CLI 绕过服务端校验与审计。
- 失败返回 JSON：`code` / `message` / `details`。常见错误：
  - `FORBIDDEN_SCOPE`：缺少该 action 的 scope，不要重试，提示管理员补权限。
  - `*_UNAVAILABLE`：服务端未配置机器人通道客户端，提示检查 `WECOM_DOC_ROBOT_APIKEY`、机器人邮件/日程/会议配置。
  - `INVALID_REQUEST`：参数缺失或格式错误，按 `message` 修正后重试一次。

### 1.1 接入配置（MCP）

- HTTP 方式：`POST {WECOM_SERVICE_BASE_URL}/mcp`，JSON-RPC 2.0，请求头 `Authorization: Bearer <token>`。
- stdio 方式：`npm run service:mcp -- --caller <callerId>`（本地 Agent 使用）。
- token 的 scopes 决定哪些 action 可用；接入后先 `tools/list` 确认可见工具，再调用 `wecom-capability.get` 自检通道状态。
- 如果 `tools/list` 里缺少某个 `bot-*` 工具，说明服务端未注入对应机器人客户端，先检查部署配置，不要改用 `app-*` 工具绕过。

## 2. 身份平面约束

- 本技能只操作 **robot/bot-plane**（智能机器人）。
- 机器人文档使用文档 URL（`s3_...`）或 robot-plane 的 `doc_id`；**不要**把 app-plane 的 `doc_id` 传进来。
- 不确定资源属于哪个平面时，先 `wecom-resource.resolve`，按返回的 `plane` 选择工具。
- 群名/姓名解析统一走 `wecom-resource`，不要自行构造 `chat_id`。
- 通讯录**管理**（增删改成员、部门树遍历、批量同步）只存在于自建应用平面（`app-*`），本技能不提供；但**只读找人**能力是有的：`bot-contacts.users_search` 可按姓名/拼音/英文名/别名搜索成员，返回 `userid`、`name`、`email`、部门与职务，用于发邮件、约日程、加待办等。
- **身份与读写边界 [CRITICAL]**：机器人以「授权真人用户」身份执行；多人使用默认共享创建者权限，也就是**创建者身份**。读 / 查 / 下载：该授权用户的数据可读；写 / 改：仅 `doc` / `sheet` / `smartsheet` / `smartpage` 四类文档允许跨身份，其他品类（邮件、日程、会议、待办、微盘等）只能修改/删除**机器人自己创建**的数据。新建类操作（发邮件、建日程/会议/待办）以授权用户身份发起。**“能读到”不等于“能改/删”**：取消创建者手动创建的会议/日程可能因 ID 不属于机器人而失败（如 90602），此时应提示由创建者本人在客户端操作。

## 3. 工具索引（14 个）

### 文档与权限

| 工具 | 用途 | 主要 action | scope |
|---|---|---|---|
| `bot-doc` | 机器人文档创建/读取/编辑、导入、媒体 | create、rename、search、read_markdown、create_with_content、append_markdown、overwrite_markdown、import_submit、import_query、media_upload、media_download | doc.read / doc.write |
| `bot-sheet` | 表格读取与写入 | get、create、read_markdown、read_range_submit、read_range_query、update_range、append_row、add_subsheet、delete_subsheet、import_submit、import_query | doc.read / doc.write |
| `bot-smartpage` | 智能文档页面与区块 | create、read_pages、read_blocks、add_page、delete_page、append_markdown、overwrite_markdown、update_pages、update_blocks_mdx、import、import_submit、import_query、upload、databases | doc.read / doc.write |
| `bot-smartsheet` | 智能表格子表/视图/字段/记录/图表/SQL | get、get_sheets、get_fields、get_records、add_records、update_records、query_records、upsert_record、describe、batch_upsert、records_query_submit、records_query_query、charts_*、op | smartsheet.read / smartsheet.write |
| `bot-permission` | 文档成员与加入规则 | add_members、rules_update | doc.write |

### 邮件

| 工具 | 用途 | 主要 action | scope |
|---|---|---|---|
| `bot-email` | 机器人邮件收发 | mail_search、mail_get、mail_send、media_upload、media_download | email.read / email.write |

### 日程、会议

| 工具 | 用途 | 主要 action | scope |
|---|---|---|---|
| `bot-schedule` | 日程与会议室/忙闲 | calendar_schedules_create/update/get/list/search/cancel、calendar_schedules_free_list、meeting_rooms_search、meeting_rooms_buildings_list | schedule.read / schedule.write |
| `bot-meeting` | 会议全生命周期 | meeting_create、meeting_update、meeting_cancel、meeting_get、meeting_list、meeting_search、meeting_original_get、meeting_rooms_search、meeting_rooms_buildings_list、calendar_schedules_free_list | meeting.read / meeting.write |

### 待办、消息与平台

| 工具 | 用途 | 主要 action | scope |
|---|---|---|---|
| `bot-todo` | 待办管理 | todo_create、todo_list、todo_get、todo_update、todo_finish、todo_delete | todo.read / todo.write |
| `bot-contacts` | 通讯录成员搜索 | users_search（keywords 最多 10 个，支持姓名/拼音/英文名/别名；search_mode=list 返回全量名单） | directory.read |
| `bot-message` | 机器人消息 | send（文本/模板卡片）、send_media | message.send |
| `wecom-message` | 跨通道路由（app/bot/kf 自动选择） | send、reply、send_to_user、send_to_chat、reachability_check | message.send |
| `wecom-resource` | 资源解析、台账列表、会话目录、别名 | resolve、list、conversations_list、alias_set、alias_list、alias_delete | 公共 / directory.read / admin.manage |
| `wecom-action` | 待确认操作 | list、mine、mine_status、confirm、cancel | admin.manage / action.read |
| `wecom-capability` | 能力与通道可用性 | get | 公共 |

## 4. 常用流程

### 4.1 读取或编辑机器人文档

1. 用户给文档链接或标题：`wecom-resource.resolve`（`doc_url` / `doc_id` / `keyword`）。
2. 读内容：`bot-doc.read_markdown`（或 `search` 找文档）。
3. 新建：`bot-doc.create_with_content`；追加/覆盖：`append_markdown` / `overwrite_markdown`。
4. 附件或图片：先 `bot-doc.media_upload`，拿到 `media_id` 后在编辑 payload 中引用。
5. 文件导入：`bot-doc.import_submit` → `bot-doc.import_query`。

### 4.2 表格

- 读取：`bot-sheet.get` 或 `read_markdown`；大范围用 `read_range_submit` → `read_range_query`。
- 写入：`update_range`（按区域覆盖）或 `append_row`（追加行）。
- 结构：`create`、`add_subsheet`、`delete_subsheet`。
- 导入：`import_submit` → `import_query`。

### 4.3 智能表格

1. `get_sheets` 拿子表，`get_fields` 拿字段。
2. 简单查询：`query_records`（`sheet_title` + `filter`/`sort`/`limit`）。
3. 单条写入：`upsert_record`（带 `record_id` 为更新，否则新增）。
4. 批量写入：`batch_upsert`（L2，返回 `CONFIRMATION_REQUIRED`）。
5. 复杂只读 SQL：`records_query_submit` → `records_query_query`。
6. 结构/视图/图表：`add_sheet`、`add_view`、`add_fields`、`charts_*`；高级操作用 `op`。

### 4.4 邮件

- **邮件身份 [REQUIRED]**：以接口返回的 `extra_identity_context` 中「授权真人用户」为准（不要展示其中的 userid）。官方 API 模式机器人若配置为**多人使用**，默认权限模式是**共享创建者权限**：所有可使用成员共用创建者身份，`mail_search` / `mail_get` 读写的是**创建者本人邮箱**，不是每个使用者各自的邮箱；也需要按创建者的数据权限判断可读范围。要让每个人用自己邮箱，只能各自使用单独创建/单独授权的机器人，不能靠同一个多人机器人按人切换。
- **多人授权 [REQUIRED]**：「使用权限设置 → 可使用的成员」支持一次选多个成员/部门/标签，多人都能用这个机器人；但这只是**使用范围**，不等于拥有多个邮箱身份。「可使用权限」（消息、邮件、文档、待办、日程、会议、微盘、通讯录、用户信息）是对机器人整体授权，不是按成员分别授权。
- **邮件查询时间窗口 [REQUIRED]**：`mail_search` 仅支持**当前时刻前后 7 天**；不传时间时默认也是最近 7 天。超出会报 680220，需缩短范围并告知用户更早邮件请到邮箱客户端查看。
- **收件人解析 [REQUIRED]**：用户只给姓名时，先 `bot-contacts.users_search`（`keywords=[姓名]`）拿 `userid` 与 `email`，**不要向用户索要邮箱、也不要声称不能查通讯录**。`mail_send` 的 `to/cc/bcc` 支持 `{emails[], userids[]}`：优先填 `emails`，用户没有邮箱时把 `userid` 填进 `userids` 投递，不得以“没有邮箱”为由拒绝发送。
- 搜索：`bot-email.mail_search`（时间、关键词、发件人、附件等过滤）。
- 读取：`mail_get`（`mail_ids`）。
- 发送/回复/转发：`mail_send`（`to/cc/bcc`、`subject`、`content`，回复用 `reply`，转发用 `forward`）。
- 附件：`media_upload` 拿 `media_id`，信件里引用；`media_download` 取附件。

### 4.5 日程与会议

- 日程：`bot-schedule.calendar_schedules_create/update/get/list/search/cancel`。
- **按名称定位已创建的日历 / 日程 / 会议 [REQUIRED]**：官方没有「列出我所有日历」的接口，`calendar_schedules_list` 必须带 `calendar_id`；缺 ID 时不要直接判定无法定位，先 `wecom-resource.resolve`（`keyword` / `title`，可加 `type=calendar|schedule|meeting`）查创建台账，命中返回 `external_id`（日程/会议同时返回 `parent_id` 日历句柄），再传给 `calendar_schedules_get` / `calendar_schedules_cancel` / `calendar_schedules_update`。取消、改期、查详情都先走这条兜底。
- 忙闲：`calendar_schedules_free_list`。
- 会议室：`meeting_rooms_search`、`meeting_rooms_buildings_list`。
- 会议：`bot-meeting.meeting_create/update/cancel/get/list/search`；历史会议用 `meeting_original_get`。
- **会议 ID 平面隔离 [REQUIRED]**：`bot-meeting` 的 `meeting_id` 是 `mt` 前缀长串，与自建应用 `app-meeting` 的 `meetingid` 不是同一 ID 空间；取消/更新前先确认会议由哪个平面创建（`wecom-resource.resolve`，`type=meeting`，看返回的 `plane`）。`meeting_code` 只是入会号码，任何 cancel 接口都不接受。跨平面传 ID 会报 90602。
- 说明：会议室与忙闲动作在 `bot-schedule` 和 `bot-meeting` 中都存在，这是官方分类；按当前任务所属类别调用，不要跨类替换。
- 查“本服务建过哪些资源”：`wecom-resource.list`（平台工具，app/bot 共用）。`plane` 可筛 `app` / `bot`，不传则两个平面都返回；默认也跨调用方共享（拆分部署的两个智能体能互相看到），`caller=me` 只看自己；台账只记录**本服务创建成功**的资源，企微客户端里手动创建或服务上线前就存在的不在其中。
- 只给文档名时不用先列清单：`wecom-resource.resolve`（`keyword` / `title`）会同时查本地引用索引与台账，命中台账时返回 `source: "ledger"`、`doc_id`、`plane`，可直接拿 `doc_id` 执行读写。

### 4.6 待办

`todo_create` → `todo_list` / `todo_get` → `todo_update` / `todo_finish` / `todo_delete`。

### 4.7 通讯录找人

- 按姓名、拼音、英文名或别名搜人：`bot-contacts.users_search`，`payload.keywords` 传关键词数组（最多 10 个，OR 关系）。
- 默认只返回最相关候选；用户明确要“全部同名 / 完整名单”时才加 `payload.search_mode = "list"`。
- **是按关键词搜索，不是导出整个企业通讯录**：必须提供 `keywords`；`search_mode=list` 只返回该关键词的全量命中，不能无关键词拉全公司成员名单。
- 返回 `users[]`（userid、name、alias、email、position、departments）；`hint` 非空时说明结果被截断。**这是按姓名拿邮箱的正规入口，不要以“机器人通道没有通讯录”为由让用户手填邮箱。**
- 只能查到机器人授权用户可见范围内的成员；需要应用侧通讯录管理（增删改、按部门列）时交给自建应用智能体。

### 4.8 发消息

- 单聊：`bot-message.send`，`chat_id` 传企微 `userid`，`chat_type=single`。
- 群聊：`chat_id` 传群 `chatid`，`chat_type=group`；只有群名时先 `wecom-resource.resolve`。
- 文本按 markdown 发送；卡片用 `card`（必填 `card_type`）。
- 媒体：`bot-message.send_media`（服务端先上传再发送）。
- 统一路由/回复：`wecom-message.reply`、`wecom-message.send_to_user`、`wecom-message.send_to_chat`；发送前可 `reachability_check`。
- L2 群发：`app-message.push` 属于自建应用平面，机器人平面不提供群发；需要跨通道时用 `wecom-message` 并遵守对应权限。

## 5. 关键约束

- 机器人文档用 `s3_` 链接或 robot-plane 句柄，不要混用 app-plane 的 `doc_id`。
- `chat_id`、`userid`、`doc_id`、`media_id`、`action_id` 不要直接展示给用户。
- 写操作前先读；删除页面/子表/字段、批量写入属于高风险，先向用户确认。
- `batch_upsert` 等 L2 操作只返回待确认，不要自行确认。
- 分页、导出等上限按各 action 描述执行；结果不全时明确告知。
- 不要编造 ID、链接或执行结果；失败如实转达 `message`。
- 通讯录**管理**（增删改成员、部门树、批量同步）、审批、打卡、汇报、人事请转自建应用智能体处理；**按姓名找人/查邮箱用 `bot-contacts.users_search`，不要转交、也不要让用户手填邮箱**。
