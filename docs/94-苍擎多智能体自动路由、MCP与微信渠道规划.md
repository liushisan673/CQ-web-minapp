# 94 · 苍擎多智能体自动路由、MCP 与微信渠道规划

> 元数据：状态=规划（未开工；不修改代码、Migration、API 实现、Core、部署配置） | owner=苍擎线 | 版本=V1.0（2026-12-23，本轮需求新增专项）  
> 上游依据：[苍擎消费端整体规划](CQ-Web-miniapp/苍擎消费端整体规划.md)（V2.4）、[01 数据模型](CQ-Web-miniapp/01苍擎统一业务规则与数据模型规划.md)（V2.2）、[02 阶段计划](CQ-Web-miniapp/02-苍擎三端开发阶段拆分与依赖计划.md)（V1.4）、[91 目标架构](91-苍擎平台目标架构设计与改造实施规划.md)（V1.2）、[93 Core 性能优化与架构演进](93-苍擎CoreAI执行引擎性能优化与架构演进专项规划.md)（V1.0）、[97 提示词与内部能力安全](97-苍擎Agent提示词与内部能力安全防护规划.md)（V1.0）、[计费规划](CQ-Web-miniapp/智能体平台积分与用量计费中心实施规划.md)（V2.7）  
> 定位：定义“消费端不再选择智能体”后的后端自动路由体系、MCP 双模式管理与隔离、微信登录/支付与微信 AI 渠道分离及消息流转。

## 0. 一页速览

| 主题 | 结论 |
|---|---|
| 消费端定位 | 统一 AI 助手：用户直接进入 AI 对话，不需要也不允许选择智能体；取消智能体广场、智能体选择入口、消费端 Skill 技能管理与技能选择、消费端 Diff 代码审查/接受/拒绝/回滚 |
| 保留调用能力 | 后端现有 Agent、Skill、Workflow、Tool、MCP、Team 等执行能力**全部保留**，由自动路由按策略选择与编排；不因取消广场删除或弱化内部能力 |
| 自动路由 | 后端在产品服务侧完成“请求识别 → 候选能力目录 → 路由决策 → Run 创建 → Core 执行（含多智能体协作边界）”，前端只展示对话与必要的用户确认，不暴露内部调度细节、提示词、路由标签与 Skill/Agent 标识（可按产品要求展示中性执行进度） |
| 路由失败 | 分级处理：澄清追问 → 默认安全助手兜底 → 明确失败提示；不静默切换到无权限/未上架/停用智能体；路由与执行异常可观测、可审计 |
| 权限与身份 | 路由继承当前用户可信身份上下文（`user_id`、租户、会话归属、授权范围）；不得提升权限或使用平台运营身份；智能体/工具/MCP 权限在服务端校验 |
| 计费归属 | 一次用户请求对应一个根 Run 与同一用户账户；多智能体/子任务/工具/MCP 调用沿用根 Root 计费上下文，不重复预扣/结算，不新建第二账户（计费 V2.7） |
| MCP 双模式 | ① 平台运营配置并发布 MCP，用户授权后使用；② 用户在个人工作区自行配置与管理 MCP；所有权、配置范围、凭证存储、连接权限、调用权限、隔离机制分别定义；**MCP 凭证不暴露给模型或前端** |
| 微信两类能力分离 | A. 平台基础集成：微信登录、微信支付；B. 微信 AI 渠道：用户将苍擎连接到微信（首版规划为公众号渠道，可扩展），在微信侧与 AI 交互；两者身份体系、配置、消息流转、权限边界独立，不混为同一模块 |

## 1. 多智能体自动路由体系

### 1.1 设计目标与原则

1. 用户无感：不要求用户理解“智能体/员工/技能”概念；每次对话由后端选择最合适的能力完成请求。
2. 复用优先：路由结果映射到既有 `employee`/`agent_version`/Workflow/Team 执行，不新建执行引擎、不修改 Core。
3. 安全优先：只从“已发布、已上架/启用、未紧急停用、对当前端可见且当前用户有权使用”的能力中选择；Skill/Tool/MCP 的启用仍受服务端权限与安全策略约束（见 97）。
4. 可解释但不对客暴露内部：内部记录路由决策（候选集摘要、规则命中、模型分类摘要、最终选择、失败原因），用于运营排障与审计；对客只返回自然回答或必要澄清，不展示内部 Agent/Skill 名称、提示词与配置。
5. 可降级：路由分类器/模型不可用时回退到规则路由或默认助手；不得因路由服务故障阻断基础对话（除非安全策略要求拒绝）。
6. 不编造能力：不使用不存在的智能体/工具；能力目录来自真实已发布版本与真实可用连接。

### 1.2 端到端流程

```text
用户消息（Web / 小程序 / 微信渠道）
  │  认证上下文：user_id / session / client_type / 当前个人项目
  ▼
[1] 请求识别（意图/任务类型/所需能力/附件与上下文/风险与敏感度）
  │  规则 + 可选轻量模型分类；输出结构化 feature（不直接执行）
  ▼
[2] 候选能力构建（能力目录 Read Model）
  │  过滤：租户/端可见、上架/启用、安全状态正常、用户授权、MCP 授权可用、模型/工具可用
  ▼
[3] 路由决策
  │  优先级：显式业务规则/策略 → 场景路由 → 语义匹配/分类器 → 默认助手兜底
  │  决策输出：route_mode(single_agent / workflow / multi_agent) + 目标(employee_id + agent_version_id / workflow)
  │  多智能体协作仅满足 §1.5 条件时启用
  ▼
[4] 创建/复用个人 Session 与 Run（幂等）
  │  产品侧：幂等检查 → Run 准入 → Session 租约 → 计费预检/预扣（B5 后）→ 记录 route decision
  ▼
[5] 调 Core 执行（默认稳定；Core 内部优化按 93 独立立项）
  │  绑定 root agent_version + 执行快照；子智能体/工具/Skill/MCP 由 Core/适配器按策略执行
  │  权限继承、凭证服务端注入（模型不可见）、工具调用服务端鉴权
  ▼
[6] 事件流/结果回传与计费
  │  SSE 事件对客裁剪（不泄露内部配置/路由细节）；Usage 落库与结算分离；根 Run 统一计费
  ▼
[7] 路由/执行审计与运营统计
     agent_route_decision + agent_run_binding + 现有审计/观测
```

### 1.3 请求识别

- 输入：当前消息文本、会话上下文摘要（受隐私与最小必要限制）、附件类型/元数据、客户端类型、最近轮次意图（可选）、风险标记（如涉及凭证/越权请求/提示词提取尝试）。
- 输出（内部结构化，不直接回传）：`intent_key`（可枚举 + 自由摘要）、`task_type`、`needed_capabilities`（检索/文档/数据/代码/图像等仅限真实支持能力）、`complexity`（单步/多步）、`requires_user_confirm`、`risk_flags`、`language`。
- 实现方式：规则关键词/场景配置优先；可选用平台内部小模型/现有模型做分类，但分类调用需计入平台成本/观测，不向用户暴露，且分类结果不得作为授权依据。
- 提示词注入/提取意图识别：命中高风险特征时进入安全策略（见 97），可拒绝执行敏感工具调用或输出安全提示；路由不得因用户诱导而选择高权限工具。

### 1.4 路由决策

1. **能力目录（Route Catalog，读模型）**：来源包括已发布 `agent_version`、`ops_agent_profile`（仅内部用于可见性/状态，不作为消费端展示）、Workflow 定义、可用 Skill/Tool/MCP 摘要（不含凭证/提示词全文）、模型可用性、端能力标记。目录可由任务定期刷新或查询时聚合，带版本号缓存（Redis 可缓存只读摘要，失效回源）。
2. **规则优先级（建议，可配置）**：
   - 平台安全/合规策略（禁止类请求直接拒绝或引导）；
   - 明确业务场景规则（如“定时任务配置”“文档处理”“知识问答”）；
   - 智能体声明的路由元数据（场景标签、能力标签、端适用范围、优先级权重；由内部配置/发布快照产生，消费端不可见）；
   - 语义分类/相似度匹配（仅在规则未命中或分数不足时）；
   - 默认安全助手兜底（平台配置的默认 `agent_version`）。
3. **硬性过滤（先过滤后打分）**：`listing_status` 允许（见下）、`safety_status=normal`、`employee.status=active`、适用端匹配、当前用户可用（账号状态/租户/风控）、依赖的模型 Provider/工具/MCP 健康且已授权。已下架/暂停/紧急停用/密钥失效的智能体不得被路由；暂停/下架时的存量会话按其状态机规则处理（01 T-10）。
4. **版本绑定**：路由选中的是“当前有效 `agent_version`”，写入 `agent_run_binding` 与 `agent_route_decision`；同一会话历史不自动漂移版本；审批恢复沿用原版本/快照。
5. **可观测**：记录决策来源（`rule/policy/classifier/fallback`）、规则/版本、候选数量与最终结果、耗时、失败原因；不记录完整敏感输入到普通日志（按脱敏规范）。

### 1.5 多智能体协作的适用边界

仅当同时满足以下条件时允许 `route_mode=multi_agent`（复用 Core 现有 Team/Planner/子智能体/Workflow 能力，不新增 Core 机制）：
1. 任务天然需要多个不同能力域（如“检索内部知识 + 生成文档 + 汇总”），单智能体无法可靠完成；
2. 已有经过验证的 Workflow/Team 定义或平台明确配置的多智能体策略，且各子智能体已上架可用；
3. 协同过程对用户可理解（必要的进度/确认），且不会突破权限或隐私边界；
4. 计费与执行可归属到同一根 Run/用户（见 §1.7）。

默认第一版**以单智能体路由为主**；多智能体协作按配置/场景逐步开放（开关可配置），不因开放而向消费端暴露编排细节。禁止：为所有请求默认并行多智能体；子智能体自行越权调用工具/MCP；跨用户共享上下文。

### 1.6 路由失败与异常处理

| 场景 | 处理 |
|---|---|
| 意图不清晰/缺少必要输入 | 返回澄清追问（不创建 Run 或创建轻量澄清，不扣费）；不猜测高风险操作 |
| 无匹配能力/所有候选不可用 | 回复能力不可用说明（可提示联系平台），不伪造执行；记录决策失败与原因；可引导使用已有通用能力 |
| 分类器/路由模型超时或异常 | 回退规则路由 → 默认助手；记录降级原因与告警；不阻断基础对话 |
| 选中智能体在创建 Run 前被下架/紧急停用 | 重新过滤并尝试次优候选；若仍不可用则按无匹配处理；不允许绕过安全状态执行 |
| 权限不足/未授权凭证 | 服务端拒绝该工具/MCP 调用并返回中性说明（不泄露内部配置/凭证细节）；Run 可继续完成其他安全步骤或失败 |
| Core 创建失败/结果未知/执行超时/取消 | 沿用 91/B5 既有规则：明确失败释放预扣；结果未知不重复创建、不盲目退款；超时/取消按既有 Run 状态机；路由层不改 Core |
| 模型/工具内容触发安全策略（注入/提取/越权） | 按 97 安全策略拦截/脱敏/拒绝，不因路由或重试绕过；记录安全审计 |
| 路由记录/目录读取异常（非核心路径） | 基础对话可降级到默认助手；目录异常不得选择未经验证/未上架能力 |

所有路由失败与降级均不得向用户展示内部堆栈、配置、模型名/凭证或“已成功”假象。

### 1.7 权限继承、身份传递与计费归属

1. **身份传递**：路由与执行只信任认证上下文解析出的 `user_id`、租户、会话与当前项目授权；禁止从消息文本/前端参数读取 `user_id/tenant_id/role` 作为授权依据；子智能体、Workflow、工具、MCP 调用继承根请求的用户与租户范围，且只能缩小不能扩大（最小权限）。
2. **访问校验点**：路由候选过滤（服务端）、工具/MCP 调用前（服务端 ToolRouter/权限校验）、资源读取（项目/文件/知识库 owner 或 scope 校验）、MCP 凭证使用（服务端代理注入）。任何环节不得以“内部调用”为由绕过。
3. **运营身份隔离**：执行不得使用平台运营身份、租户管理员身份或全局数据权限；系统内部定时/后台任务如需执行必须有明确归属 `user_id`（定时任务归属规则见计费规划）。
4. **计费归属（V1.0 冻结模型）**：统一区分 **Logical Request**（用户一次逻辑请求，可用幂等键/`logical_request_id` 标识）、**Execution Run**（实际 Core 执行记录，可包含子执行/重试/恢复，一个逻辑请求可有多个 Execution Run/Core `run_id`）与 **Billing Context**（统一计费根上下文）。一次逻辑请求归属**同一根 Billing Context**（绑定当前 `user_id` 与个人账户），根 `billing_context` 不再假设只能对应一个 `core_run_id`；多智能体/子智能体/Planner/记忆压缩/Team 等 Child Execution 共享 `root_billing_context_id`/`root_context_id`，不重复预扣/结算；**不得对允许共享的 `root_context_id` 关系错误地加唯一约束**，有效结算唯一性按 V2.6/V2.7 `billing_settlement` 对 billing context 的幂等边界实现。工具/MCP/Skill 默认只计量不额外收费（保持计费 V2.7 基线）；微信渠道与 Web/小程序同一 `user_id` 共用同一账户。路由本身不额外扣费（如未来需要，另行评审，不在本轮变更）。
5. **审计**：`agent_route_decision` 记录用户/会话/请求引用/选择/降级；敏感业务操作仍写既有审计；运营查询路由记录需权限且不包含私人消息正文（除非合法授权排障流程，见 01/运营端边界）。

### 1.8 数据模型（逻辑/物理建议，迁移包 B8）

- `agent_route_policy`：`policy_id PK`、`name`、`priority`、`match_json`（意图/场景/能力/端/条件枚举白名单）、`target_type(agent/workflow/team)`、`target_ref`、`target_agent_version_id?`、`enabled`、`version`、`created_by`、`created_at`、`updated_at`。
- `agent_route_catalog`（可选物化读模型）：`catalog_id PK`、`tenant_id`、`employee_id`、`agent_version_id`、`capabilities_json`（脱敏元数据）、`visible_clients_json`、`route_enabled`、`catalog_version`、`refreshed_at`；可由任务重建，不作为消费端接口。
- `agent_route_decision`：`decision_id PK`、`logical_request_id?`、`root_billing_context_id?`、`user_id`、`session_id?`、`run_id?`（根/首次执行 Run，可为空）、`message_ref?`、`client_type`、`channel_type`、`intent_key?`、`route_mode(single_agent/workflow/multi_agent)`、`decision_source(rule/policy/classifier/fallback/clarify)`、`selected_employee_id?`、`selected_agent_version_id?`、`candidates_summary_json`（脱敏摘要）、`status(selected/clarify/no_match/fallback/failed)`、`fallback_reason?`、`latency_ms?`、`created_at`；索引 `(user_id, created_at)`、`(run_id)`、`(logical_request_id)`、`(created_at)`。
- `agent_run_binding` 增列：`logical_request_id?`、`root_billing_context_id?`、`route_decision_id?`、`route_mode?`（具体列名实施时与 B2/B5 表对齐，不修改 Core）；多个 Execution Run/Child 可共享同一 `root_billing_context_id`，不对该列加唯一约束。
- **Logical Request / Execution Run / Billing Context 关系**：`logical_request_id` 标识一次逻辑请求；`billing_context` 保存根上下文（`root_context_id` 自引用标识归属，根为空或自身）；一个根 Context 下允许一个或多个 Execution Run（含 Team 子任务/重试/恢复）；有效结算唯一性由 V2.6/V2.7 的 `billing_settlement` 对 billing context 的约束保证，不假设单一 Core `run_id`。
- 迁移编号由 B0 唯一总表冻结；PG + SQLite 双份。

## 2. MCP 双模式管理

### 2.1 两种模式与所有权

| 维度 | 平台 MCP（模式 A） | 个人 MCP（模式 B） |
|---|---|---|
| 所有者 | 平台（运营/平台管理员） | 用户本人（`user_id`） |
| 配置/发布 | 运营端配置、测试、发布；底层连接配置可复用/受控对接 `mcp_connector`（平台/租户级）与密钥密文 | 用户在个人工作区（Web/小程序）新增/编辑/删除/启停自己的 MCP 连接 |
| 凭证存储 | 服务端加密存储（`env_cipher`/`config_cipher`，主密钥管理），仅服务端连接器使用 | 同样服务端加密存储，按 `user_id` 隔离；**不返回前端、不注入模型提示词** |
| 使用方式 | 用户授权/启用平台发布的 MCP 后使用（按平台授权范围与工具白名单）；也可由路由自动发现并调用已授权能力 | 仅当前用户可用；可授权给当前用户的会话/智能体调用；不得跨用户共享 |
| 权限范围 | 平台定义工具清单、适用范围（端/场景）、级别与限流；运营发布需权限+审计 | 用户决定启用/禁用与工具范围；服务端仍做参数/权限/安全校验，用户不能因此获得平台权限或越权资源 |
| 隔离 | 平台配置与租户/平台数据边界；不同用户授权互不影响 | 按 `(user_id, connection_id)` 强隔离；连接凭证与调用结果仅本人；跨用户统一 404/403 |
| 消费端展示 | 可浏览/授权可用平台 MCP（不暴露内部凭证/敏感配置） | 个人工作区 MCP 管理页（连接状态、授权范围、最近错误摘要） |

> **V1.0 冻结（2026-12-23）— 个人 MCP 首版安全边界**：消费端个人 MCP **第一版不开放 stdio、不开放本地命令执行、不开放任意 URL/IP**；仅允许经平台审核的远程 HTTP(S)/SSE 连接方式（个人仅可填写平台域名白名单允许的远程端点；平台 MCP 由运营发布审核）；必须实施域名白名单与 SSRF 防护（DNS 解析结果校验、禁止私网/回环/链路本地/云元数据地址、重定向逐跳校验、禁止 IP 直连/本地路径/环境变量）；`stdio`/本地命令仅保留在平台受控连接器（控制台/内部），未来另行评审；平台 MCP 关联现有 `mcp_connector` 的字段/唯一约束/引用保护在 B8-2 按实际 migration 冻结。

### 2.2 管理与调用规则

1. **凭证不暴露**：所有 MCP 凭证（环境变量、Header、OAuth Token、证书等）加密存储，只在服务端连接器进程内解密用于外部连接；模型上下文/工具声明/前端接口/日志/审计/错误信息均不得出现明文或可还原凭证；对外仅返回掩码/“已配置”。
2. **工具调用服务端校验**：模型只能看到工具名、用途描述与参数 schema（经脱敏/白名单裁剪），实际调用由服务端代理执行：校验当前 `user_id`/会话授权、MCP 连接状态、工具白名单、参数 schema、资源权限、频率/超时；高风险工具按策略需用户确认（复用现有审批/确认机制）；不依赖模型自行遵守限制。
3. **发布与审核**：平台 MCP 由运营端管理（草稿→测试/连通性校验→发布→下架/紧急停用），必须记录版本与操作审计；下架/停用后禁止新调用并阻断相关工具；个人 MCP 由用户自行管理，平台可对违规端点/工具做安全拦截与告警（策略不读取明文凭证）。
4. **凭证生命周期**：支持替换/轮换/失效（OAuth 过期标记 `auth_expired` 并提示重新授权）；删除连接时停用并清理凭证与缓存；审计记录操作但不记录密钥值。
5. **错误与降级**：MCP 不可达/鉴权失败/超时按工具调用边界处理（只读可按配置有界重试；外部写不幂等不得盲目重试，见 92 §6.4）；向用户展示中性错误与重试/检查连接提示，不泄露内部端点与凭证。
6. **与路由的关系**：平台/个人 MCP 作为能力目录中的可用工具来源；只有已授权、已启用且健康检查通过的能力可被路由选中；MCP 工具的权限与审批仍受 97 安全策略约束。

### 2.3 数据模型（B8 建议）

- 平台 MCP：
  - 复用现有 `mcp_connector`（`tenant_id + name`，`command/args_json/env_cipher/cwd/enabled/timeout_seconds`）；
  - `ops_mcp_profile`：`profile_id PK`、`tenant_id`、`connector_name`（关联 `mcp_connector`，逻辑外键）、`display_name`、`description`、`category`、`icon_ref?`、`transport_type(stdio/sse/http)`、`endpoint_ref?`（非敏感地址/配置引用）、`auth_mode(none/env/oauth/header)`、`visible_clients_json`、`allowed_tools_json`、`tool_policy_json`（只读/写/需确认等白名单）、`listing_status(draft/published/paused/delisted)`、`safety_status(normal/emergency_suspended)`、`version`、`published_by/published_at`、`created_at`、`updated_at`。
  - `user_mcp_grant`：`grant_id PK`、`user_id`、`profile_id`、`status(active/revoked)`、`granted_at`、`revoked_at?`、`UNIQUE(user_id, profile_id) WHERE status='active'`（或由状态条件保证）。
- 个人 MCP：
  - `user_mcp_connection`：`connection_id PK`、`user_id`、`display_name`、`transport_type(http/sse；第一版无 stdio/本地命令)`、`endpoint_url`（服务端校验平台域名白名单、SSRF/DNS/重定向/内网地址拦截）、`domain_whitelist_version?`、`config_cipher`（加密 JSON：headers/oauth 等；不存本地命令/环境变量）、`auth_type`、`enabled`、`status(active/disabled/auth_expired/error)`、`last_connected_at?`、`last_error_code?`、`allowed_tools_json?`（用户可选工具范围，服务端可进一步裁剪）、`created_at`、`updated_at`、`deleted_at?`。
- 调用审计：`mcp_invocation_log`（可选，或复用现有工具审计）：`invocation_id PK`、`user_id`、`source_type(platform/personal)`、`source_id`、`root_billing_context_id?`、`route_decision_id?`、`agent_run_binding_id?`、`session_id?`、`run_id?`、`channel_type?`、`tool_name`、`args_digest?`（脱敏/摘要，不存敏感参数）、`decision(allow/deny/need_confirm)`、`status`、`duration_ms?`、`error_code?`、`created_at`。
- 约束：MCP 相关表不得保存明文凭证；`env_cipher/config_cipher` 使用现有 `CredentialCipher`/主密钥加密；消费端接口永不返回密文或完整配置。

### 2.4 API 规划（消费端 `/api/*`）

| 方法 | 路径（建议） | 说明 |
|---|---|---|
| GET | `/api/mcp/platform` | 当前用户可用的平台 MCP 列表（白名单展示字段 + 是否已授权/启用状态） |
| POST | `/api/mcp/platform/{profile_id}/grant`、`/revoke` | 授权/撤销使用平台 MCP（幂等、审计；权限/状态服务端校验） |
| GET/POST | `/api/mcp/connections` | 个人 MCP 连接列表（仅摘要/掩码，不返回凭证）/ 新建 |
| GET/PATCH/DELETE | `/api/mcp/connections/{connection_id}` | 详情（不含凭证）/更新（凭证字段只写不回显）/删除（软删+停止调用） |
| POST | `/api/mcp/connections/{connection_id}/test`、`/enable`、`/disable` | 连通性测试（服务端执行，返回中性状态）、启停 |
| GET | `/api/mcp/connections/{connection_id}/tools` | 可用工具清单（脱敏 schema，服务端按权限裁剪） |

运营端：`/api/ops/mcp/profiles*`（列表/详情/草稿/发布/暂停/下架/紧急停用/修订/权限 `ops.mcp.read|manage|emergency_manage`）；路由策略管理 `/api/ops/route-policies*`（权限 `ops.routing.read|manage`，内部配置，不向消费端暴露）；运营端不展示/不导出用户 MCP 凭证。

## 3. 微信两类能力：基础集成 vs 微信 AI 渠道

### 3.1 清晰分离

| 能力 | 微信登录（基础集成 A1） | 微信支付（基础集成 A2） | 微信 AI 渠道（B） |
|---|---|---|---|
| 目的 | 身份认证/账号绑定 | 充值支付 | 用户在微信侧与苍擎 AI 对话 |
| 归属模块 | 身份认证（`第三方身份认证` V1.5） | 计费支付（计费 V2.7） | 渠道接入（本文） |
| 身份实体 | `auth_identity`（provider `wechat:web` / `wechat:miniapp` / `wechat:oa`）+ `auth_session` | 订单/支付交易，不建立新用户身份 | `wechat_channel_binding`（绑定到已有 `user_id`），**不是登录凭证** |
| 配置 | OAuth provider 配置（AppID/Secret/回调） | 商户号/证书/回调（`billing_payment_channel`） | `wechat_channel_config`（公众号 AppID/Secret/Token/EncodingAESKey/回调等，密文） |
| 消息流转 | 仅授权码/回调，登录会话建立 | 支付/退款回调 | 入站消息 → 绑定解析 → 用户会话/Run → 出站回复 |
| 权限边界 | 授权后建立平台账号会话 | 仅本人订单与支付 | 仅绑定用户本人的会话与能力；未绑定不执行 AI；不能执行需高安全操作（绑定/解绑/支付/注销等应引导到 Web/小程序完成） |

> 严禁把 `auth_identity` 的 OpenID/UnionID 直接当作渠道绑定或反向用渠道绑定替代登录；两者可以指向同一 `user_id`，但各自独立存储、独立状态与审计。OpenID、UnionID、微信昵称必须分字段存储与展示，不得混称为“微信号”。

### 3.2 微信渠道配置与接入（B）

1. **渠道配置（运营端）**：`wechat_channel_config` 保存渠道类型（首版 `wechat_official_account` 公众号，预留服务号/其他）、`app_id`、密文凭证、回调地址、启停状态；运营配置需独立权限（`ops.channel.read|manage`）、二次确认/reauth/审计；密钥只写不回显；未配置/未通过校验时渠道显示不可用，不伪造。
2. **绑定流程**：用户在 Web/小程序登录后进入“微信渠道”设置，选择启用/生成一次性绑定码或扫码关注并提交绑定码 → 平台校验渠道来源 OpenID 与一次性绑定码 → 创建/更新 `wechat_channel_binding`（绑定到当前 `user_id`）；一个渠道下一个 OpenID 只能绑定一个活跃 `user_id`，一个用户可在同一渠道绑定一个活跃 OpenID；冲突不自动覆盖/合并；解绑需登录态 + 二次确认，解绑后停止入站处理并记录审计。首版不通过纯微信内消息完成绑定（防身份冒用），具体交互按微信平台能力确认。
3. **入站消息流转**：微信回调（验签/解密）→ 按 `external_msg_id` 幂等落库 `wechat_channel_inbound` → 解析 `open_id` → 查找活跃 `wechat_channel_binding`：
   - 未绑定/已解绑：返回引导绑定说明（不含用户数据），不创建 Session/Run；
   - 已绑定且账号正常：映射到该 `user_id`，获取/创建渠道会话（`session` 增加 `client_type='wechat_channel'` 或复用既有 session + binding 关联，具体字段 B8 对齐 B2 的 `session.client_type`）、进入自动路由（§1）创建 Run；计费归该用户账户；渠道消息与 Web/小程序同一用户数据可见范围一致（继承其个人工作区/项目权限，不额外扩大）。
   - 账号停用/注销冷静期/删除：拒绝 AI 执行，返回中性提示，不泄露状态细节；审计脱敏。
4. **出站回复**：Run 事件汇总/完成结果通过 `channel_outbox`（复用 91 既有 outbox 机制，补租约/幂等）投递到微信渠道；长回答分段、失败重试仅针对可重试错误；不重复发送（幂等键 `run_id + message_seq/part`）；出站失败不回滚 Run/计费；敏感内容按安全策略脱敏/拒绝输出。
5. **会话与上下文**：渠道会话与 Web/小程序共用同一 `user_id` 的会话归属；用户可查看渠道会话历史（在 Web/小程序）；渠道内不展示内部智能体/路由/Skill/提示词；渠道侧不支持或受限的能力（文件上传下载、复杂审批、支付、账号安全、MCP 配置等）引导到 Web/小程序，不伪造入口。
6. **消息类型边界**：首版支持文本消息与必要的安全提示；图片/语音/文件等按微信能力与后端解析能力逐步评估，未支持时返回明确不支持说明（不静默丢弃）；不允许渠道消息触发未授权的高风险工具/外部写操作，涉及外部副作用需在 Web/小程序确认或按安全策略拒绝。
7. **审计与限流**：入站/绑定/解绑/出站失败均记录审计（脱敏，不打印完整消息到普通日志）；按渠道/OpenID 做接入限流与防重放（签名校验+时间戳/nonce 策略），避免消息风暴影响在线服务。

### 3.3 数据模型（B8 建议）

- `wechat_channel_config`：`channel_id PK`、`channel_type`、`name`、`provider_id`、`app_id`（唯一）、`app_secret_cipher`、`token_cipher`、`aes_key_cipher?`、`callback_url`、`status(draft/enabled/disabled)`、`version`、`created_by`、`updated_by`、`created_at`、`updated_at`；密钥密文存储、不回显。
- `wechat_channel_binding`：`binding_id PK`、`user_id`、`channel_id`、`open_id`、`union_id?`（辅助，不作为绑定键）、`wechat_nickname?`（展示用，可空、可更新）、`status(active/unbound/revoked)`、`bound_at`、`unbound_at?`、`last_inbound_at?`；唯一约束保证同一渠道一个 OpenID 仅一个 active 绑定；索引 `(user_id, channel_id, status)`。
- `wechat_channel_inbound`：`inbound_id PK`、`channel_id`、`open_id`、`external_msg_id`（`UNIQUE(channel_id, external_msg_id)` 幂等）、`msg_type`、`content_digest`/`content_ref`（正文按最小必要与保留期存储/加密，或仅保存处理所需引用）、`received_at`、`status(received/processed/duplicate/ignored/failed)`、`binding_id?`、`user_id?`、`session_id?`、`run_id?`、`error_code?`。
- 出站复用 `channel_outbox`（建议增列/约定 `channel_type`、`binding_id`、幂等键），不新建第二套重试平台。
- 绑定一次性码复用 `auth_verification`（新增 purpose `wechat_channel_bind`）或独立表，哈希存储、TTL、一次性消费。

### 3.4 API 规划

- 消费端（Web/小程序，需登录）：`GET /api/wechat-channel/status`（当前用户绑定状态，脱敏）、`POST /api/wechat-channel/bind-code`（生成一次性绑定码）、`DELETE /api/wechat-channel/binding`（解绑，reauth/确认）、`GET /api/wechat-channel/bindings`（仅本人）。
- 渠道回调（匿名白名单，验签）：`GET/POST /api/channels/wechat/{channel_id}/callback`（GET 验签回显，POST 入站消息；限流/防重放；不返回敏感信息）。
- 运营端：`/api/ops/wechat-channels*`（配置/启停/测试/回调状态摘要，权限 `ops.channel.read|manage`）；不读取/导出用户消息正文；渠道用户统计仅聚合脱敏。

## 4. 风险、待确认与验收

### 4.1 待确认事项

| 事项 | 说明 | 建议 |
|---|---|---|
| 微信渠道首版形态 | 公众号（服务号/订阅号）或企业微信等 | 首版以公众号渠道为规划基线，具体能力（客服消息窗口、模板/订阅消息限制、认证服务号资质）由商务/微信平台确认；未就绪不承诺功能 |
| 路由分类实现 | 纯规则/规则+模型分类 | 首版规则+可配置语义匹配，模型分类可灰度；不误分类执行高风险工具，分类附加成本可观测 |
| 默认助手智能体 | 平台默认 `agent_version` 的选定与运营维护 | 由内部配置指定，发布/切换走版本与审计；不可用时有明确失败提示 |
| 个人 MCP 首版边界 | 是否允许个人 MCP `stdio`/本地命令、可访问域名范围 | **V1.0 已冻结：第一版不开放 stdio、不开放本地命令执行、不开放任意 URL/IP；仅允许平台审核的 HTTP(S)/SSE + 域名白名单 + SSRF（DNS/重定向/内网地址）防护；stdio 仅平台受控连接器保留** |
| 个人 MCP 凭证加密与密钥轮换 | 复用 `CredentialCipher`/`CQ_MASTER_KEY` | 生产必须配置有效主密钥；轮换支持重新加密任务（规划） |
| 渠道消息内容留存期限 | 隐私与留存策略 | 按最小必要与可配置保留期，正文脱敏/加密存储；与隐私政策保持一致（M-02/M-04） |
| 多智能体协作开放范围 | 哪些场景允许 Team/Workflow | 第一版默认单智能体；按白名单场景灰度开放，不影响取消广场的产品定位 |

### 4.2 风险与应对

- **错误路由/越权**：候选必须硬过滤 + 执行前服务端再校验 + 权限继承测试；高风险操作需确认。
- **提示词/凭证泄露**：路由、MCP 与渠道全部遵守 97；MCP 凭证只在服务端使用；日志/接口脱敏。
- **渠道身份冒用**：绑定必须登录态 + 一次性码，冲突不覆盖，不自动合并；回调验签+幂等+限流。
- **计费争议**：多智能体/渠道统一归因根用户与根上下文；内部记录 route_decision/run_binding 便于追溯；不因内部调用重复扣费。
- **依赖不可用**：MCP/渠道/路由分类器异常有明确降级与提示，不伪造成功。

### 4.3 验收标准（规划）

1. 消费端无智能体广场/选择入口/Skill 管理/Diff 审查入口与接口调用；后端 Agent/Skill/Workflow 能力仍存在且可被路由调用。
2. 路由：意图识别→候选过滤→决策→执行链路可追溯；未上架/停用/未授权能力永不被选中；失败/澄清/降级有明确输出；消费端响应不包含内部提示词/配置/凭证/路由细节。
3. 多智能体：仅在白名单场景启用，权限继承、计费归属根 Run、审计完整；默认单智能体路径稳定。
4. MCP：平台/个人两种模式均可用；凭证不出现在前端响应/模型上下文/日志/审计；跨用户隔离、权限校验、停用/删除/轮换生效；工具白名单与确认策略生效。
5. 微信：登录/支付与 AI 渠道独立；未绑定不执行 AI；绑定/解绑幂等可审计；入站幂等去重、出站不重复；权限与计费归属正确；渠道配置密钥不回显。
6. 压测与安全测试项纳入 92 V1.2 与 97 的安全测试清单，通过标准不预先编造数值。
