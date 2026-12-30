# O5 API 与业务逻辑契约

> 文档版本：V1.1  
> Base path：`/api/ops/knowledge`。本 API 仅供运营端使用；Agent 运行时检索是内部服务调用，不暴露任意知识范围参数。

## 1. 通用约定

仅运营端会话 `cq_ops_session` 可访问，必须经过现有运营网关、可信租户上下文和 O5 RBAC 校验。不得接受消费端 Cookie、租户控制台会话或前端声明的身份作为运营身份。

成功响应：

```json
{"data": {}, "meta": {"request_id": "..."}}
```

列表响应：

```json
{"data": [], "page": {"limit": 20, "next_cursor": null, "has_more": false}}
```

错误响应：

```json
{"error": {"code": "KNOWLEDGE_SCENE_NOT_FOUND", "message": "Knowledge scene was not found", "details": {}}}
```

分页默认 limit=20、最大 100；排序字段白名单。所有写请求从服务端 session 取得 `ops_account_id`、权限和平台默认 tenant 上下文。客户端不得传入或覆盖 `tenant_id`、`created_by`、`updated_by`、`employee_id`、存储绝对路径、blob key 或索引 collection。

所有会产生副作用的写操作使用 `Idempotency-Key`，具体按操作类型实施。文件上传走 multipart，大小、页数、压缩解压后体积均受服务端限制。

## 2. O5 权限码与敏感操作

五种权限相互独立，不隐式包含：

- `ops.knowledge.read`：读取场景、知识库、文档、版本、任务、健康状态和检索测试结果。
- `ops.knowledge.manage`：创建、编辑、启停、归档场景和知识库；管理元数据 Schema 与检索配置。
- `ops.knowledge.process`：上传文档、发起/重试加工、重建索引及处理加工任务。
- `ops.knowledge.bind_agent`：创建、撤销 Agent 场景授权。
- `ops.knowledge.delete`：真正删除资源和执行不可逆清理。

归档属于 `manage`，不等同于真正删除。`delete` 不自动授予 `read` 或 `manage`。每个路由在后端显式声明所需权限；前端 route guard 只负责交互，不是安全边界。

以下操作必须同时满足对应权限、二次验证 `reauth` 和非空 `X-Ops-Reason`：
- Agent 场景授权与撤销；
- 场景启用、停用；
- 知识库启用、停用；
- 文档、知识库、场景的真正删除及不可逆清理。

普通创建、编辑、上传、加工、重试和索引重建不要求 reauth 或 `X-Ops-Reason`。归档属于 `manage`，不因归档本身要求二次验证；若归档流程实际触发不可逆物理清理，则该清理必须走独立 `delete` 权限和二次验证。

`X-Ops-Reason` 由后端校验非空、长度和字符范围，并写入 `ops_audit_log`。reauth 凭证必须绑定当前运营用户、会话及敏感操作范围，短时有效；不能将一次验证扩展为整个会话的通用授权。

## 3. 场景 API

### POST `/scenes`

权限：`ops.knowledge.manage`。

请求字段：`scene_key`、`name`、`description?`、`icon?`、`metadata_schema?`、`retrieval_config?`。服务端注入 tenant 和审计操作者，创建 `draft` 场景；同 tenant `scene_key` 冲突返回 409。初始配置版本号为 1。

### GET `/scenes`

权限：`ops.knowledge.read`。支持 `status?`、`q?`、`limit?`、`cursor?`、`sort?`。只返回平台默认 tenant 范围内场景。

### GET `/scenes/{scene_id}`

权限：`ops.knowledge.read`。返回场景详情及统计摘要：`base_count`、`document_count`、`ready_document_count`、`failed_document_count`、`active_agent_count`、`pending_job_count`、`retrieval_health`、`retrieval_health_reason`。统计必须按 tenant/scene 过滤。

### PATCH `/scenes/{scene_id}`

权限：`ops.knowledge.manage`。允许更新 `name`、`description`、`icon`、`metadata_schema` 等可编辑字段；不允许更新 `scene_key`、`tenant_id`、`status`。Schema 更新必须产生新版本；对已有文档元数据做兼容性检查，不得静默丢字段或使历史数据失去解释能力。

### POST `/scenes/{scene_id}/activate`

权限：`ops.knowledge.manage`，并要求 reauth + `X-Ops-Reason`。仅允许从 `draft/disabled` 转为 `active`。必须至少存在一个 `active` 知识库，并且至少一个知识库具有已完成索引和有效可检索内容。向量索引正常即可满足可检索要求；若仅 FTS 不可用但向量可用，允许以 `degraded/vector_only` 状态启用。若向量与 FTS 均不可用，拒绝启用并返回明确错误。

### POST `/scenes/{scene_id}/disable`

权限：`ops.knowledge.manage`，并要求 reauth + `X-Ops-Reason`。禁止新的 Agent 检索；已开始的单次请求可按请求取消策略完成，不允许后续请求继续进入。

### POST `/scenes/{scene_id}/archive`

权限：`ops.knowledge.manage`。要求场景已停用；存在 active Agent binding 或运行中任务时返回 409。归档后只读，不做物理删除。

### DELETE `/scenes/{scene_id}`

V1 默认不提供普通场景物理删除。若未来确有数据保留与合规依据，必须作为独立高危清理流程，要求 `ops.knowledge.delete`、reauth、`X-Ops-Reason`，校验无绑定、无运行任务、无保留义务，并通过异步清理和审计执行。

## 4. 知识库 API

### POST `/scenes/{scene_id}/bases`

权限：`ops.knowledge.manage`。请求字段：`base_key`、`name`、`description?`、`base_type`。创建默认 `active` 知识库，配置版本从 1 开始。`base_key` 在 scene 内唯一。

### GET `/scenes/{scene_id}/bases` 与 GET `/scenes/{scene_id}/bases/{base_id}`

权限：`ops.knowledge.read`。返回知识库基础信息、文档统计、配置版本和索引健康状态；不得返回凭证明文、存储绝对路径或 blob key。

### PATCH `/scenes/{scene_id}/bases/{base_id}`

权限：`ops.knowledge.manage`。可更新 `name`、`description`、`retrieval_config`、`metadata`。配置更新产生新版本；不允许修改 `scene_id/base_key/tenant_id`。

### POST `/scenes/{scene_id}/bases/{base_id}/disable`

权限：`ops.knowledge.manage`，并要求 reauth + `X-Ops-Reason`。禁用后立即从后续检索集合剔除。

### POST `/scenes/{scene_id}/bases/{base_id}/activate`

权限：`ops.knowledge.manage`，并要求 reauth + `X-Ops-Reason`。只有具备有效可检索内容的知识库才能启用；向量可用、FTS 不可用时可启用但健康状态为 `degraded`。

### POST `/scenes/{scene_id}/bases/{base_id}/archive`

权限：`ops.knowledge.manage`。存在运行中任务时返回 409；归档后不可写入或检索。归档不执行物理删除。

### DELETE `/scenes/{scene_id}/bases/{base_id}`

V1 不提供普通物理删除。确需不可逆清理时使用独立高危运维流程，要求 `ops.knowledge.delete`、reauth、`X-Ops-Reason` 和审计。

## 5. 文档与版本 API

### POST `/scenes/{scene_id}/bases/{base_id}/documents`

权限：`ops.knowledge.process`。multipart 字段：
- `file`：必填；
- `source`：`upload/import/url/api/system` 之一，由服务端校验；直接文件上传通常为 `upload`；
- `content_type`：可选的场景业务分类，按场景配置校验；
- `metadata`：可选 JSON；
- `duplicate_mode`：`new_version`（默认）/`new_document`；
- `Idempotency-Key`：Header。

服务端流程：
1. 校验运营会话、tenant、`process` 权限、scene/base 关系和资源状态。
2. 对文件做扩展名白名单、MIME sniff、大小、页数、解压后大小和恶意内容检查；计算原始字节 SHA-256。
3. 使用独立 `KnowledgeStorage` 写入原始文件，返回 opaque `blob_key` 与 `storage_backend`；不得调用 ProjectStore 作为 O5 存储后端。
4. 在 DB 事务内创建/查找 `knowledge_scene_document`、创建不可变 `knowledge_document_version`、创建 `knowledge_ingest_run`，并 enqueue 现有 `background_job`。
5. 事务失败时清理孤儿对象；清理失败写入补偿任务。
6. 返回 202：`document_id`、`version_id`、`ingest_run_id`、`status=queued`。

### GET `/scenes/{scene_id}/bases/{base_id}/documents`

权限：`ops.knowledge.read`。支持 `q`、`status`、`source`、`content_type`、`limit`、`cursor`、`sort`。必须显示 failed/queued/processing 文档，不得隐藏失败项。

### GET `/scenes/{scene_id}/bases/{base_id}/documents/{document_id}`

权限：`ops.knowledge.read`。返回文档元数据、`source`、`content_type`、当前版本摘要、版本号、加工状态和索引健康状态。

### GET `/scenes/{scene_id}/bases/{base_id}/documents/{document_id}/versions`

权限：`ops.knowledge.read`。返回版本列表，不包含 `blob_key`。

### GET `/scenes/{scene_id}/bases/{base_id}/documents/{document_id}/versions/{version_id}/download`

权限：`ops.knowledge.read`。校验完整资源链路后由 `KnowledgeStorage` 流式返回；下载写审计；禁止将 blob key、存储桶地址或本地路径返回前端。

### GET `/scenes/{scene_id}/bases/{base_id}/documents/{document_id}/versions/{version_id}/chunks`

权限：`ops.knowledge.read`。从 `knowledge_scene_chunk` 分页返回切片预览：`chunk_id`、`chunk_no`、`kind`、`heading_path`、`locator`、`text`、`char_start`、`char_end`、`metadata`。已索引切片不可原地修改；修改必须产生新文档版本。

### POST `/scenes/{scene_id}/bases/{base_id}/documents/{document_id}/retry`

权限：`ops.knowledge.process`。仅失败版本可重试；复用或新建 ingest_run 必须有清晰 attempt 记录；`Idempotency-Key` 必填。不要求 reauth 或 `X-Ops-Reason`。

### DELETE `/scenes/{scene_id}/bases/{base_id}/documents/{document_id}`

权限：`ops.knowledge.delete`，并要求 reauth + `X-Ops-Reason`。先逻辑删除并立即从检索结果排除，再通过 outbox 异步清理向量/FTS/文件引用；返回清理任务状态。存在 Agent 引用不阻止文档删除，但必须记录影响信息。

## 6. 配置与检索测试 API

### GET/PUT `/scenes/{scene_id}/metadata-schema`

读取或更新场景 Schema。更新产生 `metadata_schema_version` 新版本，并写入 `knowledge_config_version`。字段定义必须经过 JSON Schema/内部 Schema 校验；禁止可执行表达式、SQL、任意脚本。

### GET/PUT `/scenes/{scene_id}/retrieval-config`

读取或更新场景级检索覆盖配置。每次更新产生新 `retrieval_config_version`。配置层级为：平台默认 → 场景 → 知识库 → Agent 单次调用参数。覆盖仅允许白名单字段；逐层校验范围，Agent 参数不能扩大授权 KB 集合、关闭租户隔离或覆盖安全上限。

建议初始检索字段包括：`mode`、`top_k`、`candidate_k`、`rrf_k`、`vector_weight`、`keyword_weight`、`rerank`、`filters`、`citation`。数值范围由服务端 Schema 固定；未知字段拒绝，不静默忽略。Embedding provider/model/dimension 或 chunking profile 变更不得热切换已有 collection，必须创建受控 reindex job。

### GET/PUT `/scenes/{scene_id}/bases/{base_id}/retrieval-config`

读写知识库级允许覆盖项。更新产生版本。KB 配置不得覆盖平台/场景禁止项，也不得改变 Agent 授权范围。

### POST `/scenes/{scene_id}/retrieval-test`

权限：`ops.knowledge.read`；如需创建持久评估任务则另需 `process`。请求可包含 `query`、`knowledge_base_ids`、`top_k`、`filters`。服务端验证所有 KB 属于该 scene 且可用；过滤字段必须登记在当前 Schema 中，未知字段返回 422。响应包括结果引用、逐路耗时、trace、实际 `retrieval_mode`、`retrieval_health` 和配置版本。不得接受 employee_id 或任意 collection。

### GET `/scenes/{scene_id}/health`

返回场景及其 KB 检索健康：`healthy/degraded/unavailable`、原因、vector/FTS 可用性、最近成功时间和受影响 KB。健康状态不得自动覆盖场景生命周期状态。

## 7. Agent 场景绑定 API

### GET `/scenes/{scene_id}/agent-bindings`

权限：`ops.knowledge.read`。

### POST `/scenes/{scene_id}/agent-bindings`

权限：`ops.knowledge.bind_agent`，并要求 reauth + `X-Ops-Reason`。请求：`employee_id`、`access_mode=read`、可选 `retrieval_profile`。服务端从可信 tenant 校验 Agent 身份归属；绑定键为 `(tenant_id,scene_id,employee_id)`，不接受 `agent_version_id`。新发布版本自动继承身份授权。

### DELETE `/scenes/{scene_id}/agent-bindings/{binding_id}`

权限：`ops.knowledge.bind_agent`，并要求 reauth + `X-Ops-Reason`。撤销立即生效，记录操作者、原因和时间。

### GET `/agents/{employee_id}/knowledge-scenes`

权限：`ops.knowledge.read`。仅运营端用于展示 Agent 已授权场景，不提供给消费端任意调用。

## 8. Agent 运行时知识访问契约

Agent 工具输入只允许业务检索参数，例如：

```json
{"query": "...", "top_k": 8, "filters": {}}
```

不得接受调用方控制的 `tenant_id`、`employee_id`、`scene_id`、`knowledge_base_id`、collection 或 blob key。

运行时从已验证的 Agent SecurityContext 读取可信 `tenant_id + employee_id`，并读取该 Agent 明确配置的 `knowledge_access_mode`：

- `legacy`：只调用旧员工知识库路径，执行员工归属校验；不访问 O5。
- `scene`：只检索该 Agent 当前 active binding 授权的 O5 场景；不访问旧员工知识库。
- `hybrid`：仅在显式配置时分别检索 legacy 与 O5 已授权场景，再按明确融合策略合并；两路调用和结果分别 trace。

禁止隐式回退：`scene` 模式无绑定、场景停用、KB 不可用或检索无结果时，不能转去 legacy；`legacy` 也不能因旧库无结果自动查 O5。`hybrid` 的任一路失败必须明确记录该路状态，不得伪装为完整双路结果。若未设置访问模式，兼容期现有 Agent 保持 `legacy`，新 Agent 创建流程必须显式写入模式。

## 9. 检索降级契约

- 向量与 FTS 均可用：`retrieval_health=healthy`，`retrieval_mode=hybrid`。
- FTS 不可用但向量可用：允许向量单路；`retrieval_health=degraded`，`retrieval_mode=vector_only`；返回 warning/reason，运营端告警。
- 向量与 FTS 均不可用：`retrieval_health=unavailable`，返回 `KNOWLEDGE_INDEX_UNAVAILABLE` 或更具体的稳定错误码。
- FTS 恢复后自动回到 hybrid，不需要人工修改场景或 KB 生命周期状态。
- reranker 单独故障时按检索配置允许回退 RRF，并在 trace 标记；不得把 reranker 故障误报为 FTS 故障。

## 10. 旧接口安全收口

旧 `/api/knowledge/*` 与 O5 `/api/ops/knowledge/*` 保持独立路由、权限入口和领域表：
- 旧 API 继续使用原员工知识库模型和原正常业务契约。
- 本次必须修复旧接口读取、上传、更新、删除和检索入口的员工归属校验；任何资源 ID 都必须与当前可信 employee/tenant 匹配。
- 旧 Agent `kb.search`、`kb.read` 在 `legacy` 模式继续走旧表；不得查询 O5 独立表。
- 不把旧数据自动迁移到 O5，不改变旧知识库正常业务响应结构，不修改 Core 契约。

## 11. 稳定错误码

至少包含：
- `KNOWLEDGE_SCENE_NOT_FOUND` 404
- `KNOWLEDGE_BASE_NOT_FOUND` 404
- `KNOWLEDGE_DOCUMENT_NOT_FOUND` 404
- `KNOWLEDGE_SCENE_INACTIVE` 409
- `KNOWLEDGE_BASE_INACTIVE` 409
- `KNOWLEDGE_SCENE_NOT_READY` 409
- `KNOWLEDGE_SCENE_KEY_CONFLICT` 409
- `KNOWLEDGE_BASE_KEY_CONFLICT` 409
- `KNOWLEDGE_AGENT_NOT_IN_TENANT` 403
- `KNOWLEDGE_SCENE_NOT_BOUND` 403
- `KNOWLEDGE_FILE_TYPE_UNSUPPORTED` 415
- `KNOWLEDGE_FILE_TOO_LARGE` 413
- `KNOWLEDGE_DOCUMENT_PROCESSING` 409
- `KNOWLEDGE_INDEX_UNAVAILABLE` 503
- `KNOWLEDGE_RETRIEVAL_DEGRADED`：作为响应 warning/health 标记，不应将可用的 vector-only 请求整体伪装成失败
- `KNOWLEDGE_IDEMPOTENCY_CONFLICT` 409
- `KNOWLEDGE_REAUTH_REQUIRED` 403
- `KNOWLEDGE_PERMISSION_DENIED` 403

## 12. 审计事件

至少记录：scene create/update/activate/disable/archive/delete；base create/update/activate/disable/archive/delete；document upload/download/delete/retry；metadata_schema update/rollback；retrieval_config update/rollback；agent_binding create/revoke；index rebuild/cleanup。

审计字段至少包括 `actor_ops_account_id`、`tenant_id`、`scene_id`、`resource_type`、`resource_id`、`action`、`reason`（敏感操作必填）、`request_id`、`before_summary`、`after_summary`、`reauth_result`、`created_at`。不得记录 API Key、文档全文、原始文件字节或完整用户隐私内容。
