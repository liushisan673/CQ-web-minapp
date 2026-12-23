# M2 · MCP 管理与连接

> 所属：`products/cangqing-miniapp` 消费端小程序 | 阶段：M2（规划未开工） | 版本=V1.1（2026-12-23，需求修订：原“智能体广场与详情”取消，重定义为 MCP 管理与连接）
> 上游：[苍擎消费端整体规划.md](../苍擎消费端整体规划.md)（V2.4）· [01 统一业务规则与数据模型规划.md](../01苍擎统一业务规则与数据模型规划.md)（V2.2）· [苍擎消费端小程序设计与实施规划.md](苍擎消费端小程序设计与实施规划.md)（V1.6）· [00-阶段总览与索引.md](00-阶段总览与索引.md) · [02-苍擎三端开发阶段拆分与依赖计划.md](../02-苍擎三端开发阶段拆分与依赖计划.md)（V1.4）· [94 多智能体自动路由、MCP 与微信渠道规划.md](../../94-苍擎多智能体自动路由、MCP与微信渠道规划.md)（V1.0）· [97 Agent 提示词与内部能力安全防护规划.md](../../97-苍擎Agent提示词与内部能力安全防护规划.md)（V1.0）
> 后端依赖：**B8-2**（`/api/mcp/*` 平台 MCP 与个人 MCP 连接、服务端工具代理与白名单/确认策略、`mcp_invocation_log` 审计，规划未实现）；真实登录态依赖 **B1**（M4 接入 Bearer；此前仅本地开发身份验证）；B3-2（内部智能体/端状态）仅由后端路由/可见性使用，消费端不调用

---

## 0. 口径修订说明（2026-12-23）

- 消费端（Web 与小程序）统一为 **AI 助手**：用户直接进入对话，由后端多智能体自动路由完成能力选择；**取消**智能体广场、智能体 Tab、智能体详情、智能体选择入口、消费端 Skill 技能管理与技能选择。
- 本阶段由原“智能体广场与详情”重定义为 **MCP 管理与连接**：小程序底部 Tab 2 由“智能体”调整为“MCP”，提供平台 MCP 授权/撤销与个人 MCP 连接管理。
- 本阶段**不调用** `/api/employees*`、`/api/storefront/agents*`，不展示任何智能体列表/详情/分类/推荐/开始对话入口；不暴露内部提示词、路由策略、Skill 清单、模型配置与 MCP 凭证明文。
- 所有 `/api/mcp/*` 接口均为**规划接口（B8-2）**，未就绪时入口显示「暂未开通」，禁止 mock 与写死连接/工具数据。

## 1. 阶段目标

提供豆包式「MCP」Tab：在移动端查看并授权平台发布的 MCP、管理属于当前用户本人的个人 MCP 连接（新建/编辑/启停/删除/连通性测试/工具清单），全部经产品服务 `/api/mcp/*` 服务端代理执行；凭证只写不回显，真实接口、无 mock，不暴露内部能力与凭证。

## 2. 范围与非目标

**范围内**
- `pages/mcp/index`（主包 Tab 2）：分段页签「平台 MCP / 个人 MCP」；平台 MCP 列表（名称/简介/状态/是否已授权/工具摘要）、授权与撤销（确认、幂等、审计）；个人 MCP 连接列表（名称/状态/启用状态/最近连接或错误摘要）、新建/编辑/删除、启用/停用、连通性测试、工具清单入口；加载/空/错误重试/「暂未开通」四态齐全。
- `pkg-mcp/pages/connection-edit/index`：个人 MCP 新建/编辑表单（名称、传输类型、端点、鉴权方式、凭证字段、允许工具范围）；**凭证字段只写不回显**——编辑时接口不返回明文、表单不预填明文，提交后不再回显，不写入 storage/日志/URL。
- `pkg-mcp/pages/tools/index`：查看某个个人连接的可用工具清单（脱敏名称/用途/参数 schema）；平台 MCP 工具摘要可在列表/详情弹层只读展示（以接口返回为限，不臆造）。
- 平台 MCP 授权/撤销与个人 MCP 连接管理均需登录态（M4 后 Bearer）；操作结果以服务端返回为准。

**非目标（本阶段不做 / 取消）**
- **取消**智能体 Tab、智能体广场、智能体详情页、分类/标签筛选/推荐位、「开始对话」、默认智能体偏好（`cq_mini_default_agent` 已取消）；不请求 `/api/employees*`、`/api/storefront/agents*`。
- 不做消费端 Skill 技能管理与技能选择；不展示系统提示词、内部提示、路由策略、模型/供应商配置、Skill/Tool 内部实现。
- 不提供平台 MCP 的创建/编辑/发布/下架/紧急停用（属运营端 O1 `/api/ops/mcp/*`）；不展示/导出任何用户凭证。
- 不直接连接 MCP 服务器（不直连外部端点、不直连数据库/Core/内部端口）；全部调用经 `/api/mcp/*` 服务端代理。
- 不跨用户共享连接/工具；不展示他人连接；不实现付费/计费配置（MCP 工具默认只计量不额外收费，见计费 V2.7 基线）。
- 不显示评分/热度/使用人数等无真实接口指标；不写死工具名/描述/参数 schema。

## 3. 前置依赖

| 依赖 | 说明 |
|---|---|
| M0/M1 完成 | 工程骨架、路由/守卫、`utils/request.ts`（错误归一化、`Idempotency-Key`）、通用状态组件、M0 tokens、Tab 结构（对话/MCP/我的） |
| **B8-2**（规划未实现） | 平台 MCP profile/grant、个人 MCP 连接、服务端工具代理与白名单/确认策略、`mcp_invocation_log` 审计；凭证加密（复用 `CredentialCipher`/`CQ_MASTER_KEY`）、SSRF/域名白名单/超时治理；平台 MCP 生效状态由运营端发布（下架/紧急停用后禁止新调用） |
| B1（M4） | 真实登录态与 `Authorization: Bearer`；M2 开发阶段仅本地开发身份验证，不伪造登录 |
| 97 安全基线 | 凭证不进模型/前端/日志/审计；工具调用服务端权限校验；工具描述视为不可信内容；输出敏感内容过滤（规划） |
| 微信域名与能力 | 生产 HTTPS request 域名加入微信后台白名单；开发 devtools 勾选「不校验合法域名」 |

## 4. 边界红线（本阶段）

1. **不调用智能体接口**：禁止调用 `/api/employees*`、`/api/storefront/agents*`；页面不出现智能体广场/详情/选择/开始对话入口。
2. **不暴露内部能力**：不展示系统提示词、路由策略/路由标签、Skill 清单/实现、模型供应商与密钥、内部快照；过程与错误信息仅展示服务端返回的中性文案。
3. **凭证只写不回显**：平台 MCP 与个人 MCP 的 env/headers/OAuth Token/证书等凭证仅提交到服务端，接口只返回掩码/「已配置」；前端不预填明文、不回显、不写入 storage/日志/URL/剪贴板、不放入分享参数；编辑不改变未填写的凭证字段（以服务端语义为准）。
4. **不直连 MCP 服务器**：前端不请求任何外部 MCP 端点，不做 SSE/WebSocket 直连；连通性测试、工具调用均由服务端代理执行。
5. **不越权/不共享**：只操作本人连接与本人授权；跨用户/不存在 ID 按后端 404/403 统一空态/无权限提示，不泄露存在性；请求不传 `user_id`/`tenant_id`。
6. **无 mock**：平台 MCP、个人连接、工具清单全部来自 `/api/mcp/*`；未就绪（404/501/503/明确未开通错误）显示「暂未开通」，不显示假连接/假工具/假授权。
7. 写操作（授权/撤销、新建/编辑/删除、启停、测试）带 `Idempotency-Key`；破坏性操作（删除连接、撤销授权）二次确认并说明影响范围。
8. 平台 MCP 不可用（下架/暂停/紧急停用）由后端返回真实状态，按钮禁用并显示中性说明，不缓存绕过。
9. 样式只用 M0 tokens、单一字体；组件 WXSS 不写死色值；触摸目标 ≥88rpx；长文本省略不撑破页面。
10. 不改后端/`packages/core`/`contracts/`；不跨工程 import；不新增未确认依赖。
11. 未经用户确认不 commit/push/tag。

## 5. 接口清单（规划，B8-2，未实现）

> 路径统一在 `api/mcp.ts` 集中声明；M4 后统一带 `Authorization: Bearer <access_token>`（M2 开发身份模式不带头）；错误体 `{ detail, code? }` 归一化；**字段名与响应结构以实现为准**，下表为规划口径（依据 94 §2.4 与 02 V1.4 §5.3）。

### 5.1 平台 MCP

| 方法 | 路径 | 请求/参数 | 响应/说明 |
|---|---|---|---|
| GET | `/api/mcp/platform` | — | 当前用户可用的平台 MCP 列表：白名单展示字段（`profile_id`, `display_name`, `description`, `category?`, `transport_type?`, 授权/启用状态, `listing_status`/`safety_status` 可见状态、工具摘要/数量等，以实际契约核对）；不返回内部凭证、完整配置、内部提示词 |
| POST | `/api/mcp/platform/{profile_id}/grant` | 空体（`Idempotency-Key`） | 授权使用平台 MCP（幂等、审计；权限/状态服务端校验；下架/停用/未发布不可授权）；返回结果以实际为准 |
| POST | `/api/mcp/platform/{profile_id}/revoke` | 空体（`Idempotency-Key`） | 撤销授权（幂等、审计）；撤销后相关工具不可被路由/调用 |

> 平台 MCP 的配置、测试、发布、暂停、下架、紧急停用属运营端（O1）；消费端只读列表 + 授权/撤销。

### 5.2 个人 MCP 连接

| 方法 | 路径 | 请求/参数 | 响应/说明 |
|---|---|---|---|
| GET | `/api/mcp/connections` | 分页参数以实际为准 | 本人连接列表（仅摘要/掩码，不返回凭证）：`connection_id`, `display_name`, `transport_type`, `enabled`, `status`(`active/disabled/auth_expired/error`), `last_connected_at?`, `last_error_code?`, 工具范围摘要等 |
| POST | `/api/mcp/connections` | `{ display_name, transport_type, endpoint_url?, auth_type, credentials?/config?, allowed_tools? }`（`Idempotency-Key`；凭证字段只写） | 新建本人连接；凭证字段提交后不回显；服务端校验协议/域名白名单（防 SSRF）、传输类型（首版优先 `http/sse`，`stdio`/本地命令按平台白名单，默认关闭） |
| GET | `/api/mcp/connections/{connection_id}` | — | 详情（不含凭证明文，仅掩码/「已配置」与 `auth_expired` 等状态）；跨用户/不存在 404/403 |
| PATCH | `/api/mcp/connections/{connection_id}` | 可更新字段（凭证字段只写不回显；未填写时保持原值以服务端为准）（`Idempotency-Key`） | 更新连接；返回不含凭证明文 |
| DELETE | `/api/mcp/connections/{connection_id}` | （`Idempotency-Key`） | 删除（软删/停用并停止调用；服务端清理凭证与缓存）；二次确认 |
| POST | `/api/mcp/connections/{connection_id}/enable` | （`Idempotency-Key`） | 启用本人连接（状态/权限服务端校验） |
| POST | `/api/mcp/connections/{connection_id}/disable` | （`Idempotency-Key`） | 停用本人连接 |
| POST | `/api/mcp/connections/{connection_id}/test` | （`Idempotency-Key`） | 服务端执行连通性测试，返回中性状态/错误码（不泄露内部端点、堆栈与凭证） |
| GET | `/api/mcp/connections/{connection_id}/tools` | — | 可用工具清单（脱敏名称/用途/参数 schema，服务端按权限与白名单裁剪；`stdio`/未启用/鉴权过期按后端返回真实状态） |

> 不存在的接口（不得实现/调用）：`/api/mcp/platform` 的写接口（属运营端 `/api/ops/mcp/profiles*`）、任何 `/api/ops/*`、任何 `/api/employees*`、`/api/storefront/agents*`、`/api/skills/market*`。

### 5.3 未就绪与错误处理

- 探测 `/api/mcp/platform` 或 `/api/mcp/connections` 返回 404/501/503/明确未开通错误 → Tab 内容显示「暂未开通」说明，不发起写请求、不显示假连接。
- 401/403：未登录或会话失效按 M4 登录流程（M4 前保留 M0 开发身份/阻断态）；无权限/越权统一中性提示。
- 429：按 `Retry-After` 倒计时禁用；网络错误统一错误态 + 重试。
- 授权/连接状态变更后刷新列表；「鉴权过期（`auth_expired`）」展示重新授权/编辑提示，不自动重试外部调用。

## 6. 数据库字段摘要（B8-2 规划，未创建；前端只消费接口字段）

> 来源：94 §2.3；落库要求 PG + SQLite 双份，并更新 `storage/db.py` 的 `CURRENT_VERSION` 与 `TABLES`（实际编号按 B0 唯一迁移编号总表，不硬编码；当前 `CURRENT_VERSION=068`）。**MCP 相关表不得保存明文凭证**，`env_cipher`/`config_cipher` 使用现有 `CredentialCipher`/主密钥加密；消费端接口永不返回密文或完整配置。

| 表 | 关键字段（小程序消费/依赖） |
|---|---|
| `ops_mcp_profile`（平台 MCP） | `profile_id` PK、`tenant_id`、`connector_name`、`display_name`、`description`、`category`、`transport_type`、`endpoint_ref?`、`auth_mode`、`visible_clients_json`、`allowed_tools_json`、`tool_policy_json`、`listing_status`、`safety_status`、`version`、`published_by/published_at`、时间戳（运营端维护，消费端只读） |
| `user_mcp_grant`（平台 MCP 授权） | `grant_id` PK、`user_id`、`profile_id`、`status`(`active/revoked`)、`granted_at`、`revoked_at?`；授权/撤销审计 |
| `user_mcp_connection`（个人 MCP） | `connection_id` PK、`user_id`、`display_name`、`transport_type`、`endpoint_url?`、`command_ref?`、`config_cipher`（加密 JSON：headers/env/oauth 等）、`auth_type`、`enabled`、`status`、`last_connected_at?`、`last_error_code?`、`allowed_tools_json?`、`created_at`、`updated_at`、`deleted_at?` |
| `mcp_invocation_log`（调用审计，可选/复用工具审计） | `invocation_id` PK、`user_id`、`source_type`(platform/personal)、`source_id`、`session_id?`、`run_id?`、`tool_name`、`args_digest?`（脱敏摘要）、`decision`、`status`、`duration_ms?`、`error_code?`、`created_at` |

> 本阶段不新增/不修改任何表（迁移由后端 B8-2 提供）；MCP 与自动路由的关系由后端处理（已授权、已启用且健康检查通过的能力才可被路由选中），前端不感知路由。

## 7. 前端落点

```text
products/cangqing-miniapp/
├── api/
│   └── mcp.ts               # 新：platform/connections/grant/revoke/test/tools 全部封装（不含凭证回显字段）
├── pages/
│   └── mcp/index.*          # 新：MCP Tab（平台 MCP / 个人 MCP）
├── pkg-mcp/pages/
│   ├── connection-edit/index.*  # 新：个人 MCP 新建/编辑（凭证只写不回显）
│   └── tools/index.*            # 新：工具清单（脱敏 schema）
├── components/mcp/
│   ├── mcp-tabs/            # 平台/个人分段页签
│   ├── platform-mcp-card/   # 平台 MCP 卡片（名称/简介/状态/授权状态/工具摘要）
│   ├── connection-card/     # 个人连接卡片（状态/启停/测试/编辑/删除）
│   ├── connection-form/     # 表单（凭证字段 type=password、不回填、不持久化）
│   ├── status-badge/        # 授权/启用/鉴权过期/错误状态
│   ├── test-panel/          # 连通性测试结果（中性状态）
│   └── tool-list/           # 工具清单（脱敏）
└── app.json                 # 注册 pkg-mcp 分包页面；Tab2 指向 pages/mcp/index
```

> 不创建任何 `agent-card`/`agent-detail`/`agent-picker` 组件与 `api/agents.ts` 选择接口；不调用 `/api/employees*`。

## 8. 页面设计

### 8.1 MCP Tab `pages/mcp/index`

- 顶部：标题「MCP」+ 一行固定说明（如“管理可用的 MCP 能力与个人连接”，不写业务数据）；分段页签「平台 MCP / 个人 MCP」。
- **平台 MCP 页签**：
  - 列表项：名称、简介（最多 2 行省略）、状态标签（可用/已授权/已停用/不可用按接口真实状态映射）、工具摘要（按接口返回，空则隐藏）。
  - 操作：未授权且可用 →「授权」（确认弹层说明将允许该 MCP 的工具能力）；已授权 →「撤销授权」（二次确认说明撤销后相关工具不可用）。
  - 加载骨架、空态「暂无可用的平台 MCP」、错误重试、未就绪「暂未开通」。
  - 不展示内部凭证/完整配置/内部端点；不展示评分/热度/使用人数。
- **个人 MCP 页签**：
  - 顶部「新建连接」按钮（进入 `pkg-mcp/pages/connection-edit/index`）。
  - 连接卡片：名称、传输类型/状态标签（启用/停用/鉴权过期/异常）、最近连接时间或错误摘要（中性）、启用开关/停用、操作（测试、工具清单、编辑、删除）。
  - 删除二次确认，说明删除后凭证清理、相关工具不可用；「鉴权过期」提示重新编辑授权。
  - 加载骨架、空态（引导新建或使用平台 MCP）、错误重试、未就绪「暂未开通」。

### 8.2 连接编辑 `pkg-mcp/pages/connection-edit/index`

- 顶部自定义 `nav-bar` 返回 + 标题「新建连接 / 编辑连接」。
- 表单字段（以 B8-2 实际契约为准）：连接名称（必填）、传输类型（首版优先 http/sse；未开放类型禁用并说明）、端点地址（按服务端域名白名单提示，前端仅做格式提示）、鉴权方式、凭证字段（如 Token/Header/环境变量等，`password` 输入、**不回填明文**、不显示「查看」、不复制到剪贴板）、允许工具范围（若接口支持）。
- 编辑态：凭证区显示「已配置（不回显）」；留空表示不修改（以服务端语义为准），填写则整体更新；提交成功后不把凭证保留在页面 data/内存长期引用。
- 保存：必填校验、按钮 loading 防重复、`Idempotency-Key`；失败展示服务端中性错误（不显示堆栈/内网地址/凭证）；成功返回列表并刷新。
- 不展示/不请求任何智能体提示词、路由策略、技能配置。

### 8.3 工具清单 `pkg-mcp/pages/tools/index`

- 接收 `connection_id`（个人）或 `profile_id`（平台，仅工具摘要时）；调用 `GET /api/mcp/connections/{connection_id}/tools`。
- 列表项：工具名、用途说明、参数 schema 摘要（只读、脱敏、代码块折叠）；空态/错误重试/未就绪说明。
- 不展示工具内部实现、凭证、内部端点；不提供前端直接调用工具入口（工具调用由后端路由/Agent 在对话中按策略执行并经服务端鉴权）。

### 8.4 关键流程

```text
平台 MCP 授权：列表 GET /api/mcp/platform → 点击授权 → 确认 → POST /grant（Idempotency-Key）→ 刷新列表状态
平台 MCP 撤销：点击撤销 → 二次确认 → POST /revoke → 刷新列表状态

个人连接新建：编辑页填写 → 提交 POST /api/mcp/connections（凭证只写，不落 storage/日志）→ 返回列表
个人连接测试：卡片「测试」→ POST /test → 展示中性成功/失败与错误码映射（不显示端点/堆栈）
个人连接启停：POST /enable | /disable → 刷新状态
个人连接删除：二次确认 → DELETE /api/mcp/connections/{id} → 列表移除
```

## 9. 阶段实现步骤

1. 核对后端 B8-2 实际契约（平台/个人接口路径、字段、状态枚举、错误码、授权/撤销幂等与审计、凭证仅写语义、传输类型开放范围），差异回写本文件 §5/§6。
2. `api/mcp.ts` + `types.ts`：按 §5 封装；写操作统一 `Idempotency-Key`；类型中**不为凭证设计回显字段**（仅表示「已配置」/掩码）；错误码中文映射集中 `config/constants.ts`。
3. 可用性探测：`utils/feature-availability.ts`（或等价）探测 `/api/mcp/*` 可用性；未就绪时 Tab/页面显示「暂未开通」，不发写请求。
4. `pages/mcp/index`：分段页签 + 平台 MCP 列表/授权/撤销 + 个人连接列表/操作 + 四态。
5. `pkg-mcp/pages/connection-edit/index`：新建/编辑表单、凭证只写不回显、权限/白名单提示、提交与错误处理。
6. `pkg-mcp/pages/tools/index`：工具清单只读展示。
7. 路由接入：`app.json` 注册 `pkg-mcp`、Tab2 指向 `pages/mcp/index`；替换 M0 的占位页。
8. 安全自检：代码检索确认无凭证写入 storage/日志/URL、无 `console.log` 请求体敏感字段、无直连外部 MCP 端点、无 `/api/employees*`/`/api/storefront/agents*`/`/api/ops/*` 调用。
9. 联调与回归：开发者工具 + 真机分别点验，结果分开记录；B8-2 未就绪时以「暂未开通」验收并记录依赖。

## 10. 验收标准

1. 微信开发者工具编译通过、`tsc --noEmit` 通过；主包体积仍 < 2MB；M0–M3 不写入 Token。
2. 真实后端点验（B8-2 就绪后，本地开发身份或 M4 登录后 Bearer）：
   - MCP Tab 可切换平台/个人页签；平台 MCP 列表与 `/api/mcp/platform` 一致；授权/撤销生效且幂等，状态刷新正确；未发布/下架/停用不可授权。
   - 个人连接可新建、编辑、启停、删除、连通性测试、查看工具清单；列表仅展示摘要/掩码，任何接口响应、页面、页签/分享参数、日志、storage 中**不出现凭证明文**；编辑页不回填明文；`auth_expired` 有明确提示。
   - 跨用户/不存在 `connection_id` 显示 404/403 空态，不泄露存在性；请求不带 `user_id`/`tenant_id`。
   - 断开后端/B8-2 未就绪时显示「暂未开通」或错误重试，无假连接/假工具/假授权。
3. 边界审查：
   - 代码检索无 `/api/employees`、`/api/storefront/agents`、`/api/ops/`、外部 MCP 端点直连调用；页面无智能体广场/详情/选择/开始对话文案与组件。
   - 页面/日志不出现内部提示词、路由策略、Skill 清单、模型配置、凭证；无 mock/写死工具数据；样式无硬编码色值、单一字体、触摸目标达标。
4. UI 基线：遵循 M0 tokens 与总览 §2.2 样式基线（列表、状态、弹层、错误态一致）。

## 11. 风险与待确认

| # | 事项 | 处理 |
|---|---|---|
| 1 | **B8-2 未实现**（`/api/mcp/*` 全部规划接口） | 入口显示「暂未开通」；页面/组件可先按契约准备；未联调不标记完成；不显示假连接/假授权 |
| 2 | 平台/个人 MCP 字段与状态枚举未定稿 | 以 B8-2 实际契约为准并回写 §5/§6；前端类型按实际调整，不硬编码路径 |
| 3 | 凭证只写不回显的前端落实 | 表单字段用 `password` 类型、编辑不预填、接口响应不消费凭证字段；安全审查确认无日志/ storage/ URL/剪贴板残留；后端仍为最终防线（仅返回掩码/已配置） |
| 4 | 传输类型与安全边界（M-09） | **V1.0 冻结：第一版不开放 stdio/本地命令/任意 URL/IP**；仅平台审核 HTTP(S)/SSE + 域名白名单 + SSRF 防护；前端对未开放类型禁用并说明 |
| 5 | SSRF/恶意工具描述/工具越权（97） | 服务端校验协议/域名、工具白名单、参数 schema、权限与确认策略；前端仅展示脱敏工具描述，不信任外部工具返回内容 |
| 6 | 平台 MCP 修改/下架与个人连接并发 | 授权/撤销/删除幂等；状态以服务端为准刷新，不缓存绕过；错误提示中性 |
| 7 | 个人连接数量/规模与性能 | 列表分页、工具清单懒加载；首版不做批量导入；性能以 92 V1.2 实测为准，不写死容量 |
| 8 | 与自动路由的联动（94） | 仅已授权、已启用、健康检查通过的 MCP 能力可被后端路由选中；前端不展示路由细节，由后端保证 |

## 12. 交付物

- `api/mcp.ts`、`pages/mcp/index`、`pkg-mcp/pages/connection-edit/index`、`pkg-mcp/pages/tools/index`、`components/mcp/*`、`app.json` 分包与 Tab 注册；
- 开发者工具编译/`tsc --noEmit` 通过记录与用户点验步骤；
- 安全自检记录（凭证不回显、无日志/storage/URL 残留、无智能体接口调用、无直连外部 MCP）；
- 实现后将实际接口契约差异回写本文件 §5/§6 与「实现记录」小节。

---

## 13. 统一规划对齐（依据《苍擎消费端整体规划》V2.4 / 01 V2.2 / 02 计划 V1.4 / 91 V1.2 / 92 V1.2 / 计费 V2.7 / 身份 V1.5 / 94 V1.0 / 97 V1.0）

| 项 | 内容 |
|---|---|
| 对应 02 阶段 | 小程序 M2（原“智能体广场与详情”已取消；与 Web P2 并行为 MCP 管理与连接） |
| 后端前置包/迁移 | **B8-2**（自动路由/MCP 双模式/微信渠道迁移包中的 MCP 部分，编号按 B0 唯一迁移编号总表）：`ops_mcp_profile`/`user_mcp_grant`/`user_mcp_connection`/`mcp_invocation_log` 等；接口 `/api/mcp/platform`、`/api/mcp/platform/{profile_id}/grant|revoke`、`/api/mcp/connections*`；凭证加密复用 `CredentialCipher`；不修改 Core |
| 前置依赖 | M0、M1；B8-2；B1（M4 后真实 Bearer）；97 安全基线；待确认：M-09（传输类型/域名白名单/确认策略）、平台 MCP 工具摘要展示字段、个人连接字段与状态枚举 |
| 本阶段不做 | 取消智能体 Tab/广场/详情/开始对话；不调用 `/api/employees*`、`/api/storefront/agents*`；不做消费端 Skill 管理与选择；不展示内部提示词/路由策略/Skill/模型配置/凭证；不直连 MCP 服务器；不跨用户共享；不提供平台 MCP 运营配置；不写死工具/连接数据；不传 `user_id`/`tenant_id`；不跨工程 import |
| 交付物与验收补充 | 除 §10 外：平台 MCP 授权/撤销幂等与审计；个人连接 CRUD/启停/测试/工具清单真实接口；凭证不出现在响应/页面/日志/storage/URL/分享参数；跨用户 404/403；未就绪显示「暂未开通」；无 mock/硬编码色值/单一字体；真实 token 仅在 M4 后使用 |
| 风险与未就绪降级 | B8-2 未就绪：Tab 内容显示「暂未开通」，不显示假连接/假授权；凭证回显风险：后端掩码 + 前端不回填 + 安全审查；测试失败/鉴权过期：中性提示与重新授权引导；平台下架/停用：按后端状态禁用并说明；工具描述/malicious schema 由后端与 97 过滤 |
| 对应规则/T 决策 | P-11（统一 AI 助手/取消广场、选择、Skill 管理）、P-12（MCP 双模式）、P-17（凭证与内部能力安全）；94 §2；97；T-06（不越权/不读他人用户数据）、T-14（不触达 Core 数据）；M-09 |
| 技术约束与性能门禁（91/92） | 基于模块化单体统一业务后端，消费端只调 BFF `/api/mcp/*`；不新建小程序专用后端/微服务；凭证仅在服务端使用；第一版单实例，工具/连接列表性能以 92 V1.2 阶段四实测为准，不写死容量/SLO/硬件（未实测标「待测试确定」） |
| UI 组件与样式基线（页面样式.md） | 沿用 M0 tokens 与总览 §2.2 基线（列表/状态标签/弹层/输入表单/错误与未开通态）；单一字体、触摸目标 ≥88rpx、`cq-mini-` 前缀；不接入 CloudBase/第三方模型/前端工具 handler；凭证输入用密码型控件不回显 |
