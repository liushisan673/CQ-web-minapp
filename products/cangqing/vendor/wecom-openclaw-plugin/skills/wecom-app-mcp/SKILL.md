---
name: wecom-app-mcp
description: 企业微信「自建应用」通道 MCP 工具集，覆盖文档、表格、智能文档、智能表格、文档权限、邮件、日程、会议、会议室、通讯录、待办、审批、打卡、汇报、人事，以及应用消息发送。用户要求操作企业微信自建应用侧的数据、组织信息或给员工/群聊发消息时使用。不用于智能机器人通道（bot-*）与微信客服（chat-kf-*）。
---

# 企业微信自建应用 MCP 技能

本技能挂载企业微信能力服务（MCP server：`wecom-capability-service`）中所有 **app-plane** 工具，共 24 个。

## 1. 调用协议

- 所有工具统一入参：`{ "action": "<动作名>", "payload": { ... } }`。
- 工具名固定，动作名见工具描述里的 `action` 枚举；字段级说明也在工具描述中。
- 只通过 MCP 工具调用，禁止用 HTTP、curl、CLI 绕过服务端校验与审计。
- 失败返回 JSON：`code` / `message` / `details`。常见错误：
  - `FORBIDDEN_SCOPE`：调用方缺少该 action 的 scope，不要重试，提示管理员补权限。
  - `*_UNAVAILABLE`：服务端未配置对应应用客户端，提示检查部署配置。
  - `INVALID_REQUEST`：参数缺失或格式错误，按 `message` 修正后重试一次。

### 1.1 接入配置（MCP）

- HTTP 方式：`POST {WECOM_SERVICE_BASE_URL}/mcp`，JSON-RPC 2.0，请求头 `Authorization: Bearer <token>`。
- stdio 方式：`npm run service:mcp -- --caller <callerId>`（本地 Agent 使用）。
- token 的 scopes 决定哪些 action 可用；接入后先 `tools/list` 确认可见工具，再调用 `wecom-capability.get` 自检通道状态。
- 如果 `tools/list` 里缺少某个 `app-*` 工具，说明服务端未注入对应客户端，先检查部署配置，不要改用其他工具绕过。

## 2. 身份平面约束

- 本技能只操作 **app-plane**（自建应用）。
- app-plane 的 `doc_id`、`page_id` 不要传给 `bot-*` 工具；跨平面先用 `wecom-resource` 的 `resolve` 拿到带 `plane` 的句柄。
- 不确定文档/群/人属于哪个平面时，先 `wecom-resource.resolve`，不要猜。
- 微信客服会话不在本技能范围，使用 `chat-kf-*` 工具。

## 3. 工具索引（24 个）

### 文档与权限

| 工具 | 用途 | 主要 action | scope |
|---|---|---|---|
| `app-doc` | 文档创建/读取/更新、附件上传、表单、导入 | create、get_base_info、read、update、rename、delete、share、upload_image、upload_file、form_* | doc.read / doc.write |
| `app-sheet` | 表格属性与区域读写 | get_properties、get_range、update | doc.read / doc.write |
| `app-smartpage` | 智能文档页面/区块、发布、导出 | get_page_hierarchy、add_page、update_page、add_blocks、list_blocks、export、publish | doc.read / doc.write |
| `app-smartsheet` | 智能表格子表/视图/字段/记录、SQL、图表、Webhook | get_sheets、get_fields、get_records、add_records、update_records、query_records、upsert_record、describe、batch_upsert、webhook_* | smartsheet.read / smartsheet.write |
| `app-permission` | 文档与智能表格权限 | get_auth、update_join_rule、update_members、update_safety、smartsheet_*_priv/rule | doc.read / doc.write / smartsheet.read / smartsheet.write |

### 邮件

| 工具 | 用途 | 主要 action | scope |
|---|---|---|---|
| `app-email` | 收发邮件、会话组、公共邮箱、账户设置 | send_mail、send_schedule_mail、send_meeting_mail、list_inbox、read_mail、group_*、publicmail_*、useroption_*、mail_newcount | email.read / email.write |

### 日程、会议、会议室

| 工具 | 用途 | 主要 action | scope |
|---|---|---|---|
| `app-schedule` | 日历与日程管理 | calendar_create/update/get/delete、schedule_create/update/list/get/cancel、schedule_add/del_attendees | schedule.read / schedule.write |
| `app-meeting` | 预约会议 | meeting_create、meeting_update、meeting_cancel、meeting_get_info、meeting_list_by_user | meeting.read / meeting.write |
| `app-meetingroom` | 会议室与预定 | meetingroom_add/list/edit/delete、booking_book、booking_book_by_schedule、booking_book_by_meeting、booking_cancel、booking_get | meetingroom.read / meetingroom.write |

### 通讯录

| 工具 | 用途 | 主要 action | scope |
|---|---|---|---|
| `app-Contacts-users` | 成员管理 | user_create、user_get、user_update、user_delete、user_list_simple/detail、user_get_userid_by_mobile/email | directory.read / directory.write |
| `app-Contacts-department` | 部门管理 | department_create/update/delete、department_list、department_simple_list、department_get | directory.read / directory.write |
| `app-Contacts-tag` | 标签管理 | tag_create/update/delete/get/list、tag_add_users、tag_delete_users | directory.read / directory.write |
| `app-Contacts-batch` | 批量同步/替换 | batch_sync_user、batch_replace_user、batch_replace_department、batch_get_result | directory.write |
| `app-Contacts-export` | 导出 | export_simple_user、export_user、export_department、export_tag_user、export_get_result | directory.read |

### 办公

| 工具 | 用途 | 主要 action | scope |
|---|---|---|---|
| `app-todo` | 待办查询与更新 | todo_get、todo_update | todo.read / todo.write |
| `app-oa` | 审批 | approval_template_get、approval_submit、approval_list、approval_detail | approval.read / approval.write |
| `app-checkin` | 打卡规则、记录、报表、排班 | checkin_corp_rules、checkin_user_rules、checkin_records、checkin_daily_report、checkin_monthly_report、checkin_schedule_*、checkin_rule_* | checkin.read / checkin.write |
| `app-report` | 汇报记录与统计 | report_record_list、report_record_detail、report_stat_list | report.read |
| `app-hr` | 人事花名册 | hr_fields_get、hr_staff_get、hr_staff_update | hr.read / hr.write |

### 消息与平台

| 工具 | 用途 | 主要 action | scope |
|---|---|---|---|
| `app-message` | 应用侧消息能力 | send_media、send_card、upload_media、push | message.send / media.write / message.push |
| `wecom-message` | 跨通道路由（app/bot/kf 自动选择） | send、reply、send_to_user、send_to_chat、reachability_check | message.send |
| `wecom-resource` | 资源解析、台账列表、会话目录、别名 | resolve、list、conversations_list、alias_set、alias_list、alias_delete | 公共 / directory.read / admin.manage |
| `wecom-action` | 待确认操作 | list、mine、mine_status、confirm、cancel | admin.manage / action.read |
| `wecom-capability` | 能力与通道可用性 | get | 公共 |

## 4. 常用流程

### 4.1 读取或修改文档

1. 用户给链接或标题：`wecom-resource.resolve`（`doc_url` / `doc_id` / `keyword`）。
2. 读内容：`app-doc.read` 或 `app-sheet.get_range` / `app-smartsheet.describe`。
3. 写内容：先读再写；`app-doc.update` 传 `requests`，`app-sheet.update` 传 `requests`。
4. 新建：`app-doc.create`（`doc_type`：3 文档、4 表格、10 智能表格、11 智能文档）。
5. 附件：`app-doc.upload_file` / `upload_image`。

### 4.2 智能表格

1. `app-smartsheet.get_sheets` 拿子表。
2. `app-smartsheet.get_fields` 拿字段定义。
3. 简单查询用 `query_records`（`sheet_title` + `filter`/`sort`/`limit`）。
4. 单条写入用 `add_records` / `update_records`；批量写入用 `batch_upsert`（L2，返回 `CONFIRMATION_REQUIRED`）。
5. 复杂只读 SQL 查询属于机器人平面（`bot-smartsheet` 的 `records_query_submit` / `records_query_query`）；自建应用侧用 `query_records` 或 `get_records` + `filter`。

### 4.3 发消息

- 回复已有会话：`wecom-message.reply`，`payload.conversation_key` 用入站事件里的原值。
- 主动单人：先 `wecom-resource.resolve`（`alias_type=user`）拿 `userid`，再 `wecom-message.send_to_user`。
- 主动群聊：先 `resolve`（`alias_type=chat`）拿 `chat_id`，再 `wecom-message.send_to_chat`；解析不到时用 `wecom-resource.alias_set` 登记别名。
- 应用卡片：`app-message.send_card`（`template_card` 必填 `card_type`）。
- 发送媒体：先用 `app-message.upload_media` 拿 `media_id`，再 `app-message.send_media`。
- L2 群发：`app-message.push` 返回 `CONFIRMATION_REQUIRED` 与 `action_id`，**不会直接发送**；管理员用 `wecom-action.confirm` 确认后才执行。

### 4.4 会议与会议室

- 预约会议：`app-meeting.meeting_create`；变更/取消用 `meeting_update` / `meeting_cancel`。
- **创建/修改会议的参会人字段是 `attendees`（对象 `{userid: []}`），不是 `invitees`。**
- **取消会议前先确认平面与 ID 来源 [REQUIRED]**：`app-meeting` 只能操作本应用创建的会议；`meetingid` 必须是 `meeting_create` 返回的字符串，**不是 9 位会议号，也不能用日程里的 `meeting_id`**。ID 丢失或不确定时，先 `wecom-resource.resolve`（`type=meeting`）按会议名称从创建台账取回；若命中 `plane=bot`，改用 `bot-meeting.meeting_cancel`。接口报 90602 时服务会按台账自动尝试转机器人平面取消，仍失败会返回 `plane` / `suggested_tool`，按提示路由，不要拿同一个 ID 反复重试。
- 会议室查询与预定：先 `app-meetingroom.meetingroom_list`，再 `booking_book`；按日程/会议预定用 `booking_book_by_schedule` / `booking_book_by_meeting`。

### 4.5 审批

1. `app-oa.approval_template_get` 拿 `template_id` 与控件定义。
2. `app-oa.approval_submit` 按 `apply_data.contents[]` 组装表单，`creator_userid` 必须是应用可见范围内的成员。
3. 查询用 `approval_list`（时间跨度 ≤31 天，单次 ≤100）与 `approval_detail`。

### 4.6 查本服务创建过的资源

- 用户问“建过哪些日历 / 日程 / 会议 / 文档 / 待办”时，用 `wecom-resource.list`，不要猜 ID。
- **按名称定位已创建的日历 / 日程 / 会议 [REQUIRED]**：官方没有「列出我所有日历」的接口，`schedule_list` 必须带 `cal_id`、`calendar_get` 必须带 `cal_id_list`，缺 ID 时不要直接判定“无法定位”。先 `wecom-resource.resolve`（`keyword` / `title`，可加 `type=calendar|schedule|meeting`）查创建台账，命中返回 `external_id`（日程/会议同时返回 `parent_id` 日历句柄），再把 `external_id` 传给 `app-schedule.schedule_get` / `schedule_cancel` / `schedule_update` 等动作。取消、改期、查详情都走这条兜底，不要因缺少 cal_id 而中止。
- `payload.plane` 可选 `app`（自建应用）/ `bot`（智能机器人），不传则两个平面都返回。
- `payload.type` 可选：`doc`、`sheet`、`smartpage`、`smartsheet`、`calendar`、`schedule`、`meeting`、`meetingroom`、`booking`、`mail_group`、`public_mail`、`todo`。
- 日程要下钻：先 `type=calendar` 拿 `external_id`，再用 `parent_id=<cal_id>` 查 `type=schedule`。
- 默认返回本服务所有调用方创建的资源（自建应用与智能机器人拆成两个智能体也能互相看到）；`caller=me` 只看自己创建的资源。服务端若开启 `WECOM_RESOURCE_LEDGER_SHARED=false`，则按调用方隔离，`caller=all` 需要 `admin.manage`。
- 用户只说文档名时不用先列清单：`wecom-resource.resolve`（`keyword` / `title`）会同时查本地引用索引与台账，命中台账时返回 `source: "ledger"`、`external_id` / `doc_id`、`plane`，可直接拿句柄执行读写。
- 台账只包含**本服务创建成功**的资源；用户在企微客户端里手动创建的、或服务上线前就存在的，查不到——这时如实说明，不要编造。

## 5. 关键约束

- 所有时间字段用 Unix 秒；分页用 `cursor` / `limit`，不要假设一次能取全量。
- 日程与会议的部分 ID 可以省略：服务端配置了 `WECOM_DEFAULT_CAL_ID` / `WECOM_DEFAULT_MEETING_ADMIN_USERID` 时会自动补齐，响应里带 `injected_from: "config"` 表示用了默认值；显式传参优先，不会被覆盖。
- `doc_id`、`userid`、`chat_id`、`action_id` 等内部标识不要直接展示给用户。
- 写操作前先读当前状态；删除、权限变更、批量写入属于高风险，先向用户确认。
- L2 操作只能返回待确认，不要尝试绕过确认流程。
- 不要编造 ID、链接或执行结果；接口失败如实转达 `message`。
- 跨平面（app/bot）混用会导致资源找不到，先 `wecom-resource.resolve` 判定 `plane`。
