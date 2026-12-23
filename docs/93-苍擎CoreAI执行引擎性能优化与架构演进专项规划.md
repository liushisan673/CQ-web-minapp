# 93 · 苍擎 Core AI 执行引擎性能优化与架构演进专项规划

> 元数据：状态=规划（专项规划，未开工；本次仅做代码现状分析、专项规划与文档修订，不修改任何业务代码、Core 代码、Migration、API 实现或部署配置，不执行压测）｜owner=苍擎线｜版本=V1.0（2026-12-23，本轮需求新增专项）
>
> 上游依据：[苍擎消费端整体规划](CQ-Web-miniapp/苍擎消费端整体规划.md)（V2.4）、[01 统一业务规则与数据模型](CQ-Web-miniapp/01苍擎统一业务规则与数据模型规划.md)（V2.2）、[02 三端阶段计划](CQ-Web-miniapp/02-苍擎三端开发阶段拆分与依赖计划.md)（V1.4）、[91 目标架构](91-苍擎平台目标架构设计与改造实施规划.md)（V1.2）、[92 性能容量与压测](92-苍擎平台性能容量规划与压力测试设计.md)（V1.2）、[94 自动路由/MCP/微信渠道](94-苍擎多智能体自动路由、MCP与微信渠道规划.md)（V1.0）、[96 后端基础设施与存储架构](96-苍擎后端基础设施与存储架构规划.md)（V1.0）、[97 提示词与内部能力安全](97-苍擎Agent提示词与内部能力安全防护规划.md)（V1.0）、`docs/STATUS.md`、`docs/90-苍擎平台非功能性需求与系统架构质量现状审查报告.md` 与当前代码核查（`migration CURRENT_VERSION = "068"`）
>
> 定位：本文专门管理 **Core AI 执行层的性能优化、内部执行机制调整与架构演进**。它不重复承担 91 的架构安全/并发治理、92 的容量模型/压测设计、96 的基础设施选型与 94 的产品路由设计；也不取代现有 Core 执行体系的业务规划。
>
> 阅读约定：所有“现状”均来自当前仓库代码，标注文件与行号；“性能风险”如无实测证据一律标为**待验证风险**，不得当作已证实缺陷；“优化方向”均为后续实施内容，**不把规划写成已实现**，**不凭空填写容量、并发、延迟或 SLO 数字**。

---

## 0. 一页速览

| 项 | 结论 |
|---|---|
| 专项定位 | Core AI 执行层（`packages/core` + 产品运行时中真正承载 Agent 执行的 `core_server/cangqing_executor/kernel/connectors/knowledge` 等模块）的性能优化与架构演进专项 |
| 最重要的实施原则 | **先建设三端，再根据实际情况优化 Core**。当前不启动 Core 大规模优化或重构；优先 Web、小程序、运营端、业务后端，以及与现有 Core 的接口联调 |
| 过渡期策略 | 三端开发与联调期间继续使用当前 Core 执行机制；同时补齐必要的性能观测与归因能力，形成可复现基线 |
| 触发机制 | 只有真实业务场景、压力测试或线上数据证明存在明确瓶颈，且归因确认属于 **Core 内部处理**，才进入优化实施流程；不得因“某项技术存在优化空间”直接重构 |
| 现状结论 | 当前执行链路具备 Run 幂等、租约/fencing、事件持久化重放、流式聚合、动态工具发现、MCP 常驻连接、混合检索、Checkpointer、Run 指标与 trace 等基础能力；**存在若干结构性性能风险点，但仓库内尚无真实压测证据证明已构成瓶颈** |
| 重点待验证点 | Core 事件逐条写事件 + 整份 Run 快照、全局 `_persist_lock` 串行写、每 Run 秒级心跳短连接、SSE 持久化路径轮询 DB、Checkpointer 单连接、模型 Provider 外部延迟与 Core 内部开销混在一起、MCP 多工具发现与 stdio 串行、RAG 串行两路与同步外部调用、事件循环中同步重操作 |
| 优化顺序 | P0 观测与归因（三端期同步做）→ P1 产品侧低风险优化（按 91/92 落位，不改 Core）→ P2 有证据的 Core 定点优化 → P3 架构演进（缓存/连接池/多实例等，按证据与 96 规划） |
| 不变边界 | Core 与 CQ 共用契约；允许在确认瓶颈后优化 Core，但不得破坏 Core OpenAPI 契约、Run/Session/幂等/恢复语义、计费 Usage 记录与结算契约、历史 Checkpointer 兼容性与权限边界；专项优化不作为三端常规开发前置 |
| 本次交付 | 新增本文（V1.0）；同步修订整体规划（V2.4）、91（V1.2）、92（V1.2）、02（V1.4）、`README`/`STATUS`/`AGENTS` 中的过时“绝对禁止修改 Core”表述与引用；不改任何代码/Core/迁移/API/部署 |

---

## 1. 专项定位与建设目标

### 1.1 与现有文档的职责边界

| 文档 | 负责内容 | 与本文的边界 |
|---|---|---|
| 苍擎消费端整体规划 | 产品目标、三端定位、总体技术方向与跨端契约 | 本文不改产品口径与三端范围；只承接其 Core 相关约束并同步修订“Core 绝对冻结”的过时表述 |
| 91 目标架构 | 平台目标架构、安全/身份、并发治理、Session 租约/fencing、后台任务、数据库事务与资源、稳定性 | 本文不重复设计外围治理；Core 优化必须在 91 的边界内进行，不绕过 91 的租约/幂等/计费与安全约束 |
| 92 性能容量与压测 | 业务负载模型、容量估算、性能指标口径、压测方案、上线性能验收 | 本文不重定义负载模型与压测方法；优化触发阈值与前后对照测试统一沿用 92 的口径与实测结果 |
| 93 本文 | Core AI 执行层内部执行机制的性能现状盘点、优化方向/优先级、触发与归因、实施/测试/回滚要求 | 只处理“确认属于 Core 执行层内部”的性能与架构演进问题；不把产品侧、基础设施、Provider 外部延迟算作 Core 内部问题 |
| 02 三端阶段计划 | Web / 小程序 / 运营端与后端阶段 B0–B9 的拆分、依赖与验收 | 明确 Core 专项优化**不是三端常规开发的前置条件**；三端先完成现有 Core 能力适配、接口契约检查与基础性能观测 |
| 94 自动路由/MCP/微信渠道 | 多智能体自动路由、MCP 双模式、微信渠道的产品/权限/流程设计 | 94 定义路由策略与 MCP 管理；本文只评估它们加入后对 Core 执行效率的影响与观测口径 |
| 96 基础设施与存储 | Redis、轻量任务队列、Qdrant、对象存储的选型与职责边界 | 本文不另选型；Core 优化若涉及连接池/缓存/向量库/对象存储访问，按 96 的职责边界与接入条件执行 |
| 97 提示词与内部能力安全 | 提示词、Skill、工具/MCP 配置与内部能力安全防护 | 任何性能优化不得削弱 97 的权限、凭证隔离、输出过滤与安全校验 |

### 1.2 建设目标

1. **建立统一的 Core 性能观测与归因基线**：把一次 Run 的时间拆到入口/鉴权、准备、工具发现与注入、规划、Prompt 构建、模型等待、工具/MCP 执行、知识检索、事件持久化、SSE 推送、Checkpointer、终态落库等阶段；区分 Core 内部开销与 Provider/外部依赖延迟。
2. **建立“证据驱动”的优化触发机制**：明确什么现象需要启动优化、由谁归因、需要哪些证据、只有归因到 Core 内部才进入实施。
3. **给出可执行的优化方向与优先级**：优先定点优化，避免无必要整体重写；覆盖 Agent 执行、模型调用、Tool/MCP、RAG/向量、SSE、Checkpointer、数据库/资源、文件/对象存储。
4. **明确兼容边界与验收方法**：所有优化保持业务能力、身份权限、Run/Session 幂等与恢复、计费 Usage/结算契约、历史 Checkpointer 状态兼容，并具备前后对照测试与回滚方案。
5. **与三端开发解耦**：在三端未完成、真实负载未验证前不启动大规模 Core 改造，不影响三端正常开发计划。

### 1.3 实施策略：先建设三端，再根据实际情况优化 Core

执行顺序固定为：

1. 消费端 Web；
2. 微信小程序；
3. 运营管理端；
4. 业务后端相关能力；
5. 三端与现有 Core 的接口联调。

在上述过程中：

- **继续使用当前 Core 执行机制**：不因性能设想提前改动 Core 的 Run 执行模式、事件模型、Checkpointer 或持久化实现。
- **三端开发必须先做的三件事**：
  1. 现有 Core 能力适配（接口契约、字段语义、SSE/审批/取消/产物、错误与终态口径）；
  2. 接口契约检查（`contracts/openapi/core.yaml` 与 `CoreRequest`/事件类型/错误码兼容，不靠前端隐藏兜底）；
  3. 基础性能观测（至少在联调环境能采集 Run 级阶段耗时、TTFT、模型耗时、工具耗时、SSE 事件与连接、错误分类，见 §9）。
- **允许同步开展的“非侵入式”工作**：补齐观测埋点、统一 `request_id/run_id` 关联、建立可复现测试脚本与桩 Provider、整理代码证据与风险清单。此类工作不改变 Core 执行语义，不阻塞三端。
- **优化启动条件**：真实业务场景、压力测试或线上运行数据出现 §6 触发信号，且归因确认属于 Core 内部，才立项优化。不得仅因“某项技术存在优化空间”启动大规模重构。

### 1.4 硬边界（贯穿全文）

| 边界 | 要求 |
|---|---|
| 不破坏 Core 契约 | `contracts/openapi/core.yaml`、`CoreRequest`、Run 状态枚举、事件 ID/`seq`/类型/字段、`Last-Event-ID` 重放、幂等键、审批 resume、取消语义保持兼容；如需变更必须走 Core 契约评审并与 CQ 同步 |
| 不破坏业务能力 | 不削弱 Agent、Skill、Workflow/团队、Tool、MCP、知识库、审批、产物等既有能力；不因优化删除功能或改变用户可见行为 |
| 不绕过权限与隔离 | 用户身份、租户/项目/会话归属、工具/MCP 权限、知识库 Scope 与 97 安全防护在优化前后一致；缓存不是权限事实源 |
| 不破坏计费契约 | Usage 记录、Token 统计、计费上下文与结算契约不被优化改变；不重复计费、不丢失 Usage；结算失败不重跑 Run（91/计费规划） |
| 不破坏恢复语义 | Run/Session 幂等、租约/fencing、终态恢复、审批恢复、历史 Checkpointer 可读可恢复；迁移/回滚方案必须验证兼容性 |
| 不重复其他专项 | 不在本文重写 91 的并发治理、92 的压测方案、96 的基础设施选型、94 的路由策略；本文只做 Core 执行层自身 |
| 不提前架构跃迁 | 不因性能优化擅自微服务化、拆分 Core 服务、把 Agent Run 迁移到外围任务队列或引入强制 Redis 依赖 |
| 不编造数字 | 触发阈值、SLO、容量、并发、TTFT 目标均引用 92 的待确认项与后续实测结果；本文不填未经测试的数字 |

---

## 2. Core 当前代码架构及模块盘点

### 2.1 范围与进程/调用链现状

本文所说“Core AI 执行层”包含两部分：

- **Core 服务契约与运行状态层**：`packages/core/cangqing_core/`（`app.py`、`runtime.py`、`persistence.py`、`executor.py`、`schemas.py`），负责 `/v1/runs` 创建、Run 状态/租约/幂等、事件持久化与 SSE、调用 Executor 端口。
- **产品执行适配与执行内核**：`products/cangqing/service/cangqing_product/runtime/` 中由 Core 进程调用的执行实现，包括 `services/core_server.py`、`services/cangqing_executor.py`、`kernel/runner/executor.py`、`kernel/graph/`、`kernel/team/`、`kernel/llm/`、`kernel/knowledge/`、`connectors/`、`storage/` 与相关观测模块。它们是当前 Agent 实际执行开销的主要落点，性能优化通常需要在这里与 `packages/core` 一起评估。

```text
客户端（Web / 小程序 / 运营端 / 渠道）
  → gateway :8000
  → product BFF :8101（鉴权、会话/项目校验、Run 门面、SSE 转发）
      → Core :8100（FastAPI；POST /v1/runs 返回 202；RunStore 进程内 asyncio 任务）
          → TenantKernelExecutor（core_server.py，按租户缓存 KernelRunner / ProjectStore）
              → CangqingKernelExecutor（cangqing_executor.py，观测/消息落库/预检/取消包装）
                  → KernelRunner（kernel/runner/executor.py，Prompt/工具装配/Checkpointer/Graph）
                      → LangGraph 单 generate 循环（模型调用 ↔ 工具执行 ↔ 回答）
                      → TeamOrchestrator（团队模式：规划 → 波次并发子任务 → 汇总）
                      → LLM Provider（OpenAI 兼容流式 HTTP）
                      → Tool / MCP（内置工具 + 动态发现 + 连接器运行时）
                      → RAG / Embedding / 向量库（Chroma / Qdrant / DB 兜底 / 本地 ONNX / Ollama）
                      → 文件与项目工作区（本地 CQ_DATA_DIR / Blob / 沙箱）
          → RunPersistence（SQLite/PG，每操作短连接 + `to_thread`）
  → SSE GET /v1/runs/{id}/events → BFF → 客户端
```

关键事实（代码依据）：

1. **BFF 与 Agent 执行分属不同进程**：BFF `/api/runs` 调 Core `/v1/runs`（`bff.py:380-431`），Core 在自身进程用 `asyncio.create_task` 执行（`packages/core/cangqing_core/runtime.py:313-383`），并调用产品适配器（`runtime/services/core_server.py:60-111,248-321`）。BFF 每次调用还会新建 `CoreClient`/`httpx.AsyncClient`（`bff.py:129-138,174-193`、`core_client.py:45-50`）——这是产品侧开销，需与 Core 内部开销分开计量。
2. **执行内核与 Core 共享同一数据库与本地数据目录**：Core 表 `core_run/core_run_event/core_idempotency/core_run_lease`（migrations 037/040）与产品表同库；Core `RunPersistence` 每操作新建短连接（`persistence.py:177-187`）；产品 `Database` 有 PG 池（默认 1–8）或 SQLite 单长连接（`storage/db.py:199-209,491-505`）。
3. **Core 已具备可保护优化的契约能力**：Run 幂等键、租约心跳/回收、fencing、SSE `Last-Event-ID` 重放、`waiting_approval` 条件恢复（`runtime.py:150-191,313-383,472-564,668-703`、`persistence.py:368-443,483-626`）。任何优化不可破坏这些语义。
4. **多个执行能力直接驻留在同一事件循环**：模型 HTTP、工具、MCP、ONNX 嵌入、SQLite/PG 同步调用、Docker 沙箱子进程、文件 IO、团队子任务并发都可能在 Core 进程的单事件循环/默认线程池上竞争；这是需要重点验证的资源调度风险。

### 2.2 模块盘点总表

> 状态口径：**已实现**（代码存在且可运行）；**待验证风险**（代码结构显示可能成为瓶颈，但无实测证据）；**已证实瓶颈**（当前仓库无此类结论，需后续压测/线上数据补充）。

| # | 模块 | 当前实现方式 | 核心调用链路 | 依赖关系 | 当前性能风险（证据状态） | 瓶颈证据 | 未来可能优化方向 | 是否影响现有业务契约 |
|---|---|---|---|---|---|---|---|---|
| 1 | Agent 执行引擎 | Core `RunStore` 进程内每 Run 一个 `asyncio.Task`；产品 `KernelRunner` 编译 LangGraph 单 `generate` 循环节点；每轮模型调用后可选工具回环；`max_turns` 限制轮次 | `app.create_run → RunStore.create → _execute → executor.execute → TenantKernelExecutor → CangqingKernelExecutor → KernelRunner.run → graph.ainvoke → generate_node`（`runtime.py:719-800`、`core_server.py:248-271`、`runner/executor.py:1043-1325`、`graph/nodes.py:98-234`） | Core、产品 runtime、LangGraph、Checkpointer、模型/工具/知识/DB | 每 Run 可能重复加载员工/技能/工具目录/编译图/读快照；同步重操作可能阻塞事件循环；无 Core 内部并发上限；取消依赖协作检查（**结构性待验证风险**） | 无实测；`Task` 创建/编译/预检路径可见 | 复用不可变上下文、减少重复装配、异步化阻塞点、可配置并发边界（由产品准入为主）、保留 Checkpoint 边界 | 内部优化需保持 `CoreRequest`、事件与终态语义；改变 Run 生命周期需契约评审 |
| 2 | 多智能体执行与路由 | 两种现有形态：① `metadata.mode=team` 走 `TeamOrchestrator` DAG 波次并发；② Web 项目会话可按需 `spawn_subagent` 派生深度 1 子代理；规划器按门控调用模型（超时 30s/5s）；路由模型 `smart_route` 超时 8s；94 规划的前置自动路由尚未实现 | `core_server.execute_team → TeamOrchestrator.run → _execute_active → asyncio.gather(波次) → runner.run`；`_maybe_plan → Planner.plan`；`_build_context → spawn_subagent → self.run`（`core_server.py:113-183`、`team/orchestrator.py:341-490,836-893`、`runner/executor.py:470-645,934-991`） | 模型 Provider、团队表、共享 `KernelRunner`/DB、Checkpointer、审计 | 规划/汇总额外模型调用；波次并发放大 Provider/DB 峰值；子代理独立上下文增加 Token/事件；94 路由分类增加 Run 前延迟（**结构性待验证风险**） | 代码可见模型调用次数与并发波次；无实测放大倍数 | 路由分类/规划门控指标化；团队并发可配置；避免重复规划/汇总；按根 Run 归集 Token；路由与执行耗时分开计量 | 优化不得改变 team 结果/审批/计费根 Run 归属；路由实现按 94 落在产品侧，不改 Core schema |
| 3 | Prompt 与上下文管理 | `PromptAssembler` 固定槽位（platform/persona/capabilities/project/user_memory/runtime）；每 Run 读员工 official 区与用户记忆、装配技能提示；历史取 Checkpointer 快照；超阈值触发摘要压缩（默认 40 条触发、保留 12 条、摘要超时 8s、缓存 300s）；每轮 `compact_messages_for_model` 投影压缩 | `preflight/aget_state → prior → compact_messages → _initial_messages → PromptAssembler.assemble → graph.ainvoke`（`runner/executor.py:328-361,860-921,1240-1269`、`prompt_assembler.py:53-107`、`memory_compact.py:132-190`、`graph/nodes.py:176`） | DB（memory/official/skill）、Checkpointer、模型（摘要）、审计 | 每 Run 多次配置读取与提示词拼装；长历史/长工具输出导致 Token 成本与压缩模型调用；摘要压缩耗时进入首字前；Prompt 审计事件含 sections（**结构性待验证风险**） | 无实测；代码可定位每 Run 固定 DB 读取与摘要调用 | 不可变配置/技能目录短 TTL 缓存（失效可控）；压缩阈值/策略可配置并观测命中率；避免重复摘要；控制审计体积 | 提示词内容/顺序与压缩摘要语义须兼容；技能/记忆权限不得因缓存越权；不得改变 97 安全边界 |
| 4 | LLM Provider 调用 | `OpenAICompatibleModel` 以 `httpx.AsyncClient` 流式调用 `/chat/completions`；按 `(loop, base_url, timeout)` 复用客户端；连接/写/池超时默认 30s、总超时默认 120s、逐行空闲超时独立控制；首个内容前可重试最多 3 次（线性退避）；聚合流式结果并回调 observer；`AuditedModel` 统计耗时/Usage/trace/审计 | `generate_node → ctx.model.ainvoke → AuditedModel.ainvoke → OpenAICompatibleModel.ainvoke_with_observer → _stream_once/_consume_stream → observer → DeltaMerger → Core event`（`graph/nodes.py:183`、`runner/audit.py:292-425`、`openai_compatible.py:31-74,212-215,278-430`） | 外部模型 Provider、网络、审计/追踪、Core 事件持久化 | Provider 延迟/限流与 Core 内部开销混合；无 Provider 级并发/RPM/TPM 闸门（91 规划）；失败重试放大等待；每个 delta 经事件链路放大（**外部延迟为主、内部写放大待验证**） | 无真实 Provider 基线；需按 92 拆分测量 | 连接复用已有，可调超时/空闲策略；产品侧 Provider 治理按 91；事件合并保持语义；Provider 性能单独归因 | 不改请求/响应契约、工具调用解析、Usage/审计字段；重试语义不得导致重复副作用；模型客户端优化不得改变流式内容 |
| 5 | Tool 注册及调用 | 内置工具集中定义在 `builtin_tools.py`；每 Run 按员工白名单/技能/项目装配；`AclGuard` 装配面+调用面双过滤；`AuditedTool` 包装；`ToolRouter` 统一解析/权限复验/参数校验/执行；外部工具经 `ActiveToolSet` 动态发现与加载；只读工具同一步可用 `asyncio.gather` 并发，含写操作整步串行；部分同步工具（沙箱 `subprocess.run`、文件 IO）在 async 函数内直接调用 | `_build_context → build_builtin_tools → filter_specs → ExternalToolProvider.prepare → ActiveToolSet.auto_inject → _wrap_tool → ToolRouter.run → AuditedTool → 工具实现`（`runner/executor.py:441-858`、`connectors/router.py:106-214`、`connectors/toolset.py`、`graph/nodes.py:200-207`、`kernel/sandbox/runner.py:73-207`） | DB（员工/技能/项目/连接器配置）、ACL、MCP/连接器、沙箱、审计/指标 | 每 Run 重建目录/过滤 ACL/装配包装；同步工具阻塞事件循环并延迟取消；工具 schema 注入占上下文；无全局工具并发上限；审计逐调用同步写（非 batch 类型）（**结构性待验证风险**） | 无实测；`subprocess.run` 与同步 DB 路径可见 | 目录/静态 schema 缓存与失效；重工具异步隔离与超时；调用并发/隔离策略；审计批量化边界；保留只读并行语义 | 工具名称/参数 Schema/权限/确认/审计结果兼容；不得绕过 ACL/97；副作用工具仍不并发重试 |
| 6 | MCP 连接与调用 | `ConnectorRuntimeManager` 进程内常驻管理：单飞启动（信号量并发默认 2）、每租户常驻默认 8、闲置 TTL 600s、目录 TTL 300s、启动超时 60s/等待 10s、退避 5–60s、维护周期 30s；`McpConnector` 支持 stdio/sse/http；stdio 请求用 `_io_lock` 串行、单次默认 30s、每分钟配额；Core 进程启动后台预热 ONNX 与连接器 | `ExternalToolProvider.prepare → manager.catalog_tools/acquire → McpConnector.list_tools/call_tool → _request → stdio/http`；预热 `core_server.lifespan → prewarm_configured_connectors`（`connectors/manager.py:49-60,370-560,640-760,999-1046`、`connectors/mcp.py:298-469`、`core_server.py:350-417`） | MCP 子进程/远端服务、凭据存储、网络、租户配额 | 大量 MCP 工具接入后目录刷新/发现/schema 注入开销；stdio 单连接串行阻塞并发；多常驻进程内存与启动成本；配置变更重建；外部 MCP 延迟归因（**结构性待验证风险**） | 无实测；默认上限与串行锁可在代码确认 | 目录缓存索引与增量刷新；按连接器并行能力 multiplex；有界预热；工具发现排序/预算调优；MCP 耗时单独指标；按 94 管理平台/个人连接 | 保持工具名/权限/确认/配额/只读白名单；凭证不进入模型/日志；不改变 MCP 协议兼容与 97 边界 |
| 7 | Workflow 执行 | 当前独立仓库**未发现独立 Workflow 引擎/表/路由**；现有编排形态为：单 Agent LangGraph 图、`mode=team` 团队 DAG、定时任务触发会话；场景包（pack）提供 Agent 配置 | 仅 `graph.compile` 单节点循环与 `TeamOrchestrator` DAG；无 workflow 执行入口 | 若未来引入依赖产品编排、模型、工具；Core 当前无此模块 | 代码现状缺失：不能把规划中的 Workflow 描述为已实现；未来接入若设计不当会额外增加模型/编排层开销（**现状待确认，非缺陷**） | 仓库检索无 workflow 代码；仅在规划文档出现 | 若产品需要 Workflow，优先在产品/编排层实现并复用现有 Core Run，不向 Core 内部堆叠；对团队/规划 DAG 复用 §2.2 #2 的观测与优化 | 不新增 Core 契约；若未来需要核心引擎变更走契约评审；不影响现有 Single/Team 执行 |
| 8 | RAG 与知识检索 | `KnowledgeStore.search` 混合检索：向量召回 + SQLite FTS5 BM25，候选数 `max(top_k*2, 10)`，RRF 融合，可选 HTTP rerank；当前默认 Chroma（按员工 collection），Qdrant 可选，DB 暴力余弦兜底；`kb.search` 通过 `to_thread` 调用（可配置回退）；每个命中再按 `(doc_id, ordinal)` 查 `knowledge_chunk` 取文本；单 Run 内按 `(query, top_k)` 缓存（进程内/单 Run state）；检索结果追踪 `trace` 统计 | `kb.search → _kb_offload → KnowledgeStore.search → _search_vector(embed_one → store.search) → 逐命中查 chunk → _search_keyword(FTS5) → rrf_fuse → reranker.rerank`（`kernel/knowledge/__init__.py:969-1175`、`builtin_tools.py:235-297`、`retrieval.py`） | 嵌入模型（ONNX/Ollama）、Chroma/Qdrant/DB、FTS5、可选 rerank HTTP、DB | 向量与关键词两路**串行**；每命中一次 DB 查询（N+1 结构）；Qdrant/Ollama/rerank 使用同步 HTTP；ONNX 推理占 CPU/默认线程池；无跨 Run 检索缓存；未来多知识库/权限过滤/混合检索组合放大（**结构性待验证风险**） | 无实测延迟；路径与串行调用可在代码确认 | 两路并行（线程池有界）；批量取 chunk；检索缓存（按租户/用户/项目/权限/索引版本隔离）；异步 HTTP 客户端复用；rerank 按需/超时；Embedding Profile/Scope 按 96 | 保持返回结构、trace 字段、权限/Space Scope、检索降级行为（一路失败可降级）；不得缓存越权结果；重建/索引变更失效 |
| 9 | Embedding 及向量存储 | 默认本地 ONNX `all-MiniLM-L6-v2`（CPUExecutionProvider，384 维，按 `(model_dir, max_tokens)` 进程级缓存并启动后台预热）；Ollama 可选（同步 `httpx.post`）；嵌入配置每次从 `system_setting` 读取；批量 32；Chroma 共享缓存；Qdrant REST 同步请求（UUID5 映射、payload 过滤仅 tenant）；DB 兜底为全表取回 + Python 余弦 | `embed_one/embed_texts → get_embedding_model → LocalOnnxEmbedding.embed / OllamaEmbedding.embed`；`get_vector_store → ChromaVectorStore / QdrantVectorStore / DatabaseVectorStore / InMemory`（`llm/embeddings.py:144-252,304-371`、`storage/vector.py:243-445`、`knowledge/ingest.py:127-200`） | CPU/内存、模型资产、系统配置、向量库、网络 | 每次嵌入读取配置/构造模型对象；ONNX 批量推理在调用线程/线程池占 CPU；同步 Qdrant/Ollama 阻塞调用线程；DB 兜底随条目线性；重建全量嵌入 + 先删 collection 再分批 upsert 有可用性窗口（**结构性待验证风险**） | 无实测；默认本地模型与同步 HTTP 路径明确 | 配置缓存与失效；嵌入请求去重/缓存；批量大小/并发按 CPU 配额可配；Qdrant 异步连接复用与 payload 索引；**按 96 落地 Embedding Profile、Tenant/User/Project Scope 与过滤**；重建任务化/可断点 | 向量维度/模型 Profile 变更需重建且保留旧索引回滚；权限过滤强制执行；检索/降级/重建结果语义不变；不把 Qdrant 当权限事实源 |
| 10 | SSE 流式响应 | Core `GET /v1/runs/{id}/events`：解析 `Last-Event-ID` 末尾 seq；先重放 `events_after`；有持久化时循环内**每次先查 DB** 补事件，再等待订阅队列（最多 `min(heartbeat, 0.5s)`）；无事件每 15s 发注释心跳；慢订阅队列 256 满即剔除；BFF `CoreClient.stream_events` 逐行读取并仅转发 data 事件，忽略注释心跳；BFF 记录首字/终态日志 | `Core app.stream_events → store.subscribe / events_after → DB/SQLite → StreamingResponse SSE → CoreClient.stream_events → BFF StreamingResponse → 客户端`（`packages/core/cangqing_core/app.py:55-65,216-299`、`runtime.py:593-609,907-915`、`core_client.py:183-217`、`bff.py:512-572`） | DB（core_run_event）、订阅队列、网络/HTTP 连接、客户端 | 事件写放大（每事件写 event + 整份 run 快照）；有持久化时每个 SSE 连接轮询 DB（活跃时每事件一轮 + 空闲 0.5s 一轮）；多客户端连接放大 DB 读与连接数；BFF 未向客户端透传注释心跳；本地缓冲窗口 410；长连接/多任务占用（**结构性待验证风险**） | 无并发压测；代码路径可确认轮询与快照写 | 先优化产品侧 SSE 转发/心跳/重连与事件数（已有 DeltaMerger）；有证据后评估 Core 事件持久化批量化/快照拆分/订阅免轮询（需保持事件 ID/seq/重放/终态）；多实例再评估跨实例事件分发 | **不得破坏**事件 ID、`seq` 单调、`Last-Event-ID` 重放、410 语义、慢订阅处理、终态恢复、SSE 幂等；Core 内部改动需契约评审并与 CQ 同步 |
| 11 | Checkpointer 与执行状态持久化 | LangGraph 异步 Checkpointer：PG 用 `AsyncPostgresSaver`（每个 `KernelRunner` 一个异步连接，`autocommit`），SQLite 用独立 `<db>-checkpoints.db` 的 `AsyncSqliteSaver`（单 aiosqlite 连接），依赖缺失回退 `InMemorySaver`；每图 super-step 写快照；`preflight`/`run` 读取 `aget_state`；`resume` 从快照续跑；线程 ID 含租户+会话 | `make_checkpointer → graph.compile(checkpointer) → graph.aget_state/ainvoke(Command) → saver 写 checkpoints/writes`（`runner/checkpointer.py:43-111`、`graph/compiler.py:37-63`、`runner/executor.py:328-361,1227-1243,1292`、`graph/nodes.py:98-234`） | LangGraph saver、PG/SQLite、会话消息体积 | 单租户共用一条 Checkpointer 连接，多个并发会话的读写可能串行/竞争；每回合写完整状态且历史消息/工具输出增长会增加快照体积与写耗时；每 Run 编译图与读快照；SQLite 单连接；历史压缩与恢复兼容需要谨慎（**结构性待验证风险**） | 无快照大小/耗时实测 | 观测快照大小/写耗时/恢复耗时；连接池化或按会话连接上限（需验证 AsyncPostgresSaver 并发安全）；减少无谓快照/压缩历史但保留恢复语义；图编译缓存（实例不可变时） | **必须先验证历史状态兼容性与恢复能力**；不改变 Checkpointer 数据语义/thread_id 口径；不丢失审批中断恢复；不做不可逆 schema 破坏；迁移需 PG+SQLite 与回滚 |
| 12 | 数据库访问及连接管理 | 产品 `Database`：PG 进程级连接池（`psycopg_pool` 或兜底池，默认 min=1/max=8/等待 10s，可环境变量覆盖），SQLite 每 `Database` 单长连接（`check_same_thread=False`、WAL、busy_timeout 30s），事务状态挂在实例字段、不支持嵌套；Core `RunPersistence` 每操作新建短连接并 `to_thread`；Core 心跳每 `min(lease/3,1s)` 做续租 + 取消查询（两次短操作）；维护循环每 5s 扫过期 Run；`RunStore._persist_lock` 为进程级全局锁，所有 Run 的事件写入串行 | `Database.execute/query/transaction`；`RunPersistence._connect/save_event_and_run/claim_lease/...`；`RunStore.append/_persist_run/_run_heartbeat/_maintenance_loop`（`storage/db.py:199-209,491-505,639-736`、`packages/core/cangqing_core/persistence.py:177-234,350-358,543-626`、`runtime.py:122,140-197,668-703,860-888`） | PG/SQLite、产品事务/审计/消息、Core 持久化、连接池预算 | Core 每事件短连接 + 全局写锁串行，多 Run 并发时事件写入吞吐受限；心跳/维护查询 QPS 随 Run 数增长；整份 Run 快照 JSON 每次更新；产品与 Core 进程各有连接池且共享同一 PG；SQLite 仅 dev；事务实例字段并发隐患（91 改造）；无池等待/慢查询指标出口（**结构性待验证风险**） | 无池/慢查询实测；代码可见短连接与全局锁 | Core 内部：连接复用/池化、按 Run 序列化替代全局锁、事件/快照批量或拆分（契约评审）、减少心跳查询次数；产品侧按 91 UnitOfWork/池配置/指标；Redis 仅在证据充分且符合 96 时作为可选缓存，不强制改写 | 不改变表语义/幂等/fencing/终态事务原子性；Core 表结构与持久化变更需迁移与兼容测试；租约/fencing 不可弱化；不把事务持有跨外部 IO |
| 13 | 异步任务、线程池及资源调度 | Core 每 Run 一个 `asyncio.Task` + 心跳任务 + 维护任务；无 Core 内全局 Run/Run 并发信号量（由 91 产品准入规划）；产品侧使用 `asyncio.to_thread` 卸载附件解析/知识检索/部分 PG 准备和 ONNX 预热，未显式配置专用线程池；ONNX CPU 推理、Docker 沙箱 `subprocess.run`、部分同步文件/DB 操作直接在事件循环或默认线程池；团队波次 `asyncio.gather`；MCP stdio Windows 回退线程传输；观测批量写使用单循环短窗口任务 | `asyncio.create_task`（Core Run/心跳/维护、团队后台）、`asyncio.to_thread`（`core_server`、`cangqing_executor`、`KernelRunner._maybe_to_thread`、`_kb_offload`、`prewarm_embedding`）、同步工具直接调用（`builtin_tools.py:1092-1105`、`sandbox/runner.py:73-207`）、`TeamOrchestrator._execute_active`（`orchestrator.py:392-396`） | 事件循环、默认 ThreadPoolExecutor、CPU/内存、Docker、外部进程 | 同步/CPU 重操作可能阻塞事件循环，导致同进程所有 Run 的 TTFT、心跳、SSE 延迟抖动；默认线程池无业务配额；无 CPU/内存/线程指标；取消要等当前同步调用结束；Core 无并发上限时资源先被占满（**结构性待验证风险**） | 无事件循环延迟/CPU/线程池实测 | 观测事件循环延迟、线程池排队、CPU/内存、Run 并发；阻塞操作分类异步化（按 91 规则，不全量 `to_thread`）；专用有界执行器/按 CPU 配额；重工具隔离/超时；并发治理优先在产品准入门（91），Core 内部调度调整需证据 | 不改变 Run/审批/取消语义；不因优化绕过准入/计费/权限；线程池策略不改变工具结果；取消/超时后资源必须释放 |
| 14 | 文件处理和对象存储访问 | 当前本地卷 `CQ_DATA_DIR`：项目文件内容寻址 `.blobs/<sha前2位>/<sha>`（临时文件 + 原子改名）；Staging/版本/Apply 备份在项目根下；大附件自动入库在 `to_thread` 中解析/切片/批量嵌入（默认 >1MB、最大 20MB、批 32、同哈希复用）；部分上传/下载路由整包读入内存（见 92）；Docker 沙箱同步子进程读取本地目录；未来 96 的统一 `StorageAdapter`（MinIO/OSS/local）尚未实现 | `BlobStore.put/read/read_sha`；`ingest.prepare_message → ingest_project_file → parse_file → embed_texts → 向量/关键词索引`；`ProjectStore` 文件读写/锁；`DockerSandbox.run/run_skill`（`projects/blobs.py:51-110`、`knowledge/ingest.py:127-200`、`cangqing_executor.py:242-267`、`sandbox/runner.py:73-207`） | 本地磁盘、文件系统、内存、嵌入 CPU、Docker、未来对象存储网络 | 大文件整包 `read_bytes` 内存峰值；同步文件 IO 在事件循环路径阻塞；解析/嵌入/重建占 CPU；磁盘 IO 与在线请求竞争；本地存储限制多实例；未来对象存储引入网络延迟/重试（**结构性待验证风险**） | 无文件吞吐/内存峰值实测 | 流式上传/下载与大小上限；大文件处理走后台任务（91/96）并限并发；文件 IO 有界卸载；接入 StorageAdapter 后统一元数据/流式/超时/重试；沙箱资源上限与清理 | 文件路径/Blob 内容寻址/版本/审查语义不变；对象存储迁移需保持元数据与权限校验；不改变产物/Artifact 引用与下载契约 |

### 2.3 现有能力保留清单（不因优化重做）

- Core HTTP 契约与 `Executor` 端口、Run 幂等键/租约/fencing/终态恢复、SSE 事件 ID 与 `Last-Event-ID` 重放。
- 产品执行适配器 `TenantKernelExecutor → CangqingKernelExecutor → KernelRunner` 的职责划分（Core 不 import 产品代码）。
- LangGraph 单节点图与 Checkpointer 恢复语义、审批准入/恢复、steer 注入边界。
- 动态工具发现/按需加载（`tool.discover`/`tool.load`）、`ToolRouter` 权限复验、只读工具并行、外部连接器常驻管理与配额。
- 混合检索（向量 + BM25 RRF）、rerank 可开关/降级、Embedding/Ollama/Chroma/Qdrant 兼容层。
- 现有观测：`RunMetrics` 阶段 timing、`cq.perf.run` JSON 日志、`run_trace/run_span`、审计批量、`observation_writer` 异步合并、Core 事件。
- 现有安全与隔离：租户上下文、AclGuard、提示词/内部能力保护（97）、凭证不出服务端。

---

## 3. 现有执行链路分析

### 3.1 单次 Run 端到端链路（现状）

```text
[1] 客户端 → gateway → BFF POST /api/runs
      BFF 会话/项目授权（每次新建 httpx 客户端调 kernel meta/project，bff.py:174-263）
      → 构造 ChatRunRequest → Core POST /v1/runs（202）
[2] Core RunStore.create
      幂等检查/指纹 → 新建 RunRecord → 持久化 core_run + lease（短连接、to_thread）
      → 创建心跳任务 + 执行任务（asyncio.create_task）
[3] 执行启动
      CangqingKernelExecutor：RunMetrics from metadata._perf → emit run_started
      → 写用户消息 session_message → preflight（会话/员工/Checkpointer/编译图/aget_state）
      → 附件 prepare_message（to_thread；解析/切片/嵌入）
[4] 每轮 Agent 装配
      _maybe_plan（条件触发规划模型）→ _prepare_skills（技能目录/提示词）
      → _build_context（内置工具、ACL、外部工具发现/加载、工具注入预算、审计/追踪包装）
      → 读 Checkpointer 历史 → memory_compact（必要时摘要模型）→ PromptAssembler
      → graph.ainvoke
[5] LangGraph generate 循环
      模型流式请求（OpenAI 兼容 HTTP）→ observer delta → DeltaMerger（首 delta 直发，后续 40ms/160 字聚合）
      → Core sink.emit(model_delta) → Core 事件持久化（事件 + 整份 run 快照）
      → 工具调用（只读可并行/写串行）→ 审计/span/工具事件 → 下一轮模型或回答
[6] 结束
      model_message → 终态消息落库 → run_finished（usage/audit_ids）→ Core 写终态事件 + 快照 + 释放 lease
      → 指标汇总写 run_trace.meta（异步/同步可配）→ 客户端经 SSE 收尾
[7] SSE 并行链路
      客户端/ BFF GET /events（Last-Event-ID）→ Core 重放 events_after
      → 持续循环：DB 补读 + 订阅队列 → SSE 帧；空闲按心跳周期输出注释
```

### 3.2 时间分解与测量锚点（现状可用项）

现有 `RunMetrics`（`runtime/observability/metrics.py:95-183,372-430`）已能记录或估算：

- `request_received_ms`（BFF 传入 `metadata._perf`，含 `auth_duration_ms`/`session_load_duration_ms`）
- `runtime_prepare_duration`、`tool_discovery_duration`、`tool_schema_duration`、`tool_injection_duration`、`planning_duration`、`prompt_build_duration`、`model_request_duration`、`generation_duration`、`persistence_duration`
- 首模型 delta、用户可见首字（fallback 标记）、总耗时、模型/工具计数、Token、工具注入统计、DB 操作计数/耗时、连接器启动/常驻统计、规划结果、未注入原因（最多 50 条）
- 汇总写入 `cq.perf.run` JSON 日志与 `run_trace.meta.perf`（`cangqing_executor.py:80-108`、`metrics.py:432-446`）

**尚不清楚/需补观测的缺口**（P0，仅观测不改语义）：

1. **Core 内部时间**：Run 创建到执行器开始（`request_to_executor_start` 已有部分）、事件持久化单次耗时/锁等待、心跳/维护 DB 耗时、租约获取/回收耗时。
2. **Checkpointer 阶段**：`aget_state`、每回合 checkpoint 写耗时、快照大小、恢复时长。
3. **SSE 成本**：每连接 DB 查询次数、轮询开销、订阅队列等待、断开/重连次数、活跃连接数；BFF 转发首字/心跳记录。
4. **事件放大**：每 Run 事件总数/类型分布/字节数、`model_delta` 合并前后数量、单次 `save_event_and_run` 耗时与 `core_run` 快照大小。
5. **资源与并发**：事件循环延迟、默认线程池排队、进程 CPU/内存、PG 池使用/等待/慢查询、连接建立次数。
6. **外部依赖拆分**：模型 Provider 首 Token 与流持续时间、工具/MCP 等待、RAG 嵌入/检索/rerank、Qdrant/Chroma 耗时，应与 Core 内部处理分开。
7. **关联字段**：`request_id → run_id → session_id → trace_id → model_call/tool_call_id` 全链路可关联（91 观测规划的一部分，落地程度需核查）。

### 3.3 执行开销的初步结构判断（非瓶颈结论）

从代码结构看，单次 Run 的固定成本主要来自：

1. **入口/前置**：BFF 每次新建 HTTP 客户端、会话/项目授权调用、Core 创建 Run 的持久化与租约写入。
2. **每 Run 装配**：员工/技能/记忆/工具目录/连接器目录/Checkpointer 快照读取、图编译、Prompt/审计装配。
3. **执行循环**：模型调用轮次（通常占端到端主要时间，属于外部 Provider 等待）、工具/MCP/检索、每轮 Checkpointer 写。
4. **事件链路**：每个 `model_delta`/工具/状态事件都触发一次事务写事件 + 整份 Run 快照；`RunStore._persist_lock` 让同进程多 Run 的写入串行。
5. **SSE 链路**：有持久化时每个 SSE 连接在循环中反复查 DB，多客户端、多并发时读放大。
6. **后台资源竞争**：ONNX 嵌入 CPU、同步沙箱/文件/DB 操作对事件循环的影响。

以上只是**按代码路径归纳的待验证假设**。当前没有本仓库可复现的真实负载测量结果，不能据此直接认定任何一项为性能缺陷或启动重构。

---

## 4. 当前性能风险清单

> 分级说明：**R1（高关注，优先验证）**：结构上可能显著影响并发/TTFT/吞吐；**R2（中关注）**：可能影响特定场景；**R3（低/条件触发）**：需特定规模或未来架构才会出现。全部为**待验证风险**，需按 §9 采集证据。

| 编号 | 风险描述 | 涉及模块/证据 | 级别 | 当前证据状态 | 验证方法 | 若证实后的候选方向 |
|---|---|---|---|---|---|---|
| PR-01 | 事件写放大：每个事件（含合并后的 delta）一次事务写 `core_run_event` + 整份 `core_run` 快照；`RunStore._persist_lock` 为进程级全局锁，串行所有 Run 写入 | `runtime.py:122,860-888`、`persistence.py:262-295,350-358` | R1 | 代码结构明确，**无写入 QPS/耗时实测** | 长回答/多并发压测；统计事件数、单次写耗时、锁等待、WAL/IO | 分 Run 序列化、批量合并/分离快照更新（需契约评审）、连接复用/池化；保持事务与 seq 语义 |
| PR-02 | SSE 读放大：有持久化时每个 SSE 连接循环内先查 DB 再等队列（活跃时每事件一次、空闲 0.5s 一次）；多客户端放大；BFF 忽略注释心跳 | `app.py:239-287`、`runtime.py:593-602`、`core_client.py:199-215` | R1 | 代码路径明确，**无连接/事件压测** | 多客户端/多 Run 压测；统计每连接 DB 查询数、CPU、连接数、首字延迟 | 产品侧 SSE 转发/心跳/重连先行；有证据后评估 Core owner 订阅免轮询、非 owner 轮询退避/事件推送、心跳透传 |
| PR-03 | Checkpointer 单连接与每回合全量快照：每个租户一个 saver 连接（PG/SQLite），并发会话共享；每回合写完整消息状态；长会话快照增长 | `runner/checkpointer.py:91-111`、`graph/nodes.py:98-234`、`runner/executor.py:328-361,1292` | R1 | 结构风险，**无快照大小/写耗时/并发实测** | 长会话+多并发 Run 压测；量快照字节/写耗时/恢复耗时/锁等待 | 观测先行；评估连接池/按会话连接上限、图编译缓存、历史压缩边界；必须保留历史状态兼容与恢复 |
| PR-04 | 每 Run 心跳/维护短连接查询：心跳每 `min(lease/3,1s)` 两次短操作（续租+取消查询）；维护每 5s 查询过期 Run；Core 持久化每操作新建连接 | `runtime.py:140-191,668-703`、`persistence.py:177-187,543-597` | R1 | 结构风险，**无连接 QPS/池压力实测** | 空载/高并发 Run 统计连接建立数、心跳耗时、DB QPS、PG 连接峰值 | 连接复用/池化、合并心跳查询、批量取消轮询；保持租约/fencing/取消语义；不新增清理 Core 数据 |
| PR-05 | 事件循环阻塞/线程池饱和：同步 DB/文件/Docker 沙箱/ONNX 推理/部分 Qdrant/Ollama 同步 HTTP 可能与事件循环/默认线程池竞争 | `kernel/sandbox/runner.py:106-109,186-189`、`builtin_tools.py:1092-1105`、`llm/embeddings.py:212-252`、`storage/vector.py:264-276`、`db.py:491-505` | R1 | 结构风险，**无事件循环延迟/CPU/线程池指标** | 并发 Run + KB/沙箱/团队混合负载，观测 loop lag、线程池排队、CPU/内存 | 阻塞分类异步化（按 91 规则）、专用有界执行器、重工具隔离、CPU 配额与并发上限；产品准入先行 |
| PR-06 | 模型 Provider 延迟与 Core 开销混为一体；重试/无 Provider 级并发限流会放大等待与并发峰值 | `openai_compatible.py:212-215,278-314`、`runner/audit.py:292-425` | R1 | **外部延迟为主**；无真实 Provider 基线；需拆分 | 可控桩 + 真实 Provider 小测；按阶段拆分首字/流时长/重试次数/审计 flush 耗时 | 指标拆分 Provider vs Core；产品 Provider 闸门按 91；超时/重试/空闲参数可配置；审计 flush 批量化边界；事件合并 |
| PR-07 | RAG 检索串行两路 + 每命中 DB 查询 + 同步外部调用 + 配置每调用读取；ONNX CPU 占用 | `knowledge/__init__.py:969-1175`、`builtin_tools.py:235-297`、`llm/embeddings.py:304-371`、`storage/vector.py:243-393` | R2 | 结构风险，**无不同文档规模检索 P95** | 小/中/大知识库、向量/混合/rerank 开关、不同嵌入后端压测；统计阶段耗时、CPU、命中数 | 并行两路（有界线程）、批量取 chunk、缓存（按权限/索引版本隔离）、异步 HTTP 连接复用、rerank 超时/异步；96 的 Qdrant/Profile/Scope 接入 |
| PR-08 | MCP 多工具接入后：目录刷新/发现/schema 注入、stdio 串行、多常驻进程内存、启动预热开销 | `connectors/manager.py:49-60,370-560,640-760,999-1046`、`connectors/mcp.py:380-469`、`connectors/toolset.py` | R2 | 结构风险，**无工具数量/并发 MCP 实测** | 模拟大量 MCP 工具/多连接器/并发调用，测发现耗时、注入 Token、stdio 排队、内存 | 目录索引/增量刷新、发现排序与预算调优、并发能力评估、预热有界、MCP 耗时指标；按 94 管理连接与权限 |
| PR-09 | 团队/多智能体放大：规划/汇总额外模型调用、波次并发峰值、子代理独立会话与上下文、路由分类前置信延迟（94 规划） | `team/orchestrator.py:341-490,836-893`、`runner/executor.py:470-645,934-991`、`team/router.py:303-347`、`bff.py`/94 | R2 | 结构风险，**无团队/路由放大实测** | 单 Agent vs 团队 vs 自动路由对照；统计调用次数、Token、TTFT、峰值并发 | 规划/路由门控与超时指标化、按根 Run 归集 Token、团队并发可配置、避免重复规划/汇总；路由与 Core 耗时分离 |
| PR-10 | 每 Run 装配重复：加载员工/技能/记忆/工具目录/连接器目录/编译图/读快照；配置从 DB 反复读取 | `runner/executor.py:328-361,441-858,860-921`、`knowledge/retrieval.py:87-134`、`llm/embeddings.py:304-324` | R2 | 结构风险，**无每 Run 准备耗时拆解** | 用 `tool_discovery/tool_injection/prompt_build/planning` 计时做 P50/P95 分解；空载/高并发对比 | 短 TTL 不可变配置/目录缓存（显式失效）、技能/工具目录索引、减少重复 DB 读取；缓存不得作为权限权威、变更必须失效 |
| PR-11 | 上下文与 Prompt 膨胀：长历史/工具输出/工具 schema 占 Token；摘要压缩模型调用进入首字前；Prompt 审计 sections 体积 | `memory_compact.py:132-190`、`graph/nodes.py:176`、`prompt_assembler.py:53-107`、`runner/audit.py` | R2 | 结构风险，**无长会话 Token/压缩耗时实测** | 40+/200+ 消息长会话压测；统计上下文 Token、压缩触发/耗时/命中缓存、TTFT | 压缩策略参数化与命中观测、模型上下文预算、避免重复摘要、审计体积控制；保留历史恢复语义 |
| PR-12 | 文件/大附件与对象存储访问：整包读入内存、同步文件 IO、解析/嵌入占 CPU、本地卷限制多实例；未来对象存储网络延迟 | `cangqing_executor.py:242-267`、`knowledge/ingest.py:127-200`、`projects/blobs.py:51-110`、`sandbox/runner.py:73-207` | R3 | 结构风险，**无文件吞吐/内存峰值实测** | 大文件混合负载与重建并发；统计内存峰值、磁盘 IO、Run 延迟 | 流式化/大小上限、后台任务限并发、有界卸载、StorageAdapter（96）流式/超时/重试；保持文件/产物契约 |
| PR-13 | 取消/超时与资源释放：同步工具/Docker/DB 调用延迟取消；Watchdog 未接入时无 Run 总超时；异常路径连接/子进程释放 | 91 规划 + `cangqing_executor.py:584-601`、`sandbox/runner.py:120-128,199-207` | R3 | 结构风险，**无取消耗时实测** | 模型流/同步工具/DB 写/沙箱取消测试；注入故障看资源回收 | 91 的超时看门狗/工具超时落地；同步路径 `finally` 清理；资源泄漏回归测试；必要处调整执行边界 |
| PR-14 | 多实例/共享状态局限：Core `_runs`/`_idempotency` 内存缓存、进程内 Connector/SteerHub/限流、本地文件与 Checkpointer 单连接；第一版单实例 | `runtime.py:119-122`、`run`/`serve` 多处进程内 dict、91/92 多实例矩阵 | R3 | 已知架构边界，**第一版不要求多实例** | 按 91 15.5/92 11.5 做机制正确性测试；容量测试在单实例进行 | 第一版不启动；多实例触发时按 91/96 评估共享状态外置、事件推送、连接池与存储适配；不提前微服务化 |
| PR-15 | 优化本身引入回归：事件协议/幂等/终态/计费/权限/Checkpointer 兼容、配置硬编码、测试环境不一致导致错误结论 | 全文约束；91/92 验收规则 | R2 | 实施阶段风险 | 契约测试/恢复测试/权限回归/前后对照同环境测试 | 强制契约评审、兼容测试、回滚方案与同环境复测（§8–§10） |

**总体结论**：当前没有“已证实瓶颈”。PR-01～PR-06 是最值得在三端联调/压测中优先观测的结构性风险，但必须等真实测量与归因后再决定是否修改 Core 内部实现。

---

## 5. 优化方向及优先级

> 优先级不等于现在立即开发。P0 允许在三端期同步做观测（不改语义）；P1 按 91/92 已有规划推进；P2/P3 必须满足 §6 触发条件并完成归因后立项。

### 5.1 分优先级路线

| 优先级 | 事项 | 是否改 Core 代码/机制 | 前置条件 | 说明 |
|---|---|---|---|---|
| **P0（三端联调期可同步）** | 性能观测与归因基线：补齐 Core 内部阶段计时、事件写/SSE/Checkpointer/资源指标、request_id 贯穿、桩 Provider 对照脚本、压测数据采集口径 | 否（仅观测埋点/配置/脚本；如涉及 Core 事件字段只加不改，走契约检查） | 无（不得阻断三端） | 先能看见、能归因，再谈优化；三端联调也必须具备基础观测 |
| **P1（按 91/92 既有阶段）** | 产品侧低风险优化：BFF 连接复用、SSE 转发/心跳/重连、知识重建任务化、同步阻塞点治理、Provider/Tool 闸门、DB 事务/池治理 | 原则上否（落在产品服务/网关/基础设施，不改 Core 内部） | 91/92 对应阶段 | 许多“看似 Core 慢”的问题实际在产品/基础设施/Provider；先在 Core 外围解决 |
| **P2（证据驱动的 Core 定点优化）** | 按实测优先级：① 事件持久化/锁/连接（PR-01/04）；② SSE 推送/轮询（PR-02）；③ Checkpointer 连接与快照（PR-03）；④ 事件循环阻塞与线程池（PR-05）；⑤ RAG/向量（PR-07）；⑥ MCP 工具发现/连接（PR-08）；⑦ 团队/路由放大（PR-09）；⑧ 每 Run 装配与上下文（PR-10/11）；⑨ 文件访问（PR-12） | 是（Core 内部或执行内核；需契约评审与兼容验证） | 已确认归因到 Core 内部 + 92 基线/对照方案 + 回滚方案 | 逐项小步实施，每项独立验证与回滚；禁止打包成“大重构” |
| **P3（架构演进）** | Core 内部调度/并发模型升级、连接池/缓存基础设施接入、事件分发跨实例、执行边界调整（仅在证据充分且 91/96 同意时） | 是（可能涉及内部服务边界） | 多实例/容量瓶颈明确证据 + 91 多实例门槛 + 96 基础设施规划 | 不提前微服务化、不把 Agent Run 迁到外围任务队列、不强推 Redis；按 96 的职责与可旁路原则 |

### 5.2 各重点方向的具体评估

#### 5.2.1 Agent 执行引擎

- **现状要点**：每 Run 装配员工/技能/工具/Checkpointer/图；`preflight` 一次预检复用给 `run`；`generate_node` 单节点循环；`max_turns` 防失控；`steer` 在模型步边界注入；`DeltaMerger` 合并 delta。
- **优化方向（待证据）**：
  1. 将每 Run 固定准备阶段耗时拆开（已具备 `runtime_prepare/tool_discovery/tool_injection/prompt_build/planning` 指标），对重复装配做不可变配置缓存（员工/技能目录/工具目录/模型配置短 TTL，写操作显式失效；权限与凭证不缓存为授权依据）。
  2. 图编译对象在员工实例/包版本不变时可复用（需确认 LangGraph 图实例并发安全与 `kernel_ctx` 注入方式；不可改变 checkpointer/thread 语义）。
  3. 审查 `_build_context` 中的同步 DB/目录扫描在 PG/SQLite 下的执行线程；按 91 8.3 分类异步化，不盲目把所有操作 `to_thread`。
  4. 评估自动路由（94）加入后的 Run 前延迟与分类模型调用：路由决策应在产品侧完成并观测，不把路由模型调用算作 Core 内部，不为路由修改 Core schema。
- **契约影响**：保持 `CoreRequest`、事件类型/字段、Run 状态、审批/取消/steer 语义；保持工具/审批/产物结果；改变执行轮次或事件需契约评审。

#### 5.2.2 模型调用

- **区分口径**：`model_request_duration`/首 Token/流持续时间属于 Provider 等待；Core 开销包括请求构造、连接获取、流解析/聚合、delta 合并、事件持久化、审计/trace 写入、Prompt/历史构建。压测报告必须分开列。
- **现状**：`OpenAICompatibleModel` 已按 `(loop, base_url, timeout)` 复用 `AsyncClient`；流式逐行空闲超时；首内容前最多 3 次重试与线性退避；不支持跨供应商并发/RPM/TPM 限制（91 规划在产品侧/执行器侧加闸门）。
- **优化方向（待证据）**：
  1. 观测按 Provider/模型/端点分组首 Token、总时长、错误率、重试次数、空闲超时；与 Core 内部耗时分开。
  2. 评估客户端缓存键与生命周期（当前 timeout 变化会产生新客户端；缓存数量/关闭时机）；评估 HTTP/2/连接池参数（由部署与 Provider 能力决定，不硬编码）。
  3. 重试语义保持“仅未产出内容前重试”，禁止对已输出部分盲目重试造成重复计费/重复内容；超时与空闲阈值全部参数化。
  4. 审计 flush 当前在每轮模型调用后同步执行（`runner/audit.py:391-396`）；若实测计入 TTFT/吞吐，评估批量化边界（不丢失关键事件、满足运行中链路可查）。
  5. 事件持久化每 delta 一次事务是 PR-01/06 的交叉点；先通过 `DeltaMerger` 与指标验证事件数/写入耗时，再决定是否需要 Core 内合并（不得改变事件幂等/重放）。

#### 5.2.3 Tool / MCP

- **现状**：内置工具每 Run 装配并按 ACL 双过滤；外部工具经 `tool.discover`/`tool.load` 动态加载与 schema 预算；`READ_ONLY_TOOLS` 可并行，写操作串行；MCP 连接器进程内常驻、启动并发/常驻上限/闲置/目录 TTL/退避/配额均可环境变量配置；stdio 请求串行。
- **优化方向（待证据）**：
  1. 量化工具数量增长对“发现耗时、schema 注入 Token、首字延迟、工具调用 P95”的影响；目录/Schema 缓存已有跨 Run 保留（`ExternalToolProvider` 文档），需验证缓存命中与刷新成本、权限校验仍实时。
  2. 对 stdio 串行评估：是否按 server 连接池/多连接并行（需确认 MCP server 并发安全与协议响应匹配）、请求排队超时可观测；对 HTTP/SSE 连接复用与超时隔离。
  3. 工具调用并发/超时隔离：只读并行已有上限但无全局闸门；写操作保持串行与确认；同步工具（沙箱等）在事件循环阻塞需异步隔离，禁止无超时挂起；取消/异常后子进程与连接释放。
  4. 工具发现排序/注入预算参数化并观测未注入原因分布；大量 MCP 工具时避免把全部 schema 注入上下文（保持按需加载）。
  5. 按 94 的平台/个人 MCP 管理，连接与凭证隔离在服务端；性能优化不得把凭证带入上下文/日志（97）。
- **契约影响**：工具名称/参数 Schema/返回结构/权限/确认/配额/审计记录不变；MCP 协议兼容；外部副作用不因超时重试重复执行（92 §6.4）。

#### 5.2.4 RAG 与向量检索

- **现状**：混合检索（向量 + FTS5 BM25 + RRF + 可选 rerank）；默认 Chroma，可选 Qdrant（REST 同步）与 DB 兜底；本地 ONNX 默认嵌入；检索在 `kb.search` 中经 `to_thread`（可配置回退）；单 Run 内结果缓存；两次检索路串行，命中后逐条查 chunk。
- **未来 Qdrant 架构约束（承接 96）**：必须保留/实现 **Embedding Profile、Tenant、User、Project Scope 与权限隔离**；Qdrant payload 过滤与 collection/point 映射不能替代业务权限判断；权限先过滤再检索或检索后强制裁剪，缓存键必须包含权限/Scope/索引版本。
- **优化方向（待证据）**：
  1. 观测：嵌入耗时、向量库检索耗时、关键词耗时、融合/重排耗时、命中后 DB 取文本耗时、总检索 P95；按文档规模/后端/是否 rerank 分层。
  2. 向量与关键词两路并行（线程池有界，避免占满默认线程池）；命中文本批量查询；跨 Run 只读缓存（短 TTL + 索引/文档版本失效 + 租户/Scope/权限隔离）；rerank 默认关闭/超时/异步策略。
  3. Embedding：配置读取缓存与失效；ONNX 推理线程/并发配额、批大小；Ollama/Qdrant 异步连接复用；避免每次请求重建模型对象。
  4. 索引重建：当前同步全量、先嵌入后删旧再分批 upsert；应按 91/96 任务化、限并发、可断点续跑/回滚旧索引；重建期间观测在线检索延迟；重建不影响权限过滤。
  5. 多知识库检索：当前按员工 collection 单库；未来多库检索需要并行、去重、配额与统一排序，避免串行叠加延迟；必须先定义 Scope/权限模型再实现。
- **契约影响**：保持 `kb.search`/`kb.read` 返回字段、降级语义、trace 统计、权限与 scope 规则；重建/索引切换不得造成越权或答案引用错乱。

#### 5.2.5 SSE 与执行事件

- **现状**：Core 事件持久化 + 本地缓冲 2000 + 订阅队列 256；`stream_events` 有持久化时循环内 DB 补读 + 队列等待（0.5s）；注释心跳 15s；慢订阅者被移除但可重放；BFF 透传 data 事件但不转发注释心跳；`DeltaMerger` 已在产品侧合并模型 delta（默认 40ms/160 字，首 delta 直发）。
- **优化方向（待证据，分产品侧/Core 内部）**：
  1. **产品侧先做**：SSE 代理不缓冲、连接复用、心跳保活（当前 Core 注释心跳不被 `CoreClient` 转发，客户端长时间可能被中间层断开；需 BFF 产生自身心跳/保活并保持事件 ID 语义）、断线重连 `Last-Event-ID`、终态校准、多客户端连接治理；前端重连策略按 02/92。
  2. **Core 内部（需证据 + 契约评审）**：owner 本地订阅路径避免每事件/每 0.5s 查询 DB（当前即使本地队列有事件也先查 DB）；非 owner/多实例补读退避与批量；事件持久化批量化/快照拆分（与 PR-01 同项）；连接/内存上限与背压指标。
  3. 长任务/多客户端：观测每连接内存、队列满剔除次数、断线率、重放次数、410 次数；不允许因优化删减事件或改变顺序。
- **不可破坏语义**：事件 ID（`evt-<run_id>-<seq>`）、`seq` 单调递增、`Last-Event-ID` 末尾序号解析、410 `event_history_expired`、幂等重放不重复副作用、`run_finished` 终态权威、慢订阅处理、审批/取消/恢复事件。

#### 5.2.6 Checkpointer 与状态持久化

- **现状**：LangGraph 异步 saver；PG 每个 `KernelRunner` 一个 `AsyncPostgresSaver` 连接；SQLite 独立 checkpoints 文件单连接；每回合写状态；`preflight` 读状态；历史消息由 Checkpointer 承载（`session_message` 承担展示消息）。
- **优化方向（待证据）**：
  1. 先观测快照大小、每回合 checkpoint 写耗时、`aget_state` 耗时、恢复耗时、并发会话锁等待；确认是否真的占执行时间比例显著。
  2. 若连接成为瓶颈：评估 saver 连接池/每会话连接上限（需验证 LangGraph saver 并发安全与事务），保持 `thread_id` 与数据格式不变，历史状态可读。
  3. 若快照体积成为瓶颈：在“图状态仍可恢复”的前提下评估历史裁剪/摘要策略（当前 `memory_compact` 已有压缩，需验证其与 Checkpointer 的协调），不得让审批中断或历史恢复失效。
  4. 图编译复用需验证 `kernel_ctx` 每次注入与会话隔离；SQLite 仅 dev，不作为容量结论依据。
- **兼容要求**：优化前必须用历史 Checkpointer 数据做读取/恢复测试（含 `waiting_approval` 中断恢复、`rewind`/`clone` 类能力若存在）；迁移需 PG+SQLite 双份、可回滚，不删除历史 Checkpoint。

#### 5.2.7 数据库与资源管理

- **现状**：产品 PG 池默认 1–8、SQLite 单连接；Core `RunPersistence` 每操作短连接 + `to_thread`，每 Run 心跳 2 次短操作、维护每 5s；`_persist_lock` 全局；事务实现有实例级状态（91 改造）；无池等待/慢查询/事件循环延迟指标出口。
- **优化方向（待证据）**：
  1. **Core 内部**：评估持久化连接池/复用（替代每操作新建连接）、按 Run 序列化替代全局 `_persist_lock`、减少心跳/取消查询次数（合并或事件驱动）、批量/合并事件与快照更新的可行性（需契约评审）；保持 fencing/终态原子性。
  2. **产品侧按 91**：请求级 UnitOfWork/独立事务对象、短事务、连接池预算与指标、慢查询/EXPLAIN、阻塞分类异步化；不把“所有 DB 调用 to_thread”当方案。
  3. **Redis 等缓存/协调**：仅在测量证明 DB/热点/跨实例需要时，按 96 设计与触发条件接入；第一版不为了性能强制把现有模块改写为 Redis 依赖；账务/租约/幂等真相源仍在 DB。
  4. 资源观测：进程 CPU/内存、事件循环延迟、线程池排队、PG 池 in-use/wait、连接建立数、慢查询、磁盘 IO；与 92 的指标口径对齐，不在指标不可用时做“经验优化”。
- **契约影响**：不改变表语义与迁移规则（新增迁移 PG+SQLite 双份、更新 `CURRENT_VERSION` 与 `TABLES`）；Core 表/持久化内部调整需兼容历史 Run 恢复与租约/fencing，不新增 Core 数据清理机制。

#### 5.2.8 文件处理与对象存储访问

- **现状**：本地 `CQ_DATA_DIR` 内容寻址 Blob、原子写入、项目 Staging/Apply；大附件自动入库在 `to_thread` 同步解析/切片/批量嵌入；部分上传/下载整包读入内存；Docker 沙箱同步调用本地工作目录；统一 `StorageAdapter` 属于 96 的 B7 规划、尚未实现。
- **优化方向（待证据）**：
  1. 文件处理任务化/限并发（91/96）：避免解析、切片、PDF/Office 解析、嵌入、重建占用在线执行资源；大文件流式读写，限制内存峰值。
  2. 文件 IO 有界卸载，避免在事件循环路径直接 `read_bytes/write_bytes`；Docker 沙箱子进程资源上限、超时与清理已有基础，需确认异常/取消路径释放。
  3. 接入 `StorageAdapter` 后评估对象存储网络延迟/重试/临时 URL 缓存；元数据与权限仍在业务库；Core/执行层访问遵循统一适配器，避免厂商 SDK 直连。
  4. 观测文件上传/下载吞吐、解析耗时、嵌入耗时、内存峰值、磁盘 IO 与在线 Run 延迟的相关性。
- **契约影响**：文件路径/Blob/版本/变更审查/Artifact 引用语义不变；对象存储迁移保持元数据/权限校验与下载鉴权；不删除 Core 执行数据。

---

## 6. 优化触发机制

### 6.1 触发信号（包括但不限于）

满足下列任一信号（具体数值由 92 性能容量规划与实测确定，本文不编造阈值），进入归因评估，不直接等同于“优化 Core”：

1. 三端联调中发现 Core 处理开销明显（等待执行器启动、事件延迟、SSE 延迟等占比高）。
2. 首 Token 时间（TTFT）或完整响应时间无法满足实际产品要求，且排除产品 BFF/网络/Provider 因素后仍指向 Core。
3. 并发执行时出现明显性能下降（吞吐不升反降、延迟陡增、事件循环卡顿）。
4. CPU、内存或连接池出现持续资源瓶颈（跑满默认线程池/事件循环延迟高/连接等待超时）。
5. SSE 长连接导致资源异常占用（连接数/内存/DB 查询 QPS 持续升高，或慢客户端拖累服务）。
6. 多智能体路由/团队执行造成不必要的执行开销（额外模型调用、重复规划/汇总、Token 放大）。
7. MCP 工具数量增加后，工具发现、Schema 注入或调用效率明显下降（stdio 排队、启动耗时、目录刷新抖动）。
8. RAG 检索延迟无法满足产品使用要求（向量/关键词/重排/嵌入/索引后端成为主要耗时）。
9. Checkpointer 读写影响执行吞吐量（快照写/读/恢复耗时占比高或连接锁等待）。
10. 压力测试发现 Core 成为整体性能瓶颈（按 92 测试矩阵与归因拆分确认）。
11. 取消/超时后资源未释放、长任务堆积、异常恢复耗时长等稳定性问题指向 Core 执行层。

### 6.2 阈值与窗口原则

- 触发阈值不在本文预设，统一由 92 的指标定义、业务目标与同环境压测结果确定，并配置化管理（禁止硬编码）。
- 至少同时看 **相对基线的回归** 与 **绝对业务目标**：无历史基线时，先建立当前版本基线（同环境、同 Provider/桩、同数据规模、预热与样本规则按 92 10.4）。
- 区分正常波动、外部 Provider 抖动、外部 MCP/工具延迟、数据库/网络问题与 Core 内部问题；不以单次慢请求启动优化。

### 6.3 问题归因机制

每次触发必须先完成归因，只有确认属于 **Core 内部处理** 才进入 §8 优化实施流程。

| 归因域 | 典型特征/判定方法 | 归属与处理 |
|---|---|---|
| Core 内部处理 | 执行器开始后的准备/事件持久化/Checkpointer/调度等待耗时高；相同 Provider 桩下 Core 自身时间占比高；事件写/锁等待/SSE 轮询/心跳 QPS 可测 | 进入本文 Core 优化流程 |
| 业务后端（BFF/产品服务） | BFF 鉴权/会话校验/新建 HTTP 客户端/请求转发/消息落库耗时高；`metadata._perf` 显示前置耗时；与 Core 执行器开始时间可切分 | 归 91/业务后端优化，不计入 Core 内部 |
| PostgreSQL | `EXPLAIN`/慢查询/锁等待/池等待证实；Core 与产品共库时按 SQL 来源拆分 | DB/查询优化优先（可能涉及 Core SQL 但先定位到具体语句）；容量按 92 |
| Redis | 仅当 96 规划接入后；连接/超时/命中率/命令延迟证据 | 基础设施/缓存优化；不作为 Core 执行引擎问题 |
| Qdrant | 检索 DNS/连接/超时/慢查询、payload 过滤与索引配置、集合规模 | 向量库/96 优化；Core 只负责调用侧适配 |
| 对象存储 | 上传/下载/临时 URL/重试/网络延迟（96 接入后） | 存储适配/96 优化 |
| 模型 Provider | 首 Token 等待、流间隔、429/5xx、限流、模型侧处理时间；换桩 Provider 后消失 | 外部延迟；按 91 产品侧 Provider 治理，不计入 Core 内部 |
| 外部 MCP / Tool | 外部服务响应、子进程启动/stdio 排队、工具执行耗时、外部限流；禁用该工具后消失 | 工具/MCP 侧或连接治理；若连接管理本身在 Core 进程内造成阻塞再归 Core 内部 |
| 网络环境 | 网关/代理/跨机 RTT、DNS、带宽、TLS、容器网络；边界抓包/分段耗时 | 网络/部署优化，不计入 Core |

**归因证据包最低要求**：`request_id/run_id/session_id`、时间窗口、部署环境与版本（commit/迁移号）、模型 Provider 与模型名（或桩）、并发/数据规模、阶段耗时拆分、相关日志/指标/EXPLAIN/资源采样、排除项结论。证据不足时结论只能是“待验证”，不得进入 Core 优化实施。

---

## 7. 与业务后端及基础设施的职责边界

| 层次 | 职责 | 不承担/注意 |
|---|---|---|
| Core（`packages/core` + 执行内核） | Run 创建、幂等、租约/fencing、执行调度、事件持久化与 SSE、调用 Executor、模型/工具/团队/知识执行、Checkpointer、Usage 统计基础、执行观测 | 不负责产品身份/权限/计费账务/通知/商城；不直接依赖产品业务表做业务判断；不取代基础设施缓存/存储适配器 |
| 业务后端（`products/cangqing/service` BFF 与业务域） | 身份认证/授权、会话/项目归属、Run 准入/会话租约/幂等/计费预检预扣/结算、SSE 代理与客户端协议、请求关联、业务查询与通知 | 不把“产品侧耗时”归为 Core；不重复建设第二套 Agent 执行引擎；不直接写/删 Core 表 |
| PostgreSQL | 业务事实、Core Run/事件/幂等/租约表、审计/账本；连接池/事务/索引 | 不靠清理 Core 数据解决性能；Core 与产品连接预算按进程分别管理 |
| Redis（96 规划） | 高频只读缓存、限流/短期计数、任务唤醒/分发辅助；可丢失重建 | 不做账务/租约/幂等/会话状态真相源；不因优化强制所有模块依赖 Redis |
| Qdrant（96 规划） | 向量检索索引，按 Embedding Profile/Tenant/User/Project Scope 过滤与业务 ID 映射 | 不做权限事实源；不替代业务权限校验；检索降级需有明确策略 |
| 对象存储（96 规划） | 文件内容（MinIO/OSS），统一 StorageAdapter | 业务元数据/权限在业务库；不绕过下载鉴权 |
| 模型 Provider | 模型推理/流式响应、用量返回、限流/错误 | 外部延迟与错误不计入 Core 内部；Provider 闸门/超时/重试策略由 91/产品治理与 92 测试验证 |
| 外部 MCP / Tool | 外部系统查询/动作、配额/超时/幂等契约 | 外部写副作用不由 Core 保证自动重试安全；不把外部延迟当 Core 内部处理 |
| 网关/网络 | TLS、路由、限流入口、转发、网络连接 | 不靠前端隐藏解决安全/性能问题；网络延迟单独归因 |

补充：**第一版单实例部署边界**（91/92）不变；Core 内部优化不得默默依赖多实例/Redis/Qdrant 必需可用性。若需要调整内部服务边界（如拆分执行进程/Worker 池），必须有实测证据、91 多实例/部署门槛与 96 基础设施条件，走独立立项。

---

## 8. 优化实施流程

每个 Core 优化任务必须按以下流程闭环，禁止跳过归因直接重构：

1. **触发登记**：记录信号来源（三端联调/压测/线上/稳定性）、影响范围、基线版本、已有数据；明确“待验证”假设。
2. **归因定位**：按 §6.3 产出归因证据包，确认是否属于 Core 内部；排除 BFF、PG、Provider、外部工具、网络等因素。
3. **建立基线与复现**：在固定环境（硬件、部署拓扑、Provider 或桩、数据规模、并发、预热、采样规则按 92）复现问题，记录前后对照口径与目标（目标值由 92 与业务确认，不在代码中硬编码）。
4. **方案设计**：明确改动模块、是否涉及 `packages/core` 契约、事件/Checkpointer/租约/幂等/计费影响、配置项（集中配置/环境变量，可调参、不硬编码）、资源与失败模式；优先最小定点改动；如需变更 Core 契约或持久化格式，先走 Core 契约评审并与 CQ 同步。
5. **兼容与回滚设计**：列出不可变契约清单（§1.4）、迁移方案（如涉及：PG+SQLite 双份、更新 `CURRENT_VERSION`/`TABLES`、历史数据兼容/回滚）、开关/回退策略（不破坏正确性的前提下配置化；避免长期双轨与无谓 feature flag）、回滚触发条件与责任人。
6. **实现与代码审查**：小步提交；不修改无关模块；不顺手引入新框架/微服务；新增可调参数登记到配置清单；补充/更新测试；代码审查覆盖正确性、权限、计费、恢复、资源释放。
7. **测试与对照验收**：跑既有测试（`packages/core/tests`、`tests/architecture`、`tests/contracts`、产品 `tests`/`tests_legacy`）+ 新增专项测试 + 同环境前后对照性能测试；核验无回归（功能、权限、幂等、恢复、计费、SSE 语义）。
8. **灰度/上线/观察**：按部署条件决定是否分阶段启用；观察真实指标与告警；异常按回滚方案回退；记录优化结论、剩余风险与后续项。**未经验收不得关闭任务**。

**范围控制**：一个优化任务只解决一个已证实瓶颈；不得以“顺手优化”为由改动执行模型、Checkpointer、事件协议或数据库结构。需要跨模块改造（如事件持久化重构 + SSE 重构 + 连接池）时拆分为独立子项，各自有基线与回滚。

---

## 9. 测试与验收标准

### 9.1 测试环境与口径要求（沿用 92）

- 每次对照测试必须记录：代码版本/迁移号、部署拓扑（gateway/product/core/scheduler、实例规格、PG/向量库/缓存配置）、模型 Provider 与模型名（或桩实现与延迟配置）、请求规模/并发数、测试样本（会话长度、知识库规模、工具/MCP 数量、团队规模）、预热/采样/统计口径（P50/P95/P99、错误分类、系统失败与 Provider 失败分离）。
- **不得把不同测试环境的数据直接作为优化前后对照结论**；SQLite 仅用于功能/开发冒烟，容量与性能结论以 PG + 目标部署环境为准。
- 真实 Provider 测试需控制成本与限流；优先使用可控桩建立内部基线，再小规模真实 Provider 验证外部延迟拆分。

### 9.2 必须覆盖的指标与场景

| 指标/场景 | 测量位置/方法 | 关注点 |
|---|---|---|
| 单次 Agent 执行耗时 | `RunMetrics.execution_duration`、`run_trace`、阶段计时 | 执行器启动到终态；按轮次/工具拆分 |
| 首 Token 响应时间（TTFT） | `metrics.first_delta_ms` / `user_visible_ttft`、BFF `first_visible_delta` 日志、客户端时间 | 拆分 Core 准备/事件/SSE 与 Provider 首 Token；用户可见口径单独报告 |
| 完整响应时间 | `total_latency`、BFF/客户端终态时间 | 包含排队/前置/SSE 收尾；与执行耗时区分 |
| 模型调用耗时 | `model_request_duration`、`AuditedModel` 指标、span、Provider 日志 | Provider 等待 vs Core 解析/聚合/审计/事件写入 |
| Tool / MCP 调用耗时 | `AuditedTool`/span/审计、连接器指标、工具事件 `duration_ms` | 按工具/连接器统计；含排队/启动/串行等待 |
| RAG 检索耗时 | `kb.search` trace（strategy/vector_hits/keyword_hits/elapsed_ms）、工具 span | 嵌入/向量/关键词/重排/取文本拆分；按文档规模与后端 |
| SSE 连接与事件处理开销 | 连接数、每连接 DB 查询次数/耗时、事件数/字节、队列满/断线/重连/410 次数、首字延迟 | 单客户端/多客户端/慢客户端/断线重连 |
| 并发执行吞吐量 | 固定时长/固定请求集，逐级并发（阶梯按 92 设计） | 吞吐、P50/P95/P99、错误分类、排队与拒绝 |
| CPU/内存 | 进程级采样（Core、product、PG 等） | ONNX/线程池/沙箱/常驻连接器内存；峰值与稳态 |
| 数据库连接与查询 | PG 池使用/等待、连接建立数、QPS、慢查询/锁等待、Core 持久化每次耗时、事件/快照大小 | 事件写放大、心跳/维护 QPS、Checkpointer 连接 |
| 长时间运行稳定性 | Soak 测试（时长按 92 待确认项） | 内存/连接/句柄/FD 泄漏、任务堆积、延迟漂移 |
| 异常恢复能力 | 终止 Core/执行进程、DB 短暂不可用、Provider 断流/超时、取消/审批恢复、客户端断开重连 | 终态一致、事件可重放、幂等、Checkpointer 恢复、资源释放、不重复计费 |
| 契约与权限回归 | Core API/OpenAPI 测试、产品测试、审计/计费/权限用例 | 事件 ID/seq/重放、Run 状态、权限隔离、Usage 记录 |

### 9.3 验收标准结构

每项优化任务在启动前就应确定（具体数值由 92/业务确认，不在此编造）：

1. **功能无回归**：既有测试与新增测试全绿；Core 契约测试通过；三端联调关键路径（创建/流式/取消/审批恢复/产物/权限）通过。
2. **语义不破坏**：Run/Session 幂等、租约/fencing、终态恢复、事件 `seq`/重放/410 语义、计费 Usage/结算记录、历史 Checkpointer 恢复、权限/Space 隔离均验证通过。
3. **性能改善可重复**：同环境前后对照显示目标指标改善达到事先约定目标（或同等结果下资源占用降低）；P95/P99 与错误率无显著退化；在约定并发/数据规模下稳定。
4. **资源与稳定性**：无连接/内存/线程/子进程泄漏；异常/取消/超时路径资源回收；长稳测试通过。
5. **可运维性**：新增指标/日志/配置项已登记且可关闭/回退；告警阈值按 92 流程确定；有运行手册或排障说明（如适用）。

**当前仓库状态说明**：尚无经本次任务执行的真实压测报告；优化前后对照的基线需在三端联调/后续压测中按 92 建立。本文验收标准是方法约束，不构成“已达标”声明。

---

## 10. 风险、迁移和回滚策略

### 10.1 主要风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| 优化改变事件语义（ID/seq/重放/终态） | 前端断线恢复/幂等/计费对账错乱 | 事件契约测试 + 重放/断连/并发测试；Core 内部事件改动走契约评审并与 CQ 同步 |
| 事件持久化批量化/快照拆分导致崩溃丢失或旧数据不可读 | Run 状态不一致/无法恢复 | 事务边界与原子性设计；迁移可回滚；历史 Run/事件兼容测试；先影子对比再启用 |
| Checkpointer 连接/格式调整破坏历史恢复 | 老会话无法续聊、审批中断无法恢复 | 先做历史快照读取/恢复测试；保持 thread_id/数据兼容；PG+SQLite 双份；不删旧数据；回滚脚本 |
| 缓存导致权限/租户/用户隔离越权或读到旧数据 | 数据泄露/答案错误 | 缓存键含租户/用户/项目/Scope/索引版本/权限维度；写操作显式失效；缓存仅作加速、实时权限校验不可省；97 安全测试 |
| 线程池/异步化引入并发写事务污染 | 数据错乱（91 P1-3） | 优先复用 91 UnitOfWork/独立事务对象；不把共享 Database 实例事务跨线程/跨任务；并发测试覆盖 |
| Provider 外部延迟被误判为 Core 内部，或反之 | 优化错方向/无效重构 | 强制 §6.3 归因证据；桩 vs 真实 Provider 对照；报告拆分外部/内部 |
| 不同环境/数据规模导致对照结论失真 | 错误上线决策 | 固定环境/版本/Provider/数据档位；按 92 预热/采样/样本规则；SQLite 不作容量结论 |
| 配置硬编码/难以调整 | 上线后无法按环境调优 | 可调参数统一配置化（环境变量/配置清单），有默认值与校验；不硬编码阈值/端口/池大小/超时 |
| 沙箱/同步工具取消后遗留进程或锁 | 资源泄漏/后续阻塞 | `finally` 清理、超时、进程终止、回归测试；异常/取消注入 |
| 引入 Redis/Qdrant/对象存储改变运行前提 | 增加部署复杂度/可用性风险 | 按 96 的职责边界与触发条件；可旁路/降级设计；不让 Core 正确性依赖非必需基础设施 |

### 10.2 迁移原则

1. **默认无迁移**：纯内部实现优化优先不改表/不改数据格式；确需迁移时遵循 PG + SQLite 双份、`CURRENT_VERSION` 与 `TABLES` 更新、幂等可重跑、`schema_current=true` 验收，不修改既有 Core 表语义，不删除 Core 历史执行数据。
2. **历史兼容**：新代码必须能读取/恢复旧 Run、旧事件、旧 Checkpointer 状态；旧版本回滚后也能读取新产生的数据（或提供可执行回滚脚本/步骤并演练）。
3. **可逆优先**：不设计不可逆的数据改写；如需双写/影子对比，明确退出条件与清理计划，避免长期双轨。
4. **变更隔离**：数据迁移与行为切换分开；先在测试/预发验证，再按部署节奏上线。

### 10.3 回滚策略

每个优化项必须具备回滚预案：

- **代码回滚**：保留独立小提交/变更集，可单独回退而不影响其他优化；回退后核心功能/事件/Checkpointer 正常。
- **配置回滚**：新参数有默认值/关闭开关（仅用于可逆且不破坏正确性的优化；不能用于绕过正确性约束），回退配置即恢复旧行为。
- **数据回滚**：迁移变更提供反向脚本或兼容读取方案；保留旧索引/旧数据副本（如向量重建）以便切回；验证回滚后的查询与恢复。
- **回滚触发条件**：错误率/延迟退化、契约测试失败、恢复失败、权限越权、计费异常、资源泄漏、线上告警；触发后停止继续灰度并回退。
- **回滚验证**：回滚后重跑 Core 契约/恢复/权限/计费回归测试与关键指标观测。

---

## 11. 与其他规划的一致性关系

### 11.1 统一修订原则

将此前“Core 绝对冻结、任何情况下不修改”的过时表述，统一调整为：

> **Core 默认保持稳定，不因三端常规开发修改；允许根据真实性能瓶颈进行必要优化，但 Core 专项优化不作为三端常规开发的前置条件。三端开发必须先完成现有 Core 能力适配、接口契约检查和基础性能观测；Core 优化按 93 的触发/归因/评审/测试/回滚流程独立立项实施，并保持与 CQ 的 Core 契约兼容。**

仍然保留的不变约束：Core 独立服务边界、契约优先、产品业务通过 Core HTTP API（直接读 Core 表仅限诊断/恢复辅助）、不删除 Core 数据、不新增 Core 清理接口、Core 不 import 产品代码、不擅自微服务化/迁移 Agent Run 到外围任务队列、不破坏 Session/幂等/计费/Checkpointer 语义。

### 11.2 已同步修订的文档

| 文档 | 修订前版本 | 修订后版本 | 修订要点 |
|---|---|---|---|
| 93 本文（新增） | — | V1.0 | 新增 Core 性能优化与架构演进专项规划（本文） |
| `docs/CQ-Web-miniapp/苍擎消费端整体规划.md` | V2.3 | V2.4 | §3.3 技术架构与性能基线中的 Core 绝对不改表述改为“按 93 触发与评审后允许必要优化、不作为三端前置”；安全基线“所有改造不修改 Core”同步调整；新增 93 引用；架构图“冻结不改”改为“默认稳定、按 93 优化” |
| `docs/91-苍擎平台目标架构设计与改造实施规划.md` | V1.1 | V1.2 | 第 1.2/1.3 节、§5.1 标题与内容、§5.2/§5.3/§7/§3/§13/§14/§16 中“Core 冻结/不可修改”统一为“默认稳定 + 按 93 证据优化”；保留 Core 表只读、契约、清理边界；补充“Core 优化不是三端前置”；引用 93 V1.0 与 92 V1.2 |
| `docs/92-苍擎平台性能容量规划与压力测试设计.md` | V1.1 | V1.2 | 第 1.2 节、§2.3/§2.4、§6.6、§7.2、§9、§15、§16、§17 中“Core 冻结/不在本仓库修改 Core/优化只能在产品侧”等表述统一为：Core 优化按 93 触发归因，测试范围覆盖 Core 内部阶段；前后对照与归因口径引用 93；不擅自改 Core 契约 |
| `docs/CQ-Web-miniapp/02-苍擎三端开发阶段拆分与依赖计划.md` | V1.3 | V1.4 | §0 硬约束、§1.2 Core 行、§2.5 Core 边界、通用验收中的“不修改 packages/core”调整为“三端常规开发不修改 Core；Core 优化按 93 独立立项、不作前置”；SSE 备注中的“后续契约评审（不修改 Core）”调整为“后续按 93 评估”；新增 93 引用；保持 B0–B9 阶段与依赖不变 |
| `docs/README.md` | — | 同步修订 | 登记 93 号文档；更新 91/92/02 文档版本引用与描述 |
| `docs/STATUS.md` | — | 同步修订 | 基线表中 AI Core 状态与边界提醒更新为“默认稳定、按 93 触发优化”；不改变“三端未开工/规划”状态 |
| `AGENTS.md` | — | 同步修订 | 硬边界中 AI Core 规则更新为“默认不改；按 93 触发评审后允许必要优化；契约兼容与 CQ 同步；不作为三端前置” |
| `docs/94-...`、`docs/95-...`、`docs/96-...`、`docs/97-...` | 各自 V1.0 | 各自 V1.0（仅引用/措辞同步，不改变技术结论） | 同步引用整体规划 V2.4 / 02 V1.4 / 93 V1.0；将“冻结不改 AI Core”改为“默认稳定、按 93 触发优化”；各专项“本轮不修改 Core”的任务边界仍然有效 |

> 说明：94/95/96/97 等专项文档中“本轮不修改 Core/仅规划”的表述属于各自任务边界，仍然有效；涉及“Core 冻结”的全局口径以本表同步后的整体规划、91、92、02 与本文为准。各专项文档顶部对 91/92/02/整体版本的引用已按本次版本号同步核对。

### 11.3 与其他专项的衔接

- **91**：Core 优化不得绕过 Session 租约/fencing、幂等、准入、后台任务边界与计费失败处理；产品外围治理继续优先于 Core 内部改造。
- **92**：Core 优化触发阈值、指标与对照测试复用 92 的负载模型/统计规则/验收框架；92 的压测范围需覆盖 Core 内部阶段、SSE 事件/连接、Checkpointer 与事件持久化，并在报告中单列 Core/Provider/DB/外部工具归因。
- **94**：自动路由、MCP 管理、微信渠道增加的前置/外围逻辑在各自专项验证；本文提供 Core 执行侧的观测与放大评估，不改变 94 的路由策略与权限边界。
- **96**：Redis/Qdrant/对象存储/任务队列的接入按 96 与 B7；本文的 Core 优化只在其边界内引用，不另起基础设施方案。
- **97**：所有性能优化保持提示词/内部能力安全与凭证隔离；不得为了性能绕过权限/输出过滤/审计。
- **02**：三端阶段不等待 Core 优化；三端先完成现有 Core 适配、契约检查、基础观测；B7 基础设施、B8 自动路由等按原阶段推进。

---

## 12. 交付清单、待验证问题与不在本阶段范围

### 12.1 新增文件与版本

| 文件 | 版本 | 说明 |
|---|---|---|
| `docs/93-苍擎CoreAI执行引擎性能优化与架构演进专项规划.md` | V1.0 | 本专项规划（仅文档，不启动代码开发） |

### 12.2 被同步修订的文件清单

- `docs/93-苍擎CoreAI执行引擎性能优化与架构演进专项规划.md`（新增）
- `docs/91-苍擎平台目标架构设计与改造实施规划.md`（V1.1 → V1.2）
- `docs/92-苍擎平台性能容量规划与压力测试设计.md`（V1.1 → V1.2）
- `docs/CQ-Web-miniapp/02-苍擎三端开发阶段拆分与依赖计划.md`（V1.3 → V1.4）
- `docs/CQ-Web-miniapp/苍擎消费端整体规划.md`（V2.3 → V2.4）
- `docs/README.md`（登记 93、更新版本引用）
- `docs/STATUS.md`（Core 边界提醒同步）
- `AGENTS.md`（Core 硬边界同步）
- `docs/94-苍擎多智能体自动路由、MCP与微信渠道规划.md`、`docs/95-苍擎用户运营画像、设备信息与隐私合规规划.md`、`docs/96-苍擎后端基础设施与存储架构规划.md`、`docs/97-苍擎Agent提示词与内部能力安全防护规划.md`（仅顶部版本引用与“默认稳定/按 93 优化”措辞同步，正文专项设计不变）

### 12.3 仍需实际压测/验证的问题（不在本文编造结论）

1. 单次 Run 各阶段耗时占比：准备/工具发现/Prompt/模型/工具/检索/Checkpointer/事件写入/SSE 各占多少；TTFT 与完整响应的实际 P50/P95/P99（需按 92 在目标环境建立基线）。
2. 事件写放大：每 Run 事件数/字节数、`save_event_and_run` 单次耗时、`_persist_lock` 锁等待、并发 Run 下 DB 写入 QPS 与 WAL/IO 影响；合并 delta 参数的最优区间。
3. SSE：单/多客户端连接下的 DB 查询放大、内存/FD 占用、心跳/断线/重连/410 行为；BFF 未透传注释心跳对客户端与中间层的影响；长任务连接保持策略。
4. Checkpointer：快照大小与增长曲线、每回合写/恢复耗时、单连接并发锁等待；是否需要连接池/压缩；历史快照兼容性与回滚验证。
5. Core 持久化连接：每操作短连接与心跳/维护查询的 DB 压力；连接复用/池化的收益与对租约/fencing/终态原子性的影响；PG 连接预算与产品进程共享。
6. 事件循环与线程池：ONNX、Qdrant/Ollama 同步 HTTP、Docker 沙箱、同步 DB/文件操作在并发下的 loop lag、线程池排队与 Run 延迟抖动；默认线程池是否需要专用隔离。
7. 模型 Provider：不同 Provider/模型的 TTFT、流间隔、重试/限流特征；Core 内部处理在端到端中的真实占比；审计 flush 与事件写入对 TTFT 的影响。
8. Tool/MCP：大量 MCP 工具接入后的目录刷新/发现/注入 Token/首字延迟；stdio 串行排队、常驻进程内存、启动/预热耗时；按需加载的命中率与未注入原因。
9. RAG：不同文档规模/向量后端（Chroma/Qdrant/DB）/是否 rerank/是否混合检索的检索 P95、嵌入 CPU/内存、重建期间在线延迟、缓存收益；未来 Qdrant Profile/Scope 过滤性能。
10. 团队/自动路由：单 Agent vs 团队 vs 路由分类的调用次数/Token/TTFT/并发峰值放大；规划器/汇总模型调用命中率与超时降级。
11. 文件/大附件：上传/下载/解析/自动入库的内存峰值与磁盘 IO；并发重建/解析对在线 Run 的影响；未来对象存储网络延迟/失败重试。
12. 取消/超时/故障恢复：模型流/同步工具/沙箱/DB 写中取消的延迟与资源回收；Core 进程崩溃/重启后的租约回收、SSE 重放与 Checkpointer 恢复。
13. 资源与多实例前置：目标硬件规格、PG 规格/连接上限、进程 CPU/内存配额、线程池配置；单实例容量边界与未来多实例门槛（按 92/91 待确认项）。

### 12.4 明确不属于本阶段（本次及三端常规开发）的事项

- 不修改任何业务代码、`packages/core` 代码、执行内核、数据库 Migration、API 实现、前端代码或部署配置。
- 不启动 Core 大规模优化/重构、事件模型改造、Checkpointer 迁移、数据库结构调整或执行边界拆分。
- 不执行压测、不产出虚构基线/SLO/容量数字、不填写未经业务确认的阈值。
- 不引入强制 Redis 依赖、不迁移到微服务、不把 Agent Run 迁入外围任务队列、不新增 Core Worker/清理接口。
- 不删除或清理 Core 执行数据、审计、Checkpointer；不改变消费端删除/注销边界。
- 不重新设计 91 的并发治理、92 的负载模型、94 的路由/MCP 产品方案、96 的基础设施选型、97 的安全方案。
- 不因 Core 优化阻塞 Web P0–P6、小程序 M0–M6、运营 O0–O6 与后端 B0–B9 的常规开发；三端联调只要求先完成现有 Core 适配、契约检查与基础性能观测。

---

## 附录 A · 代码证据索引（按模块）

| 模块 | 关键文件与行号（当前基线） |
|---|---|
| Core HTTP 契约/SSE | `packages/core/cangqing_core/app.py:46-65,68-301`；`contracts/openapi/core.yaml` |
| Run 状态/租约/事件 | `packages/core/cangqing_core/runtime.py:103-198,199-219,313-383,593-703,719-888,907-951` |
| Core 持久化 | `packages/core/cangqing_core/persistence.py:166-234,262-358,368-443,460-626` |
| 执行适配/租户 Runner | `products/cangqing/service/cangqing_product/runtime/services/core_server.py:60-111,113-183,248-321,324-418` |
| 执行包装/观测/取消 | `products/cangqing/service/cangqing_product/runtime/services/cangqing_executor.py:60-108,110-267,271-493,584-601` |
| KernelRunner/图/Checkpointer | `runtime/kernel/runner/executor.py:271-406,409-921,934-991,1043-1325`、`runner/checkpointer.py:43-111`、`graph/compiler.py:37-63`、`graph/nodes.py:98-249` |
| Prompt/上下文压缩 | `runtime/kernel/runner/prompt_assembler.py:31-136`、`runner/memory_compact.py:14-190`、`kernel/llm/history_compact.py` |
| 模型客户端 | `runtime/kernel/llm/openai_compatible.py:31-74,193-430`、`runner/audit.py:275-425` |
| 工具/ACL/Router | `runtime/kernel/runner/builtin_tools.py:235-297,640-724,1068-1105`、`runtime/connectors/router.py:106-214`、`runtime/connectors/toolset.py`、`runtime/kernel/sandbox/runner.py:54-207` |
| MCP/连接器运行时 | `runtime/connectors/manager.py:49-60,192-306,370-560,640-760,999-1046`、`runtime/connectors/mcp.py:227-469` |
| 团队/路由/规划 | `runtime/kernel/team/orchestrator.py:57-183,223-490,836-893`、`team/router.py:246-347`、`team/planner.py:14-180` |
| RAG/向量/嵌入 | `runtime/kernel/knowledge/__init__.py:969-1175,1248-1415`、`runtime/kernel/knowledge/retrieval.py`、`runtime/kernel/llm/embeddings.py:144-371`、`runtime/storage/vector.py:243-445` |
| 数据库/池/事务 | `runtime/storage/db.py:199-209,212-419,491-505,639-736` |
| 可观测与审计 | `runtime/observability/metrics.py:95-183,372-463`、`runtime/observability/trace.py`、`runtime/observability/observation_writer.py`、`runtime/kernel/runner/audit.py:47-215` |
| 文件/Blob/入库 | `runtime/kernel/projects/blobs.py:51-110`、`runtime/kernel/knowledge/ingest.py:127-200`、`runtime/kernel/projects/store.py` |
| BFF 门面/SSE | `products/cangqing/service/cangqing_product/bff.py:129-193,380-572`、`core_client.py:31-217` |

> 行号基于本次核查的当前工作区；实施时以实际代码为准，若有变更需在优化任务中更新证据索引。

## 附录 B · 现有可调参数（示例，不在本次修改）

> 仅登记现有代码中已存在的环境变量/开关，便于后续观测与对照；禁止新增硬编码，后续新增参数统一走配置清单。

- Core 持久化/租约：`AICORE_RUN_STORE`、`AICORE_RUN_LEASE_SECONDS`、`AICORE_RUN_RECOVERY_INTERVAL`、`AICORE_HEARTBEAT_SECONDS`、`AICORE_INSTANCE_ID`。
- 观测/审计/流式：`CQ_PERF_METRICS_ENABLED`、`CQ_PERF_METRICS_TRACE_META`、`CQ_PERF_METRICS_LOG`、`CQ_AUDIT_BATCH_ENABLED`、`CQ_AUDIT_BATCH_EVENT_TYPES`、`CQ_OBSERVATION_ASYNC_ENABLED`、`CQ_OBSERVATION_BATCH_WINDOW_MS`、`CQ_STREAM_DELTA_MERGE_ENABLED`、`CQ_STREAM_DELTA_FLUSH_INTERVAL_MS`、`CQ_STREAM_DELTA_FLUSH_CHARS`。
- 模型：`CQ_LLM_TIMEOUT`、`CQ_LLM_STREAM_IDLE_TIMEOUT`（以 `openai_compatible.py` 实际读取名为准）。
- 工具/MCP：`CQ_TOOL_DYNAMIC_DISCOVERY_ENABLED`、`CQ_CONNECTOR_START_CONCURRENCY`、`CQ_CONNECTOR_MAX_RESIDENT_PER_TENANT`、`CQ_CONNECTOR_IDLE_TTL_SECONDS`、`CQ_CONNECTOR_CATALOG_TTL_SECONDS`、`CQ_CONNECTOR_START_TIMEOUT_SECONDS`、`CQ_CONNECTOR_START_WAIT_SECONDS`、`CQ_CONNECTOR_RETRY_BACKOFF_SECONDS`、`CQ_CONNECTOR_RETRY_BACKOFF_MAX_SECONDS`、`CQ_CONNECTOR_MAINTENANCE_INTERVAL_SECONDS`、`CQ_CONNECTOR_SHUTDOWN_TIMEOUT_SECONDS`。
- 知识/RAG：`CQ_KB_SEARCH_TO_THREAD_ENABLED`、`CQ_KB_AUTO_INGEST_MB`、`CQ_KB_PREWARM_ONNX_ENABLED`、`CQ_QDRANT_URL`、`CQ_QDRANT_TIMEOUT`、`CQ_CHROMA_DIR`、`CQ_KB_MODEL_DIR`。
- 数据库/线程：`CQ_DB_POOL_ENABLED`、`CQ_DB_POOL_MIN_SIZE`、`CQ_DB_POOL_MAX_SIZE`、`CQ_DB_POOL_TIMEOUT_SECONDS`、`CQ_DB_TO_THREAD_ENABLED`。
- 记忆/计划：`CQ_MEMORY_TRIGGER_MESSAGES`、`CQ_MEMORY_KEEP_MESSAGES`、`CQ_MEMORY_TRANSCRIPT_CHARS`、`CQ_MEMORY_COMPACT_TIMEOUT_SECONDS`、`CQ_MEMORY_SUMMARY_CACHE_TTL_SECONDS`、`CQ_PLAN_TIMEOUT`。
