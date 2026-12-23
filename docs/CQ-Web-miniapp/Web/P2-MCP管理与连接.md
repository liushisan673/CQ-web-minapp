# P2 · MCP 管理与连接

> 元数据：状态=规划（未开工） | 版本=V1.1（2026-12-23，需求修订：原「智能体广场与详情」取消，改为 MCP 管理与连接；统一规划对齐 V2.4/01 V2.2/02 V1.4/94/97）
> 所属：`products/cangqing-web` 消费端网页版 | 阶段：P2（规划未开工） | 上游：[苍擎消费端整体规划.md](../苍擎消费端整体规划.md)（V2.4）· [01 数据模型](../01苍擎统一业务规则与数据模型规划.md)（V2.2）· [02 阶段计划](../02-苍擎三端开发阶段拆分与依赖计划.md)（V1.4）· [94 自动路由/MCP/微信渠道](../94-苍擎多智能体自动路由、MCP与微信渠道规划.md)（V1.0）· [97 提示词与内部能力安全](../97-苍擎Agent提示词与内部能力安全防护规划.md)（V1.0）· [苍擎消费端网页版设计与实施规划.md](苍擎消费端网页版设计与实施规划.md)（V1.5）· [00-阶段总览与索引.md](00-阶段总览与索引.md)（V1.3）
> 后端依赖：**B8-2**（02 §3.9 B8-2：平台 MCP profile/授权与个人 MCP 连接、`/api/mcp/*`，规划未实现）；**B7** 安全与基础设施基线（凭证加密 `CredentialCipher`、SSRF/域名白名单/超时治理、97）；**B1** 真实登录态（P4 接入，开发期仅本地 dev 身份验证）；不修改 Core
> 关联：原 P2「智能体广场与详情」已按 V2.3 需求取消；消费端不再提供智能体列表/详情/开始对话与选择入口，由后端自动路由完成能力匹配（94）。本文件原 V1.0 内容作废。

---

## 0. 口径

- **统一 AI 助手**：消费端不选择智能体，不展示智能体广场/详情/分类/推荐；对话由后端自动路由完成（见 P1 与 94）。
- **MCP 双模式**（94 §2）：① **平台 MCP**：运营端配置、测试、发布；用户授权/撤销后使用；② **个人 MCP**：用户在个人工作区自行新增/编辑/删除/启停自己的 MCP 连接，仅本人可用、不跨用户共享。
- **凭证只写不回显**：所有 MCP 凭证（env、Header、OAuth Token、证书等）由服务端加密存储（`config_cipher`/`env_cipher`），仅服务端连接器/代理解密使用；前端接口只返回掩码/「已配置」/状态/最近错误摘要；凭证不进入模型上下文、前端 DOM、日志、审计详情、localStorage/sessionStorage 或 URL（94 §2.2、97 §2.2/§2.4）。
- **不直连 MCP 服务器**：前端不直接连接任何 MCP 端点；工具调用统一由服务端代理鉴权、白名单与确认策略执行；连通性测试由后端执行并返回中性结果。
- **不暴露内部能力**：不展示内部提示词、模型配置、路由策略、内部智能体/快照、平台 MCP 的敏感配置与任何密钥；不提供 Skill 管理/选择入口（97 §2.3）。
- **诚实降级**：B8-2 未就绪时 `#/mcp` 显示「暂未开通」，侧栏入口可隐藏或置灰；不使用假平台 MCP、假连接、假工具、假测试成功数据。

---

## 1. 阶段目标

提供消费端 `#/mcp`「MCP 管理与连接」页面：用户可查看并授权/撤销平台已发布 MCP，自行管理个人 MCP 连接（新增、编辑、删除、启停、连通性测试、查看脱敏工具清单），所有数据来自真实 `/api/mcp/*` 接口，凭证只写不回显，未就绪如实显示「暂未开通」。

## 2. 范围与非目标

**范围内**
- `#/mcp` 页签「平台 MCP / 个人 MCP」；可选详情抽屉或子路由 `#/mcp/connections/:connectionId`。
- 平台 MCP 区：`GET /api/mcp/platform` 列表（白名单展示：`profile_id`、名称、简介、分类、传输类型、状态、是否已授权、可用工具摘要/数量、版本、最近错误摘要等接口实际返回字段）；授权/撤销（`POST /api/mcp/platform/{profile_id}/grant`、`POST /api/mcp/platform/{profile_id}/revoke`，二次确认、幂等、结果提示）。
- 个人 MCP 区：`GET /api/mcp/connections` 列表（摘要/掩码/状态，不含凭证明文）；`POST /api/mcp/connections` 新建；`GET /api/mcp/connections/{connection_id}` 详情（不含凭证）；`PATCH /api/mcp/connections/{connection_id}` 编辑（凭证字段只写不回显，留空=不修改）；`DELETE /api/mcp/connections/{connection_id}` 删除（二次确认，软删并停止调用）；`POST .../enable`、`.../disable` 启停；`POST .../test` 连通性测试；`GET .../tools` 工具清单（脱敏 schema）。
- 状态展示：连接/授权状态（可用、已停用、认证过期 `auth_expired`、异常）、最近错误摘要（中性文案）、加载/空/错误重试/无权限/未开通态。
- 说明性文案：告知用户 MCP 工具调用由服务端鉴权执行、凭证仅服务端加密保存、不会展示给模型或前端；平台 MCP 授权范围与工具白名单由平台定义。

**非目标（本阶段及消费端永不做）**
- **取消/不做智能体广场与详情**：不实现 `#/agents`、`#/agents/:employeeId`；不展示智能体列表/详情/分类/标签/排序/推荐；不提供「开始对话」或智能体选择入口。
- **不调用** `/api/employees*`、`/api/storefront/agents*` 或任何员工/智能体管理接口；不调用 `/api/ops/*` 管理面接口（平台 MCP 由运营端 `/api/ops/mcp/profiles*` 配置，消费端只读可用列表并授权）。
- 不做消费端 Skill 管理/技能选择（97 §2.3）。
- 不展示、不请求 MCP 凭证明文或完整配置；不在前端解密/缓存/回填明文；不提供“查看凭证”入口。
- 不做工具自由执行/调试调用入口（工具调用由对话与后端自动路由在服务端鉴权后执行）；不做 MCP 服务器配置的运营管理/发布/下架/紧急停用（运营端能力）。
- 不跨用户共享个人连接；不提供团队/成员/租户入口；不传租户参数。
- 不修改 Core、不改后端接口；需要字段/接口变更先登记并回写本文件。

## 3. 前置依赖

| 依赖 | 说明 |
|---|---|
| P0 完成 | AppShell、路由、`api/client.ts`（幂等键/错误归一化/401/429）、通用状态组件 |
| **B8-2**（02 §3.9） | `ops_mcp_profile`/`user_mcp_grant`/`user_mcp_connection`/`mcp_invocation_log`、`/api/mcp/*` 全部为规划未实现；本页接口全部依赖 B8-2 |
| **B7** 安全与基础设施 | `CredentialCipher`/主密钥管理、SSRF/域名白名单、超时与工具白名单、输出过滤（96/97）；未就绪前不宣称已具备 |
| **B1** 登录态 | 真实消费账号 Cookie 会话（P4）；P4 前以本地 dev 身份开发验证，不伪造登录 |
| 平台 MCP 运营侧 | 平台 MCP 草稿/发布/暂停/下架/紧急停用由运营端 O1 维护；未发布或已下架平台 MCP 不在消费端可用列表出现（以接口返回为准） |
| 后端路由/自动路由 | MCP 作为候选能力目录的可用工具来源，是否可被路由选中由服务端判断（94 §2.2 #6）；前端不感知路由细节 |

> 后端未落地前：`#/mcp` 路由与侧栏入口按可用性显隐；直访路由显示「暂未开通」，不发假数据请求、不显示假连接/假工具。可先完成页面结构、组件与类型，但不得宣称已完成联调。

## 4. 边界红线（本阶段）

1. 只调用 §5 列出的 `/api/mcp/*` 消费端规划接口；不调用 `/api/employees*`、`/api/storefront/agents*`、`/api/ops/mcp/*`、`/api/ops/*`、任何 Skill/知识库写接口。
2. **凭证只写不回显**：表单中凭证类字段（env/headers/token/密码/证书等）使用密码输入、提交后立即清空组件状态；不回填默认值、不写入 localStorage/sessionStorage/URL/console/埋点；列表与详情只展示「已配置/掩码/状态/最近错误摘要」。
3. 不直连 MCP 服务器：不在前端发起任何到 MCP 端点/SSRF 目标的请求；测试与工具调用只经后端代理接口。
4. 不展示内部提示词、模型配置、路由策略、内部智能体、快照、平台 MCP 密钥或完整端点配置；未知字段不整包渲染、不打印日志。
5. 无 mock：平台 MCP、个人连接、状态、工具清单、测试结果全部来自真实接口；无数据时显示真实空态；不使用写死示例连接/工具/状态。
6. 写操作（授权/撤销、新建/编辑/删除、启停、测试）带 `Idempotency-Key` 或复用调用方键；删除/撤销/停用等破坏性操作二次确认；按钮 loading 防重复。
7. 不展示成员/共享/租户切换/企业组织；个人 MCP 仅本人可见（跨用户统一 404/403，按后端返回如实显示）。
8. 样式仅用 P0 tokens、单一字体栈；不写死色值；不新增 UI 框架/CSS-in-JS。
9. 不把规划接口描述为已实现；未就绪时明确显示「暂未开通」。
10. 未经用户确认不 commit/push/tag。

## 5. 接口清单（B8-2 规划，未实现；路径/字段以最终契约定稿为准）

> 统一约定：`credentials: 'include'`；服务端从已认证会话解析 `user_id` 与固定产品租户，客户端不传 `user_id`/`tenant_id`；错误体以 `{detail}`/`{code,message}` 为准，前端按 code/状态映射中性中文文案；凭证字段只写不回显（响应仅返回掩码/已配置/状态）。

### 5.1 平台 MCP（用户授权使用）

| 方法 | 路径 | 请求 | 响应要点（白名单展示字段） |
|---|---|---|---|
| GET | `/api/mcp/platform` | 可选 `client=web`（以契约为准） | `{ items: PlatformMcpItem[] }`；字段建议：`profile_id`、`display_name`、`description`、`category`、`transport_type`、`version`、`listing_status`（仅 `published` 可用于授权）、`safety_status`（仅 `normal`）、`granted`/`grant_status`（是否已授权）、`granted_at`、`allowed_tools_summary`/`tool_count`、`last_error_code?`/`last_error_summary?`；不返回凭证/完整端点/内部配置 |
| POST | `/api/mcp/platform/{profile_id}/grant` | 空体（+ `Idempotency-Key`） | 授权结果（幂等；已授权重复提交返回原状态）；服务端校验 profile 已发布、`safety_status=normal`、用户状态/权限；失败 4xx/5xx 按真实错误展示 |
| POST | `/api/mcp/platform/{profile_id}/revoke` | 空体（+ `Idempotency-Key`） | 撤销结果（幂等）；二次确认；撤销后不再可被路由/调用该平台 MCP |

> 说明：平台 MCP 的配置、测试、发布、暂停、下架、紧急停用、工具白名单由运营端 O1/`/api/ops/mcp/profiles*` 管理（94 §2.4）；消费端不展示管理入口、不调用运营接口。平台 MCP 未授权/已下架/紧急停用时不可授权或禁用并说明真实状态。

### 5.2 个人 MCP 连接（仅本人可用）

| 方法 | 路径 | 请求/参数 | 响应/说明 |
|---|---|---|---|
| GET | `/api/mcp/connections` | 分页/筛选按契约（可选） | `{ items: UserMcpConnectionSummary[] }`；字段建议：`connection_id`、`display_name`、`transport_type`、`auth_type`、`enabled`、`status`（`active/disabled/auth_expired/error`）、`last_connected_at?`、`last_error_code?`/`last_error_summary?`、`tool_count?`、`created_at`、`updated_at`；**不含凭证明文/密文** |
| POST | `/api/mcp/connections` | `{ display_name, transport_type, endpoint_url?, auth_type, credentials?...(只写), allowed_tools?... }`；凭证字段命名以契约为准 | 创建成功返回摘要（不含凭证回显）；服务端校验协议/域名白名单（SSRF 防护）、字段合法性；错误按 code 提示（不泄露内部端点/凭证） |
| GET | `/api/mcp/connections/{connection_id}` | — | 连接详情（不含凭证；可返回「已配置」/掩码与脱敏配置摘要）；越权/不存在 404/403 |
| PATCH | `/api/mcp/connections/{connection_id}` | 可更新 `display_name`/`endpoint_url`/`auth_type`/`allowed_tools`/凭证字段（留空表示不修改，提交时替换） | 更新结果摘要；凭证只写不回显；轮换/替换凭证后按后端状态提示 |
| DELETE | `/api/mcp/connections/{connection_id}` | —（+ `Idempotency-Key`） | 删除（软删并停止调用、清理凭证与缓存由后端执行）；二次确认；幂等 |
| POST | `/api/mcp/connections/{connection_id}/enable` | 空体 | 启用结果（服务端校验可用性与凭证有效）；幂等 |
| POST | `/api/mcp/connections/{connection_id}/disable` | 空体 | 停用结果；幂等；停用后不参与路由/调用 |
| POST | `/api/mcp/connections/{connection_id}/test` | 空体或 `{}`（+ `Idempotency-Key`） | 连通性测试（服务端执行），返回中性状态（如可达/鉴权失败/超时/不可达）与 `last_error_summary?`；不返回端点细节/凭证/堆栈；有界超时由后端控制 |
| GET | `/api/mcp/connections/{connection_id}/tools` | — | 可用工具清单（脱敏 schema：工具名、用途描述、参数 schema 的脱敏/白名单裁剪；服务端按权限与连接状态裁剪）；不可用时返回错误/空并说明 |

### 5.3 明确不调用/不存在的接口

| 接口/能力 | 处理 |
|---|---|
| `GET /api/employees`、`GET /api/employees/{id}`、`/api/storefront/agents*` 等智能体列表/详情/分类/选择 | 消费端不调用、不展示（智能体广场/选择已取消，自动路由在后端完成） |
| `/api/ops/mcp/profiles*`、`/api/ops/route-policies*` 等运营端配置/策略 | 属运营端（O1），消费端不调用、不展示入口 |
| 任何 Skill 管理/选择、技能市场/员工技能接口 | 消费端不调用（97 §2.3） |
| 前端直连 MCP 端点 / 本地命令执行 | 禁止；所有连接、测试、调用均由服务端代理执行 |

## 6. 数据库字段（B8-2 规划，未建表；前端只消费接口字段）

> 来源：94 §2.3 / 02 §3.9 B8-2；**均未创建**，编号按 B0 唯一迁移编号总表；PG + SQLite 双份由后端实施。本阶段不新增/不修改任何表。

| 表 | 关键字段（与前端展示/交互相关摘要） | 前端关系 |
|---|---|---|
| `ops_mcp_profile`（平台 MCP，运营维护；复用 `mcp_connector` 密文） | `profile_id` PK、`tenant_id`、`connector_name`、`display_name`、`description`、`category`、`transport_type`、`auth_mode`、`visible_clients_json`、`allowed_tools_json`、`tool_policy_json`、`listing_status`、`safety_status`、`version`、`published_at` 等 | 平台 MCP 列表只展示白名单字段；不返回凭证/完整配置 |
| `user_mcp_grant`（用户授权平台 MCP） | `grant_id` PK、`user_id`、`profile_id`、`status(active/revoked)`、`granted_at`、`revoked_at?`；唯一活跃授权约束 | 授权/撤销结果与列表 `granted` 状态来源 |
| `user_mcp_connection`（个人 MCP） | `connection_id` PK、`user_id`、`display_name`、`transport_type`、`endpoint_url?`（服务端白名单校验）、`command_ref?`、`config_cipher`（加密凭证，**绝不返回前端**）、`auth_type`、`enabled`、`status(active/disabled/auth_expired/error)`、`last_connected_at?`、`last_error_code?`、`allowed_tools_json?`、`created_at`、`updated_at`、`deleted_at?` | 连接 CRUD/启停/测试/工具清单；列表仅摘要/掩码/状态 |
| `mcp_invocation_log`（调用审计，可选复用工具审计） | `invocation_id` PK、`user_id`、`source_type(platform/personal)`、`source_id`、`session_id?`、`run_id?`、`tool_name`、`args_digest?`、`decision(allow/deny/need_confirm)`、`status`、`duration_ms?`、`error_code?`、`created_at` | 消费端不展示审计明细；调用在对话中由服务端代理 |
| `mcp_connector`（既有，平台连接器配置） | `tenant_id + name`、`command/args_json/env_cipher/cwd/enabled/timeout_seconds` 等 | 仅后端/运营使用；消费端不接触、不展示 |

> 凭证约束：MCP 相关表不得保存明文凭证；`env_cipher`/`config_cipher` 使用现有 `CredentialCipher`/主密钥加密；消费端接口永不返回密文或完整配置（94 §2.3、97 §2.2）。

## 7. 前端落点

```text
src/
├── api/
│   └── mcp.ts                    # 新：平台 MCP 列表/授权/撤销；个人连接 CRUD/启停/测试/工具清单（路径集中）
├── pages/
│   └── McpPage.tsx               # 新：#/mcp（页签：平台 MCP / 个人 MCP；可选详情抽屉/子路由）
├── components/mcp/
│   ├── McpTabs.tsx               # 页签切换（平台 MCP / 个人 MCP）
│   ├── PlatformMcpList.tsx       # 平台 MCP 列表（白名单字段、授权状态、空/错误/未开通态）
│   ├── PlatformMcpCard.tsx       # 平台 MCP 卡片（名称/简介/分类/传输/工具摘要/状态/授权按钮）
│   ├── McpGrantAction.tsx        # 授权/撤销操作（二次确认、幂等、loading、结果提示）
│   ├── McpConnectionList.tsx     # 个人连接列表（摘要/掩码/状态/最近错误；启停、测试、删除）
│   ├── McpConnectionForm.tsx     # 新建/编辑（凭证字段 password + 提交后清空、不缓存、不回显）
│   ├── McpTestPanel.tsx          # 连通性测试结果（中性状态/错误摘要，不展示端点/凭证）
│   ├── McpToolList.tsx           # 工具清单（脱敏 schema，可折叠）
│   └── McpStatusBadge.tsx        # 状态标签（active/disabled/auth_expired/error/未授权等，语义色变量）
└── app/
    └── router.tsx                # 注册 #/mcp（从占位替换；移除原 #/agents 相关占位）
```

## 8. 页面设计

### 8.1 `#/mcp` 整体布局
- 顶部：标题「MCP 管理与连接」+ 一句话说明（固定文案：管理平台 MCP 授权与个人 MCP 连接；凭证仅服务端加密保存，不展示给模型或前端）。
- 页签：`平台 MCP` / `个人 MCP`；页签状态可同步到 URL query（如 `?tab=personal`），仅记录非敏感 UI 状态。
- 页面级状态：加载骨架；接口不可用/未开通时整页显示「暂未开通」说明（不显示假数据）；错误态 + 重试；无权限/未登录按 401/403 处理（401 跳登录回跳）。

### 8.2 平台 MCP 页签
- 列表：卡片或表格式列表；每项展示白名单字段：名称、简介、分类、传输类型、版本、工具摘要/数量、授权状态；已授权可「撤销」；未授权且状态可用可「授权」；已下架/紧急停用/不可用展示真实状态并禁用操作。
- 授权：点击「授权」→ 二次确认（说明将允许后端在对话中按平台工具白名单调用该 MCP）→ `POST .../grant` → 成功后刷新列表并提示；失败保留状态并显示可重试错误。
- 撤销：点击「撤销」→ 二次确认（说明撤销后将不再可调用该平台 MCP）→ `POST .../revoke` → 刷新列表；幂等防重复点击。
- 搜索/分类筛选：仅当接口返回多分类或提供搜索参数时启用，由真实数据聚合/后端支持；无数据不臆造分类。
- 状态：加载骨架；空态「暂无可用的平台 MCP」（说明由平台运营配置发布）；错误重试；未开通提示。

### 8.3 个人 MCP 页签
- 列表：每项显示名称、传输类型、认证方式、状态标签（启用/停用/认证过期/异常）、最近连接时间（如有）、最近错误摘要（中性）、工具数量（如有）；操作：查看工具、测试连接、启用/停用、编辑、删除。
- 新建/编辑表单：
  - 字段：名称（必填，≤接口限制）、传输类型（按后端允许的 `http/sse` 等选项，第一版优先 http/sse；不提供未受控本地命令执行）、端点地址（仅 http/sse 时；服务端校验协议/域名白名单）、认证方式（none/env/header/oauth 等以契约为准）、凭证字段（只写：密码输入框、`autoComplete="off"`、提交后立即清空表单状态；编辑时留空表示不修改，界面显示「已配置」而非回填明文）、工具范围（若接口支持 `allowed_tools`，从工具清单选择，服务端可进一步裁剪）。
  - 提交：`POST`/`PATCH`（带幂等键）→ 成功后关闭表单并刷新列表；失败显示接口错误（中性文案，不泄露内部端点/凭证）。
  - 前端不把凭证写入 URL、localStorage/sessionStorage、console、错误日志、埋点；不使用浏览器自动填充保存凭证明文。
- 启停：启用/停用操作二次确认（停用说明将停止该连接参与对话调用）→ 调 `enable`/`disable` → 刷新状态。
- 连通性测试：点击「测试」→ loading → 调 `test` → 展示中性结果（可达/鉴权失败/超时/不可达 + 最近错误摘要）；不展示端点细节、请求头、令牌、堆栈；失败可重试。
- 工具清单：调 `GET .../tools`，以列表/折叠面板展示工具名、用途描述、脱敏参数 schema；不提供自由执行按钮；空态说明该连接暂无可用工具或未启用。
- 删除：二次确认（说明删除后将停止调用并清理服务端凭证，无法恢复）→ `DELETE` → 刷新列表。
- 状态：加载/空（引导新建连接）/错误重试/未开通/无权限。

### 8.4 安全与降级展示
- 任何响应中出现未知字段一律不渲染、不打印；如后端误返回疑似凭证明文，前端不展示、不写入存储并提示联系平台（不把检测规则细节展示给用户）。
- B8-2 未就绪：`#/mcp` 显示「暂未开通」，不展示任何假连接/假平台 MCP/假工具；侧栏入口隐藏或显示未开通标识根据可用性探测（探测失败不伪造成功）。
- 认证过期（`auth_expired`）：状态标签提示「认证已过期」，编辑/重新授权入口按接口能力提供；不假成功。

## 9. 阶段实现步骤

1. 与后端核对 B8-2 实际契约（`/api/mcp/*` 路径、请求/响应字段、错误码、凭证字段命名与「留空不修改」语义、测试结果枚举、工具 schema 结构）；差异以实际为准并回写本文件 §5/§6；未就绪前仅按规划类型开发页面骨架与未开通态。
2. `api/mcp.ts`：按 §5 封装请求与类型；写操作生成/透传 `Idempotency-Key`；统一错误归一化与中文中性文案映射；不定义任何 `/api/employees*`、`/api/storefront/*`、`/api/ops/*` 调用。
3. 可用性探测（`useMcpAvailability` 或复用通用 hook）：探测 `GET /api/mcp/platform`/`connections` 是否可用；不可用/未开通时入口显隐与「暂未开通」展示；不写死 fake 数据。
4. `McpPage` 壳与页签：路由接入（替换 P0 占位；移除 `#/agents`/`#/agents/:employeeId` 占位）、加载/空/错/未开通态。
5. 平台 MCP 区：列表、白名单字段渲染、授权/撤销（确认、幂等、loading、刷新与错误提示）。
6. 个人 MCP 表单与列表：新建/编辑（凭证只写不回显、提交清空、编辑留空不改）、删除/启停、测试、工具清单；全流程不缓存/不回填/不输出凭证。
7. 安全自检：grep 检查无凭证写入 storage/URL/console；无 `/api/employees`、`/api/storefront`、`/api/ops` 调用；无直连 MCP 端点；未知字段不渲染。
8. 样式：使用 P0 tokens 与语义色变量；单一字体；窄屏列表/表单可用。
9. 实现后回写「实现记录」与 `00-阶段总览与索引.md` 状态（状态只写 `docs/STATUS.md`）。

## 10. 验收标准

1. `pnpm build`（`tsc --noEmit && vite build`）通过；无 TS 错误；控制台无报错。
2. 真实后端点验（B8-2 就绪后，用户在前端自行验证，开发期 dev 身份仅本地）：
   - 打开 `#/mcp`：能切换「平台 MCP / 个人 MCP」；数据全部来自真实接口，数量与 `/api/mcp/platform`、`/api/mcp/connections` 一致；无数据时显示空态而非假卡片/假连接。
   - 平台 MCP：可授权/撤销，二次确认生效，重复点击不重复提交；已下架/紧急停用/不可用状态展示真实并可解释；撤销后状态刷新。
   - 个人 MCP：可新建（含凭证字段）、编辑（凭证留空不修改、已配置显示掩码/已配置）、启停、删除、测试连接、查看工具清单；测试结果中性、无端点/凭证泄露；删除后列表消失且不再可用。
   - 凭证审查：提交凭证后，页面 DOM、网络响应、localStorage/sessionStorage、URL、console 中均不出现凭证明文/密文；编辑页不回填明文；列表/详情仅显示「已配置/掩码/状态」。
   - 越权/不存在连接返回 404/403 并按空态/错误提示，不泄露存在性；跨用户不可见。
   - B8-2 未就绪时 `#/mcp` 显示「暂未开通」，侧栏无假入口，无 mock 数据。
3. 边界审查：代码中无 `/api/employees`、`/api/storefront/agents`、`/api/ops/mcp`、`/api/ops/*` 调用；无 Skill 管理/选择入口；无智能体广场/详情/开始对话入口；无前端直连 MCP 服务器；无 mock 数据；无硬编码色值。
4. 安全审查（97）：页面/接口/日志不出现内部提示词、模型配置、路由策略、完整端点配置与任何凭证；工具清单为脱敏 schema。
5. 响应式：三档断点下页签、列表、表单不溢出；表单校验错误可读。

## 11. 风险与待确认

| # | 事项 | 处理 |
|---|---|---|
| 1 | B8-2 未实现（当前无 `/api/mcp/*`，`CURRENT_VERSION=068`） | 入口隐藏或显示「暂未开通」；先按契约完成页面/组件/类型，不宣称已完成联调 |
| 2 | 接口字段/枚举未定稿（94 §2.4 为建议路径） | 以最终契约为准回写 §5/§6；前端类型集中定义便于调整 |
| 3 | 凭证回显/泄露风险 | 后端掩码 + 前端不回填/不缓存/不落存储/不进 URL/日志；编辑留空不修改；安全测试（97）覆盖凭证索取与工具越权 |
| 4 | 编辑时凭证字段语义（留空=不修改 vs 显式清空） | 以后端契约为准；前端按契约展示提示，不自行假设；如需清空提供独立操作项 |
| 5 | 个人 MCP 传输类型与本地命令（stdio）安全风险 | **V1.0 冻结：第一版不开放 stdio/本地命令/任意 URL/IP**；仅平台审核的 HTTP(S)/SSE + 域名白名单 + SSRF 防护；前端不提供本地命令/任意地址输入 |
| 6 | 连通性测试泄露内部端点/错误细节 | 测试结果仅展示中性状态与错误摘要；详细排障信息归后端日志/审计（脱敏） |
| 7 | 平台 MCP 未授权/下架/紧急停用与路由联动 | 由后端过滤与校验；前端按接口状态展示并禁用操作，不缓存绕过 |
| 8 | 修改/轮换凭证后旧连接状态（`auth_expired`/`error`） | 按后端返回状态展示，提供重新编辑/测试入口；不假成功 |

## 12. 交付物

- `api/mcp.ts`、`pages/McpPage.tsx`、`components/mcp/*`、路由更新（移除 `#/agents` 占位、新增 `#/mcp`）；
- 可用性探测与「暂未开通」降级；
- `pnpm build` 通过记录与用户点验步骤；
- 实现后将 B8-2 实际接口返回差异/限制回写本文件「实现记录」小节。

---

## 13. 统一规划对齐（依据《苍擎消费端整体规划》V2.4 / 01 V2.2 / 02 计划 V1.4 / 94 V1.0 / 97 V1.0 / 91 V1.2 / 92 V1.2 / 计费 V2.7（保持 V2.6 基线））

| 项 | 内容 |
|---|---|
| 对应 02 阶段 | Web P2「MCP 管理与连接」（原「智能体广场与详情」已取消，02 §4.3 重定义）；与小程序 M2 并行 |
| 后端前置包/迁移 | **B8-2**（02 §3.9）：`ops_mcp_profile`/`user_mcp_grant`/`user_mcp_connection`/`mcp_invocation_log`（复用 `mcp_connector` 密文）；API `/api/mcp/platform`、`/api/mcp/platform/{profile_id}/grant|revoke`、`/api/mcp/connections*`（94 §2.4，均规划未实现）；**B7**（凭证加密、SSRF/域名白名单、超时、输出过滤、安全基线）；`/api/ops/mcp/profiles*` 属运营端 O1，消费端不调用 |
| 前置依赖 | P0；B1（真实登录态）；B8-2；B7/97 安全基线；B3-2 内部智能体状态/路由目录由后端使用（前端不展示）；待确认：MCP 接口字段/枚举定稿、凭证字段「留空不修改」语义、stdio 传输是否开放 |
| 本阶段不做 | 不做智能体广场/详情/列表/选择/「开始对话」；不调用 `/api/employees*`、`/api/storefront/agents*`、`/api/ops/*`；不做 Skill 管理/选择；不展示/不缓存/不落存储 MCP 凭证；不直连 MCP 服务器；不提供工具自由执行入口；不做跨用户共享个人连接；不传租户/用户参数；不修改 Core |
| 交付物与验收补充 | 除 §10 外：平台/个人两模式 MCP 管理页真实接口无 mock；授权/撤销/连接 CRUD/启停/测试/工具清单闭环；凭证不出现在任何前端响应/DOM/日志/本地存储/URL；跨用户隔离 404/403；平台 MCP 未授权/下架/紧急停用状态与操作禁用正确；B8-2 未就绪显示「暂未开通」；安全测试（97：凭证索取/工具越权/恶意工具描述）通过 |
| 风险与未就绪降级 | B8-2 未就绪：入口隐藏/「暂未开通」，不展示假连接/假工具；凭证回显风险：后端掩码 + 前端不回填/不缓存 + 审查；测试失败：中性错误与排查提示（不泄露端点/凭证）；SSRF/恶意工具描述：由后端白名单/清洗与 97 防护兜底；路由不可达：后端有界重试不假成功；接口字段变更按后端实际回写 |
| 对应规则/T 决策 | P-11（取消广场/选择/技能管理）、P-12（MCP 双模式）、P-17（凭证与内部能力安全）；94 §2/§2.4；97 §2.2/§2.4/§2.5；T-06/T-14（不访问用户凭证/不触达 Core 数据）；T-09/T-10（平台 MCP 版本/状态由运营端维护，消费端按接口状态展示） |
| 技术约束与性能门禁（91/92） | 本阶段页面/组件可在 B8-2 未就绪时按契约与未开通态开发；不阻塞于 91 治理/92 压测；真实多用户联调前需 B1 + B8-2 + B7 安全基线；公测/上线前 MCP 列表/测试/工具调用性能与外部依赖超时以 92 阶段四实测为准，不写死容量/SLO/硬件（未实测标「待测试确定」）；MCP 调用在服务端代理层执行，不修改 Core |
