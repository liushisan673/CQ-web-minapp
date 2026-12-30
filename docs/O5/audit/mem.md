# O5 阶段实施证据记录（mem.md）

> 规则：每个阶段开始前输出实现内容与待确认点；实现完成后把变更摘要、关键决策、测试/构建证据、已知限制、下一阶段前提写入本文件，作为复盘与下一阶段实现依据。
> 当前已完成阶段：**WP11 知识加工核心质量修复**、**WP12 场景与统一资产基础**、**WP13 标准知识与知识文档体系**、**WP14 图片素材库**、**WP15 试题与试卷库**、**WP16 知识图谱**、**WP17 统一智能体资产调用**、**WP18 运营端调用质量评估与导出预览（专项部分）**、**O5 补充：RapidOCR 正式引入与默认策略对齐**（2026-12-30）。未 commit/push；WP11 无迁移（保持 084），WP12 新增 085 双份迁移，WP13 新增 086 双份迁移，WP14 新增 087 双份迁移，WP15 新增 088 双份迁移，WP16 新增 089 双份迁移，WP17 新增 090 双份迁移，WP18 本专项无新增迁移（复用 `knowledge_asset_call_log` 与 `system_setting`）；`CURRENT_VERSION=091`（091 为并行退款流程迁移，非 O5 本次新增；O5 测试版本断言已同步 091）。

---

## WP11 — 知识加工核心质量修复（2026-12-30）

### 1. 开始前用户确认项

| 确认点 | 用户确认/采用方案 |
|---|---|
| BGE 正式模型部署目录 | 采用 `products/cangqing/deploy/models/bge-small-zh-v1.5/onnx`（权重已从 `.runtime/models` 复制，未纳入 Git；不得提交大权重）。已有知识库按需提示重建索引，不自动改历史库。 |
| 旧索引清理与回退语义 | 新索引验证切换成功后**立即清理旧 MiniLM/旧 collection**，不保留旧索引回退；原因：不保留两个向量模型，避免项目增加无用内容，新模型必须重新建立向量。运营端移除“回退旧索引”按钮。 |
| 资源保护阈值/配置键 | 解析并发默认 2；内存水位 85%；等待队列上限 20；同时支持运营端系统设置（`system_setting['knowledge_parsing']`）与环境变量覆盖。 |
| DOCX 无样式标题策略 | 可配置启发式候选（字号/加粗/对齐/编号规则 + 页眉/习题过滤 + 可关闭），默认开启并记录解析统计。 |

### 2. 本阶段实际实现清单

1. **FTS Outbox SQL 修复**
   - `products/cangqing/service/cangqing_product/knowledge_ingestion.py` `process_outbox` upsert 分支：将 `SELECT id, chunk_no, kind, heading_path, locator, text, file_name` 改为带表别名 `c.id, c.chunk_no, c.kind, c.heading_path, c.locator, c.text, d.file_name`；修复 SQLite/PG `ambiguous column name: id`。
2. **PDF 标题识别收紧**
   - `runtime/kernel/knowledge/parsing/markdown_parser.py` `detect_heading_line`：
     - 仅识别 `第X章/篇/卷`(1)、`第X节/条`(2)、中文序号/括号序号(2/3)、多级数字 `1.1/1.2.3`(2/3)；不再把单个 `1. “…”` 习题编号当 chapter 级标题；
     - 文本清洗：支持真实教材页眉“10 第一章 运动的世界”“第一章 运动的世界 12”剥离页码并归一为章节标题；拒绝含句读标点/题干特征词（如图/所示/选填/为什么/同学/计算…）的行。
3. **DOCX 标题启发式**
   - `runtime/kernel/knowledge/parsing/office_parsers.py` 新增 `normalize_docx_heading`、`docx_heading_level_heuristic`：识别“第X章/节”短标题；对无 Heading 样式段落按字号显著大于正文/加粗/居中综合判断；拒绝编号习题、含题干特征与目录页 `/页码` 条目。
   - `runtime/kernel/knowledge/parsing/engine.py` `parse_docx_structured`：统计重复页眉文本，重复标题仅首次作 heading，避免页眉覆盖章节栈；标题规范化；metadata 记录 `docx_heading_heuristic`。
4. **解析/切片运行时配置（参数化，不写死）**
   - 新增 `runtime/kernel/knowledge/parsing/settings.py`：`system_setting['knowledge_parsing']` + 环境变量覆盖 + 默认值/范围校验；默认 `max_pdf_pages=1000`、`max_chunks_per_doc=10000`、`parse_concurrency=2`、`ocr_concurrency=1`、`ocr_images_enabled=True`、`ocr_suspected_filter=True`、`memory_high_watermark_percent=85`、`max_queue=20`、`docx_heading_heuristic=True`、图片筛选阈值等；提供 `save_parsing_settings`（写操作记录 actor/reason/time 元信息）。
   - `knowledge_scene_documents.py`、`parsing/pdf_parser.py`、`parsing/engine.py` 的 PDF 最大页数统一读取配置默认 **1000**（兼容旧环境变量 `CQ_KB_MAX_PDF_PAGES`，兼容 `CQ_O5_KNOWLEDGE_MAX_PDF_PAGES`）。
5. **max_chunks 超限明确报错（不再静默截断）**
   - `runtime/kernel/knowledge/chunker.py`：`ChunkConfig.max_chunks` 默认 2000→**10000**；新增 `ChunkLimitError`（`code=KNOWLEDGE_CHUNK_LIMIT_EXCEEDED`）；`chunk_structured_blocks` 超限直接抛错，不再 `chunks[:max_chunks]` 截断；`config_for_model_max_tokens` 不再强制放大为 20000。
   - `knowledge_ingestion.py` 捕获 `ChunkLimitError`：运行记录/任务标记 `failed` + `error_code=KNOWLEDGE_CHUNK_LIMIT_EXCEEDED`，不发布截断切片/索引；旧 `chunk_blocks_ex` legacy 行为保持兼容（仅 O5 结构化路径改为报错）。
6. **DOCX 疑似文字图片筛选**
   - `runtime/kernel/knowledge/parsing/ocr.py` 新增 `classify_image_for_ocr`：基于尺寸下限/灰度对比度/边缘密度低成本筛选；阈值读解析配置；不可读/过小/低对比/低边缘密度跳过 OCR。
   - `engine.py` DOCX 图片循环接入筛选，metadata 记录 `ocr_images_filter_enabled/ocr_images_passed/ocr_images_skipped/ocr_images_skip_reasons`；`ocr_concurrency()` 读取解析配置（默认 1，保持本地 RapidOCR 单例串行，解析并发另由资源闸门控制）。
7. **BGE-small-zh-v1.5 默认 Embedding 切换**
   - `runtime/kernel/llm/embeddings.py`：`DEFAULT_MODEL="BAAI/bge-small-zh-v1.5"`、`DEFAULT_MODEL_DIM=512`、`DEFAULT_MAX_TOKENS=512`。
   - `runtime/kernel/knowledge/retrieval.py`：`DEFAULT_EMBEDDING` 改为 BGE/512；`embedding()` 按模型预设补齐未保存字段（BGE: cls/512/query 前缀；MiniLM 旧配置仍按 MiniLM 预设均值/256，兼容不误改）；`save()` 未显式传参时按模型预设补全参数。
   - `runtime/services/console_api.py` 旧检索设置默认模型改 BGE/512；`runtime/kernel/knowledge/migrate.py` 旧库默认模型改 BGE。
   - 模型权重部署：已复制 `model.onnx`(94.85MB)/`config.json`/`tokenizer.json` 到 `products/cangqing/deploy/models/bge-small-zh-v1.5/onnx/`（**未跟踪大文件，不提交 Git**）；保留 `.runtime/models` 验收副本。
   - 实测默认加载：`RetrievalSettingsStore.embedding()` → 模型 `BAAI/bge-small-zh-v1.5`、512/cls/query 前缀；`get_embedding_model(db)` 实际加载 deploy 目录，profile `local_onnx:BAAI/bge-small-zh-v1.5:512:bge-small-zh-v1.5`，query 向量维度 512、L2 范数 1.0。
8. **新索引验证切换后立即清理旧 MiniLM**
   - `knowledge_ingestion.py` `rebuild_base_index`：切换时清空 `previous_index_collection/previous_embedding_profile`，并调用 `store.delete_collection(old_collection)` 删除旧 collection；返回 `old_index_cleaned/old_collection/old_index_cleanup_error`（清理失败仅告警不否定切换）。
   - `rollback_base_index` 改为明确 409 `KNOWLEDGE_INDEX_ROLLBACK_UNAVAILABLE`（旧索引已清理，不再回退）；运营端文档页移除“回退旧索引”按钮，文案改为提示旧索引已清理。
9. **解析并发与资源保护**
   - 新增 `runtime/kernel/knowledge/parsing/resource_guard.py`：`ParseSlot` 全局解析并发信号量（默认 2）、等待队列上限（默认 20，超限 `ParseResourceBusy` code `KNOWLEDGE_RESOURCE_BUSY`）、内存水位 85% 时短暂等待（默认 5s，可配）后在结果中标记 `memory_pressure`、物理可用内存低于硬下限（默认 256MB，可由 `CQ_KB_PARSE_MIN_AVAILABLE_MB` 调整）返回可重试 busy；metrics 写回流水线 `parser_state["resource_guard"]`。
   - `knowledge_ingestion.process_ingest_run` 解析阶段用 `parse_slot(db=db)` 包裹；`ParseResourceBusy` 标记运行失败 `KNOWLEDGE_RESOURCE_BUSY`（可重试，不 OOM/不静默）。
10. **运营端配套**
    - 后端 `ops_knowledge.py` `GET /api/ops/knowledge/embedding-config` 新增 `parsing` 配置与 `parser.parsing`；`PUT` 支持 `parsing` 对象/平铺字段保存（校验失败 422 `KNOWLEDGE_PARSING_CONFIG_INVALID`），审计包含 parsing 配置。
    - 前端 `products/cangqing-ops/src/api/knowledge.ts` 扩展类型；`KnowledgeSceneDetailPage.tsx` 增加解析/资源配置表单（max_pdf_pages、max_chunks_per_doc、parse_concurrency、ocr_concurrency、内存水位、队列上限、OCR 图片开关、疑似文字筛选开关、DOCX 标题启发式开关）与展示；更新过时提示为“扫描 PDF 自动使用 OCR…”；移除回退旧索引按钮；Embedding 配置保存提示旧索引会被清理。
    - 样式沿用现有 CSS 变量与 AntD 组件，无 mock/写死业务数据。

### 3. 本阶段涉及文件（均为工作区修改/新增，未 commit）

- 后端：`knowledge_ingestion.py`、`knowledge_scene_documents.py`、`ops_knowledge.py`、`runtime/kernel/knowledge/chunker.py`、`retrieval.py`、`migrate.py`、`runtime/kernel/llm/embeddings.py`、`runtime/services/console_api.py`、`runtime/kernel/knowledge/parsing/{engine.py,markdown_parser.py,office_parsers.py,pdf_parser.py,ocr.py,settings.py,resource_guard.py}`
- 前端：`products/cangqing-ops/src/pages/knowledge/KnowledgeSceneDetailPage.tsx`、`src/api/knowledge.ts`
- 测试：新增 `tests/test_o5_wp11.py`（6 项）；更新 `tests/test_o5_upgrade.py`（重建清理旧索引断言 + DOCX 图片测试图非空白）、`tests/test_knowledge_settings.py`、`tests/test_knowledge_migration.py`、`tests/test_local_onnx_embedding.py`（默认模型/维度/BGE 预期）
- 部署产物：`products/cangqing/deploy/models/bge-small-zh-v1.5/onnx/*`（**未跟踪，不提交**）
- 迁移：**无新增迁移**（解析配置用 `system_setting`；`CURRENT_VERSION` 保持 084）

### 4. 测试、构建与真实样本证据（本阶段实测）

| 检查 | 结果 |
|---|---|
| 新增 WP11 专项测试 | `pytest tests/test_o5_wp11.py -q` → **6 passed in 19.37s**（覆盖默认值/配置 API、chunk 超限报错、FTS outbox 真实降级→修复、标题识别、DOCX 启发式+图片筛选）；此前一次完整运行 6 passed in 23.12s |
| 知识/O5 回归（8 个测试文件） | `tests/test_o5_wp11.py test_o5_knowledge.py test_o5_upgrade.py test_knowledge_settings.py test_knowledge_migration.py test_knowledge_structure.py test_knowledge_hybrid.py test_local_onnx_embedding.py` → **73 passed in 123.92s** |
| 运营端类型检查 | `products/cangqing-ops`: `tsc --noEmit` → **EXIT=0** |
| 运营端构建 | `tsc --noEmit && vite build` → **成功（built in 5m2s，EXIT=0）**；仅有既有产物 chunk >500kB 提醒，无错误 |
| 默认 BGE 真实加载 | profile `local_onnx:BAAI/bge-small-zh-v1.5:512:bge-small-zh-v1.5`；model_dir=`D:\project\cangqing-platform\products\cangqing\deploy\models\bge-small-zh-v1.5\onnx`；dim 512，norm 1.0 |
| 真实 PDF 标题回归（沪科版 548 页） | 解析 38.51s；blocks 1574，headings 849（旧 1425）；非标题块 725：valid chapter prefix 720、empty 5、invalid 0 → **章节归属 99.31%**（旧 6.89%）；非法章节前缀 0；页面/节标题样本：第一章 运动的世界、第一节 动与静、第二节 快与慢… |
| 真实 DOCX 标题回归（北师大版 22.6MB） | 不启用图片 OCR 解析 6.05s（仅标题测量）；blocks 8642，headings **241**（旧 17），distinct chapter paths **54**（旧仅第一章路径）；top paths：第十章 机械能、内能及其转化/第七章 运动和力/第十四章 电与磁…；metadata `docx_heading_heuristic=True` |
| 既有缓存/性能说明 | 图片筛选在 `CQ_KB_OCR_IMAGES=0` 时跳过 OCR，元数据 `image_count=2482` 仍统计；真实 DOCX 全量 OCR 未在本阶段重跑（WP09 已测耗时问题，筛选后效果需后续样本验证） |

### 5. 关键决策与已知限制（供后续阶段知晓）

1. **默认 Embedding 切换只影响新配置/未保存配置**：既有 `system_setting['retrieval']` 中显式保存的 MiniLM 配置（本地旧库/生产库如存在）会继续被读取为 MiniLM；运营需在运营端改为 BGE 并对各知识库执行重建索引（重建成功旧 MiniLM collection 会被清理）。本轮未自动修改任何历史库配置/数据。
2. **旧索引清理**：切换成功后删除旧 collection；切换前失败仍保留旧索引可用；`rollback_base_index` 与旧 UI 按钮关闭，相关旧测试已改为验证清理而非回退。
3. **资源保护软/硬策略**：Windows `dwMemoryLoad` 偏高时（如本机≈93%）默认短暂等待 5s 后继续并标记 `memory_pressure`，避免所有任务被误杀；仅当物理可用内存低于 256MB（可配）或解析槽位/排队超时才返回 `KNOWLEDGE_RESOURCE_BUSY`（任务可重试）。解析并发槽位默认 2；OCR 单例并发默认 1（本地 RapidOCR 线程安全考虑，可运营配置调整，需压测验证）。
4. **max_chunks 超限**：结构化 O5 流水线明确失败 `KNOWLEDGE_CHUNK_LIMIT_EXCEEDED`；legacy `chunk_blocks_ex` 仍保留原有截断返回（避免破坏既有 legacy 行为）。运营端可配置默认 10000。
5. **DOCX 标题启发式**：真实教材中仍有封面/前言/目录噪声标题（241 headings 含前置内容，部分目录“第一章”被识别为单标题），但章节路径已从 1 个恢复为 54 个章节路径；后续 WP13 教材目录树/章节结构可基于章节树进一步清洗/审核。
6. **PDF 标题**：849 headings 中包含较多节下小标题/活动标题，但无非法章节前缀且章节归属 99.31%；后续若需精简层级可在 WP13 章节结构阶段评估。
7. **BGE 权重体积**：`deploy/models/bge-small-zh-v1.5/onnx` 约 95MB，当前为未跟踪文件；按项目规则不提交大权重，需在部署文档/生产环境部署模型文件（不要误将 `.runtime` 或部署权重提交 Git）。
8. **兼容性**：更新了默认模型相关的既有测试断言（settings/migration/local_onnx/rebuild）；未修改 Core/`contracts/openapi/core.yaml`；无迁移版本变化。
9. **未在本阶段验证**：全量 `tests`/`tests_legacy`（只跑 8 个知识相关文件 + WP11 专项）、运营端浏览器人工点验、PG 专项 outbox 修复实跑（新增 SQL 已在 SQLite 测试通过，PG 同一 SQL 语法修正，PG 全链路需在 WP18/PG 验收复测）、真实 DOCX 全量图片筛选前后耗时对比、WP08 完整检索质量基准重跑（默认 BGE 后旧库需重建再评估）。

### 6. 下一阶段（WP12）实现前提

- WP11 已完成并通过 73 项回归/6 项专项/前后端构建；WP12 可直接进入“场景与统一资产基础”。
- WP12 开始前需按流程输出实现内容与确认点（重点：`knowledge_asset` 与现有文档表衔接方式、资产状态机口径、审核权限码、迁移编号顺延与旧数据回填策略、运营端资产工作区入口）。
- 需继续遵守：不修改 Core/契约；迁移 PG+SQLite 双份并更新 `CURRENT_VERSION/TABLES`；不提交模型权重/`.runtime`；不自动 commit/push；每阶段完成后继续追加本文件与 `memory.md` 快照。

---

## WP12 — 场景与统一资产基础（2026-12-30）

### 1. 开始前确认/调整

- 用户确认：其他按推荐方案实现（文档 `asset_id` 可空列 + 建表 + 回填脚本 dry-run/apply；文档保持自动 ready 不强制审核，其他资产走 `pending_review→published`；迁移 085；复用 `ops.knowledge.read/manage` 权限码与既有审计规范）。
- 用户补充（目录树）：**要有可视化面板；当前结构是项目设定的，但运营端支持用户自己创建目录**。
  - 实现为：新增 `knowledge_directory` + `knowledge_directory_asset` 持久化目录树（非纯只读派生），教育场景自动初始化系统默认模板“学段→年级”（学段：初中/高中；年级来自 `consumer.grade_options()` 六档），运营端资产库页签提供可视化 Tree 面板，可创建任意层级自定义目录（类型 stage/grade/subject/textbook/chapter/custom）、重命名/移动/排序/删除自定义空目录；系统默认目录不可删除；资产与目录多对多关联；目录仍为管理视图，资产元数据独立保存。

### 2. 本阶段实际实现清单

1. **迁移 085（PG + SQLite 双份）**：`migrations/085_o5_asset_foundation.sql` 与 `migrations/sqlite/085_o5_asset_foundation.sql`：
   - `knowledge_scene` 增加 `scene_type TEXT NOT NULL DEFAULT 'education'`；
   - `knowledge_scene_document` 增加 `asset_id TEXT NOT NULL DEFAULT ''` + 索引；
   - 新增 `knowledge_asset`、`knowledge_asset_relation`、`knowledge_asset_review`、`knowledge_asset_source`、`knowledge_directory`、`knowledge_directory_asset`（含唯一/查询索引、partial unique source_ref 索引）；
   - `db.py` `CURRENT_VERSION="085"`，`TABLES` 增加 6 张新表；PG/SQLite 迁移目录各 85 个同名文件齐平（本轮脚本核对缺失 0）。
2. **场景扩展**：`knowledge_scenes.py` `_SCENE_COLUMNS`/`_scene_dict`/`create_scene` 支持 `scene_type`（education/general，默认 education）；教育场景创建时自动调用默认目录初始化（失败不阻断，可由目录列表 ensure 补建）。
3. **统一资产模块 `knowledge_assets.py`**（新文件，约 900 行）：
   - 统一资产：`knowledge_asset` 支持 asset_type=document/standard/image/exam_paper/question/knowledge_point/graph_entity/custom；状态 draft/processing/ready/failed/pending_review/published/archived；review_status none/pending/approved/rejected；metadata/version/来源字段。
   - 文档资产同步：`sync_document_asset` / `sync_scene_document_assets` 按文档状态映射（queued/uploaded→draft、processing/paused→processing、ready→ready、failed→failed、deleted→archived）；首次创建写入 `knowledge_scene_document.asset_id`，追加 `knowledge_asset_source`（首次及文档版本变化时）；`list_assets`/`get_asset_detail` 自动 sync；上传成功后立即创建资产（`knowledge_scene_documents.upload_document` 末尾 best-effort）。
   - 文档资产状态由流水线管理（PATCH 改 status 返回 409 `KNOWLEDGE_ASSET_STATUS_MANAGED`）；文档审核可记录 submit_review/approve/reject/quality_check（不改 ready 可用状态）；其他资产走完整状态机：submit_review→pending_review/pending；approve→approved（draft/pending_review→ready）；publish 要求 approved（否则 409 `KNOWLEDGE_ASSET_REVIEW_REQUIRED`）→published；reject→rejected（pending_review→draft）；archive→archived；审核记录只增（保存在 `knowledge_asset_review`，含 before/after/reviewer/reason）。
   - 目录树：`ensure_default_directories`（2 学段 + 6 年级，幂等）；`list_directories` 树形结构 + asset_count + path + unassigned_assets；`create/update/delete_directory`：同级重名 409、移入自身/后代 422 `KNOWLEDGE_DIRECTORY_CYCLE`、系统目录删除 409 `KNOWLEDGE_DIRECTORY_SYSTEM_PROTECTED`、非空目录 409 `KNOWLEDGE_DIRECTORY_NOT_EMPTY`、有资产目录 409 `KNOWLEDGE_DIRECTORY_HAS_ASSETS`；`link/unlink_asset_to_directory` 多对多关联。
   - 资产关联：`knowledge_asset_relation`（relation_type 支持 related_to/derived_from/belongs_to_chapter/cites_standard/uses_image/tests_knowledge_point/part_of_paper/illustrates；同场景校验、禁止自关联、同关系幂等）；`add/delete_asset_relation`；详情返回双向关系与关联资产摘要。
   - 来源追溯：`knowledge_asset_source` 支持文件/版本/页/章节/locator/bbox/quote/抽取器/置信度；`add_asset_source`；文档资产自动生成来源记录。
   - 回填：`backfill_document_assets(db, tenant, scene_id, dry_run=True/False)` 与 CLI（`python -m cangqing_product.knowledge_assets --tenant default [--scene-id ...] [--apply]`，默认 dry-run；本轮只在自动化临时库验证 dry-run/apply，未对真实本地/生产数据执行 apply）。
4. **运营端 API `ops_assets.py`**（新文件，挂载到 `bff.py`）：
   - 目录：`GET/POST /api/ops/knowledge/scenes/{scene_id}/directories`、`PATCH/DELETE .../directories/{directory_id}`、`POST .../directories/{directory_id}/assets`、`DELETE .../directories/{directory_id}/assets/{asset_id}`。
   - 资产：`GET/POST /api/ops/knowledge/scenes/{scene_id}/assets`、`GET/PATCH .../assets/{asset_id}`、`POST .../assets/{asset_id}/reviews`、`POST/DELETE .../assets/{asset_id}/relations*`、`POST .../assets/{asset_id}/sources`。
   - 鉴权复用 `ops.knowledge.read`/`ops.knowledge.manage`；审核与删除目录要求 `X-Ops-Reason`；所有写操作写 `ops_audit_log`（含资产/目录/审核/关系/来源）；所有查询带 tenant+scene 隔离（跨场景 404）。
5. **运营端可视化目录面板与资产工作区**：
   - 新增 `products/cangqing-ops/src/pages/knowledge/SceneAssets.tsx`：左侧可视化目录树（AntD Tree）+“新建目录/编辑/删除”弹窗（父目录、目录类型、排序）、全部资产/未归类统计；右侧资产筛选（搜索/类型/状态/审核状态）+ 资产表格；详情 Drawer（状态/审核/元数据/文档版本/切片数/所属目录加入与移除/来源追溯/资产关联添加删除/审核记录/审核操作/编辑标题描述）；支持新建自定义资产骨架。
   - `KnowledgeSceneDetailPage.tsx` 新增「资产库」页签；`router/routes.tsx` 新增 `/knowledge/:sceneId/assets` 路由并更新模块说明；`api/knowledge.ts` 新增目录/资产/审核/关系 API 与类型；`styles/layout.css` 新增 `.cq-ops-asset-layout` 响应式两栏布局（使用 CSS 变量）。
6. **测试更新**：`test_o5_knowledge.py` 迁移版本断言 084→085；新增 `tests/test_o5_wp12.py`（5 项）。

### 3. 本阶段涉及文件

- 迁移：`migrations/085_o5_asset_foundation.sql`、`migrations/sqlite/085_o5_asset_foundation.sql`（新）
- 后端：`knowledge_assets.py`（新）、`ops_assets.py`（新）、`knowledge_scenes.py`、`knowledge_scene_documents.py`、`bff.py`、`runtime/storage/db.py`
- 前端：`products/cangqing-ops/src/pages/knowledge/SceneAssets.tsx`（新）、`KnowledgeSceneDetailPage.tsx`、`src/api/knowledge.ts`、`src/router/routes.tsx`、`src/styles/layout.css`
- 测试：`tests/test_o5_wp12.py`（新）、`tests/test_o5_knowledge.py`（版本断言）

### 4. 测试/构建证据（本阶段实测）

| 检查 | 结果 |
|---|---|
| WP12 专项测试 | `pytest tests/test_o5_wp12.py -q` → **5 passed in 42.10s**（覆盖迁移/默认目录/CURD/防环保护、文档资产同步/审核生命周期/回填 dry-run+apply、手工资产状态机/关系/来源/场景隔离、运营 API 登录/权限/原因校验/目录关联/自定义资产） |
| O5 回归（WP11+WP12+knowledge+upgrade） | `pytest tests/test_o5_wp12.py tests/test_o5_wp11.py tests/test_o5_knowledge.py tests/test_o5_upgrade.py -q` → **30 passed in 110.62s** |
| 运营认证/中心回归 | `pytest tests/test_ops_auth.py tests/test_ops_center.py -q` → **12 passed in 22.36s** |
| 运营端类型检查 | `tsc --noEmit` → **退出码 0** |
| 运营端构建 | `tsc --noEmit && vite build` → **成功（built in 6m13s，EXIT=0）**；仅有既有产物 chunk >500kB 提醒 |
| 迁移双份一致性 | PG 85 / SQLite 85，缺失 0 |
| 回填 | 自动化临时库验证：dry-run `missing_assets=1` 不写入；apply `created=1`；二次 apply `created=0` 幂等；未对真实/生产库执行 apply |
| 架构/契约检查 | `pytest tests/architecture tests/contracts -q` → **10 passed in 6087.18s**（后台因并行构建延迟完成，退出码 0） |

### 5. 关键决策与已知限制

1. **目录树**按用户补充实现为“持久化目录树 + 可视化面板 + 可自定义创建”，默认教育场景自动生成学段/年级系统目录（8 个），系统目录不可删但可在任意节点下创建自定义目录；后续 WP13 教材目录树可在 `subject/textbook/chapter` 节点上继续建设与自动归类/元数据派生。
2. **权限**复用现有 `ops.knowledge.read`/`ops.knowledge.manage`，未新增权限码（避免运营角色矩阵迁移；审核/目录删除使用 `X-Ops-Reason` + 审计）；后续如需独立审核角色可在权限目录增量添加 `ops.asset.review` 等。
3. **文档资产与审核**：文档资产状态由文档加工管理，自动 ready 可用；审核状态独立记录（`review_status`），文档支持提交审核/通过/驳回/质量检查记录，不支持手工 status/publish；非文档资产支持完整草稿→审核→发布→归档流程。
4. **回填策略**：上传新文档立即创建资产；历史文档首次列资产/详情或 CLI apply 时回填；CLI 默认 dry-run，生产执行需按流程确认（本轮未执行真实库 apply）。
5. **目录/资产删除**：目录删除只允许空自定义目录；资产删除硬删未开放（后续 WP14+ 再按业务设计软删/引用保护），当前仅归档/审核状态；符合“不物理删除”的治理方向。
6. **已知未完成/留给后续**：资产批量操作/分页 UI（当前资产列表最多 50 条并按条件筛选，未做翻页加载）；资产 metadata JSON 的可视化编辑；目录拖拽排序（当前用 order_index 表单）；WP13 教材目录按元数据自动归类/学科教材版本节点自动生成；历史文档资产在真实库的回填 apply；PG 全链路迁移 085 实跑（仅本地 SQLite 自动化 + 迁移文件双份齐平；PG 待 WP18/独立 PG 测试验证）；浏览器人工点验未执行。
7. **与既有并行修改关系**：只修改 O5 相关文件；未提交其他并行工作区文件；未 commit/push。

### 6. 下一阶段（WP13）实现前提

- WP12 已提供统一资产、目录树、来源/审核/关系、权限/审计基础与运营端可视化面板；WP13 可直接在其上实现“标准知识与知识文档体系”：
  - 标准知识扩展（基于 `knowledge_asset` type=standard + 文档库/扩展元数据；分类、适用范围、版本、审核发布/生效）；
  - 教材目录树（使用 `knowledge_directory` 的 subject/textbook/chapter 节点，结合文档元数据自动归类/章节树修复成果，支持运营调整）；
  - 章节结构与教材版本管理（章节树物化/查询、版本切换基础）；
  - 文档内容质量治理（质量规则/检查任务/问题清单/处置）。
- WP13 开始前仍需先输出实现内容与待确认点，确认后实施。

---

## WP13 — 标准知识与知识文档体系（2026-12-30）

### 1. 本阶段实际实现清单

1. **迁移 086（PG + SQLite 双份）**：`migrations/086_o5_standard_chapter_quality.sql` 与 `migrations/sqlite/086_o5_standard_chapter_quality.sql`：
   - `knowledge_asset_review` 增加 `ref_id`（关联质量问题/标准审核等业务对象）+ 索引；
   - 新增 `knowledge_standard`（`lineage_id/asset_id/document_id/standard_type/title/summary/scope/effective_from/effective_to/version/status/review_status/metadata`）、`knowledge_document_chapter`（`document_id/document_version_id/parent_id/chapter_path/level/title/page_start/page_end/order_index/block_count/metadata`）、`knowledge_quality_run`（`status/job_id/triggered_by/rules_snapshot/stats/error_*`）、`knowledge_quality_issue`（`run_id/asset_id/document_id/document_version_id/issue_type/fingerprint/severity/status/title/detail/evidence/rule_id/resolved_*`），均带唯一/查询索引；
   - `db.py` `CURRENT_VERSION="086"`、`TABLES` 增加 4 张新表；PG/SQLite 各 86 个迁移文件齐平。
2. **标准知识模块 `knowledge_standards.py`（新文件）**：
   - 5 类标准 `curriculum_standard/question_standard/drawing_standard/teaching_standard/agent_knowledge_pack`，复用现有文档库/版本/切片/KnowledgeStorage，不复制正文；标准资产写入 `knowledge_asset`（asset_type=standard）+ `knowledge_asset_source` 来源 + 与文档资产 `derived_from` 关系；
   - 生命周期 `draft → pending_review → published → archived`，`review_status` none/pending/approved/rejected；动作 `submit_review/approve/reject/publish/archive/new_version`；发布要求先审核通过（否则 409 `KNOWLEDGE_STANDARD_REVIEW_REQUIRED`）；已发布不可编辑（409 `KNOWLEDGE_STANDARD_IMMUTABLE`）；`new_version` 基于 `lineage_id` 创建新草稿，发布新版本自动归档同谱系其他已发布版本；每次动作写 `knowledge_asset_review`（review_type=standard_review，只增）；
   - `scope` 支持 `stages/grades/subjects/agents/knowledge_base_ids/textbook_versions/note`（校验白名单）；`effective_from/effective_to` 支持 `YYYY-MM-DD`/ISO（日期结束按当日 23:59:59 UTC 含）；`effective_status`：draft/pending_review/archived/scheduled/expired/effective 与 `is_effective`；
   - Agent 检索过滤：`knowledge_runtime.search_kb(agent_id=...)` 对候选文档批量校验 `document_standard_visibility`，绑定标准的文档必须存在已发布+生效时间窗口内+scope（agents/knowledge_base_ids/stage/grade/subject/textbook_versions）匹配的标准，否则过滤；`search_for_agent` 传入 employee_id，`read_agent_chunks` 对未发布/未生效标准绑定文档返回 `KNOWLEDGE_STANDARD_UNAVAILABLE`；未绑定标准的普通文档默认不受影响；
   - `list_scene_documents` 提供场景跨知识库文档列表供绑定/教材树/质量页面使用。
3. **教材目录树与自动归类 `knowledge_standards.py`**：
   - 复用 `knowledge_directory`（stage/grade/subject/textbook/chapter/custom）；文档 metadata 约定字段 `stage/grade/subject/textbook_version` 时自动匹配/创建「学段→年级→科目→教材版本」目录并关联文档资产（`created_by='auto:classify'`）；上传成功后与入库成功后 best-effort 自动归类；
   - 人工调整：`classify_document(mode=manual, directory_id)` 替换教材/科目/章节节点关联（created_by=操作人）；人工调整后自动归类默认跳过并返回 `manual_override`（保护人工归类），`force=true` 可强制按 metadata 重新归类；支持批量 `classify_scene_documents`；
   - `get_textbook_tree` 返回学段→年级→科目→教材版本树、每个教材节点关联文档（文件名/状态/章节数）与 totals（教材数/文档总数/已归类/未归类，未归类按未关联教材节点文档统计）。
4. **章节结构物化 `knowledge_standards.py` + 入库钩子**：
   - `rebuild_document_chapters` 从结构化解析产物 blocks（`chapter_path` 按 ` > ` 分层、heading 兜底）生成章节树；结构化产物不可用时从已落库切片 `heading_path` 兜底；按 `document_version_id` 删除重建，记录 `page_start/page_end/order_index/level/parent_id/block_count`；入库成功后自动物化，版本重建时更新；提供查询（树 + 平铺 + 最大层级）与按需重建 API；源仍以结构化产物为准。
5. **文档质量治理 `knowledge_quality.py`（新文件）**：
   - 规则配置存 `system_setting['knowledge_quality']`，全部阈值由配置（默认：空切片 min_chunk_chars=1、章节缺失 min_chapters=1、章节归属 min_attribution_ratio=0.5、解析告警 ignore_patterns、OCR 不可用、OCR 低置信 min_confidence=0.6/max_low_confidence_ratio=0.3/min_blocks=1、页码定位缺失 min_ratio=0.5、解析未完成；支持 `enabled` 总开关）；`save_quality_settings` 校验未知字段/范围并记录 actor/reason/时间；
   - 质检任务复用统一 `background_job`：`job_type=knowledge_quality_check`，`create_quality_run` 入队（`enqueue_job` 幂等），`process_quality_run` 检查场景未删除文档当前版本：空切片、章节缺失/归属率、解析 warnings（支持忽略前缀）、OCR 不可用告警、OCR 低置信（结构化置信块占比）、页码/定位缺失、解析失败/未完成；
   - 问题清单 `knowledge_quality_issue` 按 `document_id:issue_type` 指纹幂等 upsert，严重级别/证据 JSON/规则可追溯；复检未再检出且处于待处理/处置中的历史问题自动标记 `resolved`（`system:quality_recheck`，写审核留痕）；复检再次检出已关闭类问题自动重新打开；`knowledge_quality_run.stats` 记录 documents_checked/issues_detected/new/updated/reopened/auto_resolved/by_type/by_severity/duration_ms；
   - 处置/复核状态机 `open → in_progress → resolved → verified / rejected(→in_progress) / ignored / reopen`；校验非法迁移 409 `KNOWLEDGE_QUALITY_INVALID_STATE`、resolve/ignore/reject 需说明 422 `KNOWLEDGE_QUALITY_NOTE_REQUIRED`；每次处置写 `knowledge_asset_review`（review_type=quality_issue，ref_id=issue_id，只增）；看板 `quality_summary` 输出真实配置/最近任务/文档数/问题分布与 has_runs/has_issues（无记录不伪造指标）。
6. **运营端 API（挂载 `bff.py`）**：
   - `ops_standards.py`：`GET /api/ops/knowledge/scenes/{id}/documents`；`GET/POST .../standards`、`GET/PATCH .../standards/{sid}`、`POST .../standards/{sid}/actions`（manage + 原因；publish/archive 额外 reauth；审计）；`GET .../textbooks/tree`；`POST .../documents/{doc_id}/classify`、`POST .../documents/classify`；`GET .../documents/{doc_id}/chapters`、`POST .../chapters/rebuild`；
   - `ops_quality.py`：`GET/PUT /api/ops/knowledge/quality/config`（PUT 需 manage+原因+审计）；场景下 `GET .../quality/summary`、`GET/POST .../quality/checks`、`GET .../quality/checks/{run_id}`、`GET .../quality/issues`、`GET .../quality/issues/{issue_id}`、`POST .../quality/issues/{issue_id}/dispose`（manage+原因+审计）；
   - 复用 `ops.knowledge.read/manage` 权限码（未新增权限/未改角色矩阵），所有查询带 tenant+scene 隔离、跨场景 404/空；`ops_center.py` 补充审计动作与目标类型中文标签。
7. **运营端前端（products/cangqing-ops）**：
   - 新增 `src/pages/knowledge/SceneStandards.tsx`：标准列表筛选（关键词/分类/状态/审核状态）、新建弹窗（分类、绑定已有文档或上传新文档并选择已启用知识库/可选教材 metadata、说明、适用范围 stage/grade/subject/agents/kb/textbook_versions、生效起止）、草稿编辑、详情 Drawer（版本历史/来源追溯/审核记录）、按状态动作（提交审核/通过/驳回/发布/新建版本/归档，均通过 SensitiveAction 填原因，发布/归档自动走 reauth）；
   - 新增 `SceneTextbooks.tsx`：AntD Tree 学段→年级→科目→教材版本（节点资产计数）、教材文档表（状态/章节数/更新时间）、未归类文档表、自动归类/按元数据重新归类/调整归类 Modal/查看章节 Drawer（章节树、页码、块数、重建章节）、批量自动归类；统计卡展示教材版本/场景文档/已归类/未归类真实总数；
   - 新增 `SceneQualityBoard.tsx`：质量指标卡（最近质检/已检查文档/待处理问题/问题总数，真实数据，未执行质检显示提示）、发起质检、规则配置 Modal（8 条规则开关/严重级别/阈值/忽略前缀/启停总开关 + 必填变更原因）、质检任务记录表、问题清单筛选表格、问题详情 Drawer（证据 JSON/处置复核记录/按状态可用动作与必填原因提交，按钮按 `ops.knowledge.manage` 显隐）；
   - `KnowledgeSceneDetailPage.tsx` 新增「标准知识」「教材目录」页签并将「质量与审计」改为检索健康 + SceneQualityBoard；`routes.tsx` 新增 `/knowledge/:sceneId/standards`、`/knowledge/:sceneId/textbooks` 路由并更新场景页签与接口/迁移说明；`api/knowledge.ts` 新增 WP13 类型与真实 API 封装；`styles/layout.css` 补充 CSS 变量布局样式（目录树选中态、统计卡）。无 mock/写死业务数据。

### 2. 本阶段涉及文件

- 迁移：`migrations/086_o5_standard_chapter_quality.sql`、`migrations/sqlite/086_o5_standard_chapter_quality.sql`（新）
- 后端：`knowledge_standards.py`（新）、`knowledge_quality.py`（新）、`ops_standards.py`（新）、`ops_quality.py`（新）、`knowledge_scene_documents.py`、`knowledge_ingestion.py`、`knowledge_runtime.py`、`background_jobs.py`、`bff.py`、`ops_center.py`、`runtime/storage/db.py`
- 前端：`products/cangqing-ops/src/pages/knowledge/SceneStandards.tsx`（新）、`SceneTextbooks.tsx`（新）、`SceneQualityBoard.tsx`（新）、`KnowledgeSceneDetailPage.tsx`、`src/api/knowledge.ts`、`src/router/routes.tsx`、`src/styles/layout.css`
- 测试：`tests/test_o5_wp13.py`（新，4 项）；`tests/test_o5_wp12.py`、`tests/test_o5_knowledge.py` 迁移版本断言 085→086

### 3. 测试/构建证据（本阶段实测）

| 检查 | 结果 |
|---|---|
| WP13 专项测试 | `.venv` Python：`pytest tests/test_o5_wp13.py -q` → **4 passed in 11.27s**（覆盖迁移/标准生命周期与 Agent 检索过滤/教材自动归类与人工调整/章节树/质量规则任务处置与场景隔离/运营 API 权限 reason reauth 审计） |
| O5 回归（WP13+WP12+WP11+knowledge+upgrade） | `.venv` Python：`pytest tests/test_o5_wp13.py tests/test_o5_wp12.py tests/test_o5_wp11.py tests/test_o5_knowledge.py tests/test_o5_upgrade.py tests/test_ops_auth.py tests/test_ops_center.py -q` → **46 passed in 160.74s** |
| 运营端类型检查 | `pnpm exec tsc --noEmit` → **EXIT=0** |
| 运营端构建 | `pnpm build`（tsc --noEmit && vite build）→ **成功（built in 4m31s，EXIT=0）**；仅既有产物 chunk >500kB 提醒与品牌 svg 未解析提示 |
| 迁移双份一致性 | `migrations/` 与 `migrations/sqlite/` 均含 086，文件数齐平（86/86） |
| 环境说明 | 系统 Python 缺少 `langchain_core` / `rapidocr_onnxruntime` 会导致既有 `test_o5_knowledge`/`test_o5_upgrade` 环境性失败；使用仓库 `.venv` 运行全部通过，不属本阶段代码回归 |

### 4. 关键决策与已知限制

1. **标准与文档关系**：标准记录只存扩展元数据/范围/生效/状态/版本，正文/切片/版本复用现有文档库与 KnowledgeStorage；标准资产的 `knowledge_asset` + 来源 + `derived_from` 关系承载统一资产与追溯；发布标准不强制要求文档已 ready（未加工文档无切片自然不可检索，质量页会以 parse_failed/缺失问题提示）。
2. **检索过滤语义**：绑定到标准的文档被视为标准内容；只要该文档存在任一「已发布 + 生效时间窗口内 + scope 匹配」标准即可检索，否则在 O5 检索（含运营检索测试与 Agent 检索）与 Agent `read_agent_chunks` 中隐藏（`read` 返回 `KNOWLEDGE_STANDARD_UNAVAILABLE`）；未绑定标准的文档不受影响。scope 中 stages/grades/subjects/textbook_versions 仅当文档 metadata 存在对应值时才做匹配校验（文档未填元数据不因此被误隐藏）；agents 仅在请求带 employee_id 时校验（运营检索测试不含 Agent 上下文）；knowledge_base_ids 按当前检索知识库校验。
3. **标准版本**：使用 `lineage_id` 分组；新版本为独立记录（独立 asset），发布新版本自动归档同谱系旧发布版本；草稿期间旧发布版本保持可用；`version` 从 1 递增。已发布/待审核记录不可直接编辑，仅草稿可改。
4. **教材自动归类**：仅当文档 metadata 同时含 `grade/subject/textbook_version` 时归类（stage 可由 grade 推导或指定）；自动创建缺失目录节点并标记 `auto_created`，不删除系统默认目录；人工归类/人工关联（created_by 非自动）后自动归类默认不覆盖（返回 `manual_override`），需显式 `force=true` 才覆盖；自动归类只清理 `auto:classify` 产生的教材/章节关联，不触碰自定义目录关联。
5. **章节物化**：以结构化产物 `chapter_path`（` > ` 层级）为主，heading 无路径时以标题兜底；结构化产物缺失时回退切片 `heading_path`；无内容退回空章节目录；章节表属于查询/引用物化视图，不替代结构化产物源；旧文档可通过重建章节 API/入库重跑生成。
6. **质量检查**：阈值全部从 `system_setting['knowledge_quality']` 读取（默认值仅缺省）；规则配置为租户级；质检任务异步复用 `background_job`，失败重试沿用统一任务治理；问题按文档+类型指纹唯一，复检自动解决/重新打开并在 `knowledge_asset_review` 留痕（系统复核使用 `system:quality_check`/`system:quality_recheck`）；OCR 低置信依赖结构化产物 block confidence（普通文本/无置信解析不会触发）；请留意本阶段测试用注入版本 warnings 验证 OCR/解析告警规则，未跑真实大样本质量基准。
7. **权限**：复用 `ops.knowledge.read/manage`，未新增权限码；标准动作要求原因、publish/archive 额外一次性 reauth；质量配置/问题处置要求原因；所有写操作审计；场景/租户隔离由查询条件强制。
8. **已知未完成/限制**：PG 086 迁移实跑未做（SQLite 自动化验证 + 双份 SQL 齐平，待 WP18/独立 PG 验收）；浏览器人工点验未执行；平台运营端标准列表暂最多 100 条（未做翻页加载）；运营端质量任务异步执行完成后需手动刷新（未做轮询/推送）；真实教材质量基准/OCR 置信阈值调优未做；WP12 遗留（资产分页 UI、metadata JSON 可视化编辑、目录拖拽）未在本阶段处理。
9. **与并行修改关系**：仅修改/新增 O5 相关文件；未提交其他并行工作区文件；未 commit/push/reset/clean；未改 `packages/core` 与 `contracts/openapi/core.yaml`；未新增任务系统/图数据库。

### 5. 下一阶段（WP14 图片素材库）实现前提

- WP13 已提供标准知识可见性/版本体系、教材目录树与章节物化、质量规则/任务/问题处置与资产审核来源衔接；WP14 可直接复用统一资产 `knowledge_asset`、目录树、`knowledge_asset_review`/`knowledge_asset_source`/`knowledge_asset_relation` 与章节/来源定位字段。
- 建议 WP14 开始前确认：图片资产表字段与去重范围（场景内 sha256）、DOCX 图片抽取接入阶段（解析产物资产回调/独立抽取任务）、未配置外部 AI 描述能力时的降级展示、版权/授权（P-03）待确认口径。
- 继续遵守：迁移 PG+SQLite 双份并更新 `CURRENT_VERSION/TABLES`；不修改 Core/契约；不提交模型权重/`.runtime`；不自动 commit/push；每阶段更新 `mem.md` 与 `memory.md`。

### 6. 验收结论与下一阶段阻塞判断（2026-12-30）

**验收结论：WP13 代码层与自动化验收通过，可进入 WP14 图片素材库开发。**

- 对照 WP13 验收标准：5 类标准知识可复用文档上传/绑定、版本化、审核发布、按 scope/生效时间检索且草稿/未生效不进入 Agent 检索（已由 `test_o5_wp13.py` 覆盖）；教材目录树/章节树/教材版本可查询与管理且保留来源（自动归类、人工调整、强制重归类、章节重建均覆盖）；质量规则可配置并生成问题清单、处置复核留痕（后台任务执行与审核记录覆盖）；迁移 086 PG+SQLite 双份且 `CURRENT_VERSION="086"`；O5 回归 + ops auth/center 共 46 passed；运营端 `tsc --noEmit` 与 `pnpm build` 通过；未复制文档存储、未改 Core/契约。
- 尚未完成/限制已记录在 §4 第 8 条，按是否阻塞 WP14 分类如下：

| 事项 | 是否阻塞 WP14 | 说明/计划 |
|---|---|---|
| PG 086 迁移/全链路实跑未做 | 不阻塞 WP14 开发 | 已有 SQLite 自动化验证 + PG/SQLite SQL 双份齐平；按既有节奏留到 WP18 / 独立 PG 验收统一复测（上线门禁前必须完成） |
| 浏览器人工点验未执行 | 不阻塞 WP14 开发 | 属于用户/验收执行项，可与 WP14 并行；未点验前不得对外宣称产品验收完成 |
| 真实教材质量基准 / OCR 置信阈值调优未做 | 不阻塞 WP14 开发 | 规则已配置化、证据已落库，后续按真实样本调整 `knowledge_quality` 配置即可，无需改代码结构 |
| 运营端标准列表最多 100 条（未翻页） | 不阻塞 WP14 | 后续 UI 优化项 |
| 质检任务完成后需手动刷新（未轮询/推送） | 不阻塞 WP14 | 后续交互优化项 |
| WP12 遗留：资产分页 UI、metadata JSON 可视化编辑、目录拖拽 | 不阻塞 WP14 | 既有遗留，后续统一 UI 优化，不影响图片资产数据模型/API 建设 |
| 系统 Python 缺 `langchain_core`/`rapidocr_onnxruntime` | 不阻塞 | 属本机环境差异，使用仓库 `.venv` 运行全绿 |
| WP14 产品/设计待确认：图片资产字段与去重范围（场景内 sha256）、DOCX 图片抽取接入阶段、外部 AI 描述未配置降级、版权口径（P-03） | 不阻塞工程开工，但阻塞对应功能定稿 | 建议 WP14 开始前确认；未确认部分按「可配置/未开通清晰提示」实现，不伪造能力/不写死口径 |

- **结论**：WP13 无工程阻塞项，可继续 WP14；WP14 需遵守迁移 087 顺延双份、统一资产/目录/审核/来源复用与不修改 Core/契约约束。PG 实跑与人工点验作为最终上线前必须补齐的验收项跟踪，不阻塞下一阶段开发但不得省略或伪造结论。

---

## WP14 — 图片素材库（2026-12-30）

### 1. 本阶段实际实现清单

1. **迁移 087（PG + SQLite 双份）**：`migrations/087_o5_image_asset.sql` 与 `migrations/sqlite/087_o5_image_asset.sql`：
   - 新增 `knowledge_image_asset`（`asset_id/storage_backend/blob_key/sha256/mime_type/file_size/width/height/file_name/title/description/image_type/stage/grade/subject/textbook_version/chapter_path/knowledge_points/tags/source_type/source_document_id/source_version_id/source_page/source_bbox/source_file_name/caption/extraction_method/extractor_version/ocr_text/description_source/license_type/source_note/status/review_status/metadata/created_by/updated_by/created_at/updated_at`）；
   - 唯一索引 `(tenant_id, scene_id, sha256)` 场景内去重、`(tenant_id, asset_id)` 资产唯一，列表/筛选/来源文档索引；
   - `db.py` `CURRENT_VERSION="087"`、`TABLES` 增加 `knowledge_image_asset`；PG/SQLite 各 87 个迁移文件齐平。
2. **图片素材模块 `knowledge_images.py`（新文件）**：
   - 图片二进制只经 `KnowledgeStorage`（Local/MinIO/OSS）保存（人工上传走 `put_object`，抽取复用解析阶段已存资产路径），数据库只保存 `storage_backend/blob_key/sha256` 等元数据；读取经授权内容接口，不直接暴露 `blob_key`；
   - 人工上传：PNG/JPEG/GIF/WebP/BMP 魔数校验、默认上限 20MB（`CQ_O5_KNOWLEDGE_MAX_IMAGE_MB` 可调）、Pillow/纯 Python 尺寸识别；场景内 `sha256` 去重复用同一图片资产与 blob，重复上传追加 `knowledge_asset_source` 来源记录而不覆盖既有元数据；
   - 统一资产：每张图片创建 `knowledge_asset`（asset_type=image、source_ref_type=image、status/review 镜像），来源写 `knowledge_asset_source`，业务引用复用 `knowledge_asset_relation`；
   - DOCX 图片提取登记：入库成功后自动入队 `knowledge_image_extract`（幂等 biz_key `image-extract:{document_id}:{version_id}`）；后台任务读取结构化产物 figure 块与 `assets` 记录，登记图片资产并保留来源文档/版本/页码/章节/图注/OCR 文本/抽取器/bbox/文档 metadata（stage/grade/subject/textbook_version）；重复执行幂等不重复追加来源；同时提供手动 `POST .../documents/{doc_id}/images/extract`；
   - 元数据编辑：标题/描述/图片类型/学段/年级/学科/教材版本/章节/知识点/标签/OCR 文本/版权类型/来源备注/metadata；同步更新统一资产标题/描述/metadata 与版本；
   - 审核/生命周期：`draft → pending_review → ready(approved) → published → archived`，`submit_review/approve/reject/publish/archive`；发布要求审核通过（409 `KNOWLEDGE_IMAGE_REVIEW_REQUIRED`）；非法状态 409 `KNOWLEDGE_IMAGE_INVALID_STATE`；每次动作写 `knowledge_asset_review`（asset_type=image、review_type=image_review、ref_id=image_id，只增）；支持批量审核 `batch_image_action`（逐条返回成功/失败，上限 200）；
   - 检索/筛选/目录派生：`list_images` 支持关键词（标题/描述/文件名/OCR/图注/章节/标签/知识点）、图片类型/来源/状态/审核状态/来源文档/学段年级学科教材版本筛选；`get_image_facets` 按图片元数据派生「学段→年级→学科→教材版本」层级及各类型/来源/状态计数与真实 totals；
   - 可配置处理：`system_setting['knowledge_image_processing']`（`ocr_enabled/description_enabled/classify_enabled/provider/model`，可通过 GET/PUT `/api/ops/knowledge/images/config` 配置）；处理任务复用 `background_job`（`knowledge_image_process`，幂等 handler，重复显式触发使用唯一 biz_key）；OCR 用现有解析 OCR 能力，不可用记录 `unavailable`/异常记录 `failed`；外部图片描述/分类适配器未接入，未配置 provider/model 记录 `not_configured`、已配置未接入记录 `not_integrated`，不伪造描述/分类结果；DOCX 图片解析阶段 OCR 文本直接继承（遵循解析配置 `ocr_images_enabled`/疑似文字筛选）。
3. **入库钩子**：`knowledge_ingestion.py` 在文档成功发布后入队图片抽取任务（best-effort，不影响主入库）；`background_jobs.py` `JOB_TYPES` 与 `default_handlers` 注册 `knowledge_image_extract` / `knowledge_image_process`。
4. **运营端 API `ops_images.py`（新文件，挂载 `bff.py`）**：
   - `GET/PUT /api/ops/knowledge/images/config`（PUT 需 manage+原因+审计）；
   - 场景下：`GET .../images`（筛选分页，返回 `content_url`）、`GET .../images/facets`、`POST .../images`（multipart 上传 image_type/元数据/版权备注）、`POST .../images/review`（批量审核，原因；publish/archive 需 reauth）、`POST .../documents/{doc_id}/images/extract`、`GET .../images/{id}`、`GET .../images/{id}/content`（授权流式返回 inline 图片）、`PATCH .../images/{id}`（元数据编辑）、`POST .../images/{id}/actions`（状态流转，原因；publish/archive 需 reauth）、`POST .../images/{id}/process`（异步处理任务）；
   - 复用 `ops.knowledge.read/manage` 权限码、tenant+scene 隔离、写操作审计；`ops_center.py` 增加图片审计动作与目标类型标签。
5. **运营端前端（products/cangqing-ops）**：
   - 新增 `src/pages/knowledge/SceneImages.tsx`：真实统计卡（总数/已发布/教材提取/占用存储）、左侧按元数据派生的学段→年级→学科→教材版本目录树、右侧图片墙/列表切换、关键词/类型/来源/状态/审核筛选与已选条件标签、上传弹窗（文件+元数据+版权备注）、从文档抽取向导、批量审核（提交审核/通过/驳回/发布/归档，SensitiveAction 填原因并自动 reauth）、详情 Drawer（原图预览、元数据/尺寸/大小/sha、来源追溯、业务引用与关联、审核记录）、元数据编辑弹窗、图片处理配置弹窗、发起 OCR/描述处理按钮；
   - `KnowledgeSceneDetailPage.tsx` 新增「图片素材」页签与 `SceneImages` 渲染；`routes.tsx` 新增 `/knowledge/:sceneId/images`；`api/knowledge.ts` 新增 WP14 类型与真实 API 封装；`styles/layout.css` 新增图片墙/卡片/缩略图/详情预览样式（全部 CSS 变量，单一字体）。

### 2. 本阶段涉及文件

- 迁移：`migrations/087_o5_image_asset.sql`、`migrations/sqlite/087_o5_image_asset.sql`（新）
- 后端：`knowledge_images.py`（新）、`ops_images.py`（新）、`knowledge_ingestion.py`、`background_jobs.py`、`bff.py`、`ops_center.py`、`runtime/storage/db.py`
- 前端：`products/cangqing-ops/src/pages/knowledge/SceneImages.tsx`（新）、`KnowledgeSceneDetailPage.tsx`、`src/api/knowledge.ts`、`src/router/routes.tsx`、`src/styles/layout.css`
- 测试：`tests/test_o5_wp14.py`（新，3 项）；`tests/test_o5_wp13.py`、`tests/test_o5_wp12.py`、`tests/test_o5_knowledge.py` 迁移版本断言 086→087

### 3. 测试/构建证据（本阶段实测）

| 检查 | 结果 |
|---|---|
| WP14 专项测试 | `.venv` Python：`pytest tests/test_o5_wp14.py -q` → **3 passed in 12.29s**（覆盖迁移/上传去重与多来源/元数据编辑与资产同步/审核生命周期/筛选与目录派生/场景隔离/内容读取/DOCX 抽图登记与幂等/处理配置与 not_configured 不伪造/API 权限 reason reauth 审计） |
| O5 + ops 回归（8 文件） | `.venv` Python：`pytest tests/test_o5_wp14.py tests/test_o5_wp13.py tests/test_o5_wp12.py tests/test_o5_wp11.py tests/test_o5_knowledge.py tests/test_o5_upgrade.py tests/test_ops_auth.py tests/test_ops_center.py -q` → **49 passed in 175.10s** |
| 运营端类型检查 | `pnpm exec tsc --noEmit` → **EXIT=0** |
| 运营端构建 | `pnpm build`（tsc --noEmit && vite build）→ **成功（built in 4m40s，EXIT=0）**；仅既有产物 chunk >500kB 提醒与品牌 svg 未解析提示 |
| 迁移双份一致性 | `migrations/` 与 `migrations/sqlite/` 均含 087，文件数齐平（87/87） |
| 测试样本说明 | 使用 Windows 本机 `Pillow` 生成真实 PNG、`python-docx` 生成含两张嵌入图片与图注的真实 DOCX，经真实解析/入库/后台任务抽取验证 |

### 4. 关键决策与已知限制

1. **确认采用的决策**：图片按场景内 `sha256` 去重；首期覆盖 DOCX 教材图片提取 + 人工上传，PDF 图片提取待 MinerU/版式能力部署后再增强（当前 PDF 解析器未输出图片块，不伪造）；外部 AI 描述/分类做成可配置开关，未配置/未接入明确记录 `not_configured/not_integrated`，不生成假描述/假分类；版权/授权字段先保存 `license_type/source_note` 供审核与展示，具体版权合规口径（P-03）仍待确认；人工上传/重处理的 OCR 默认关闭（`ocr_enabled=False`），DOCX 图片 OCR 沿用解析配置与疑似文字筛选；不提供物理删除，图片通过归档/停用退出使用，被引用时不做误删。
2. **存储与安全**：图片二进制只在 KnowledgeStorage，数据库只存元数据/blob 引用/sha256；内容读取必须经 `GET .../images/{id}/content` 的运营会话 + `ops.knowledge.read` + tenant/scene 校验，响应 `inline` + `X-Content-Type-Options: nosniff`，不暴露 `blob_key`；上传做图片魔数校验与大小限制。
3. **统一资产衔接**：图片资产状态/审核与 `knowledge_asset` 镜像；来源写 `knowledge_asset_source`（DOCX 抽图按文档/版本/页码/章节/locator/图注/bbox 追加）；业务引用使用通用 `knowledge_asset_relation`，详情返回引用关系与 `cited_by_count`。
4. **处理任务与不伪造**：`knowledge_image_extract` / `knowledge_image_process` 均复用统一 `background_job`，handler 幂等；无独立任务系统。外部图片描述/分类能力仅有配置字段与状态，未接入任何外部供应商调用；OCR 对提取图片主要复用解析阶段结果，手动处理时调用现有解析 OCR（不可用/失败如实记录状态）。
5. **前端交互**：详情/列表/图片墙均为真实接口；处理/抽图任务异步，完成后需手动刷新（未做轮询/推送）；图片墙当前按页 24 张，列表分页；批量操作单次上限 200（后端限制）。
6. **已知未完成/限制**：PDF 图片提取未实现（依赖 MinerU/版式能力，当前未部署）；外部 AI 图片描述/分类仅配置与状态占位，未接入真实供应商（待 P-05 明确）；未生成缩略图（直接展示原图，原图按限制加载）；未实现图片向量检索（当前为元数据/关键词/OCR/标签检索，向量检索待 WP17/后续按需评估）；未做图片 OCR 筛选效果/大批量性能基准；PG 087 迁移实跑未做（SQLite 自动化 + 双份 SQL 齐平，留 WP18/独立 PG 验收）；浏览器人工点验未执行；WP12/WP13 遗留（资产分页 UI、metadata JSON 可视化编辑、目录拖拽、标准列表 100 条、质检任务手动刷新）仍在；未改 Core/契约、未 commit/push。
7. **与并行修改关系**：仅修改/新增 O5 相关文件；未提交其他并行工作区文件；未 commit/push/reset/clean。

### 5. 下一阶段（WP15 试题与试卷库）实现前提

- WP14 已提供图片资产注册/来源/审核/关系/内容读取与 `SHA-256` 去重基础；WP15 试题/试卷配图可通过 `knowledge_asset_relation`（`uses_image`）引用图片资产而不复制 blob，并复用来源追溯字段。
- 建议 WP15 开始前确认：试卷/试题字段与题型/难度口径（运营配置化）、试卷导入解析范围（结构化导入/人工录入优先，复杂 OCR 按能力渐进）、知识点关联方式（统一资产关系/后续图谱）、配图引用与版权展示规则、是否需要独立的试卷原始文件上传入口。
- 继续遵守：迁移 088 顺延 PG+SQLite 双份并更新 `CURRENT_VERSION/TABLES`；不修改 Core/契约；不新建微服务/任务系统；不自动 commit/push；每阶段更新 `mem.md` 与 `memory.md`。

### 6. 限制补齐与验收/阻塞判断（2026-12-30）

**验收结论：WP14 代码层与自动化验收通过，可进入 WP15 试题与试卷库开发。**

- 对照 WP14 约定范围：管理员可上传图片并维护元数据（已实现）；DOCX 教材提取图片进入图片库并保留来源（文档/版本/页码/章节/图注/bbox/OCR，已实现）；图片墙/列表/按元数据派生目录/搜索筛选/详情与来源引用/审核记录可用（已实现）；重复图片按场景内 `sha256` 去重且来源可多条（已实现）；被引用图片默认不提供物理删除、通过归档/停用退出（已实现）；审核/批量审核/权限/原因/reauth/审计/tenant+scene 隔离通过；迁移 087 双份齐平；`test_o5_wp14.py` 3 passed、O5+ops 回归 8 文件 49 passed、`tsc --noEmit` 0、`pnpm build` 成功；未改 Core/契约。

**未完成项与限制（已写入 §4，以下补充分类）：**

| 事项 | 是否阻塞 WP15 | 说明/计划 |
|---|---|---|
| PDF 图片提取未实现 | 不阻塞 WP15 开发 | 当前 PDF 解析器未输出图片 block；需 MinerU/版式能力部署后增强，未部署前不伪造。WP15 配图可复用 DOCX 提取 + 人工上传图片资产 |
| 外部 AI 图片描述/分类未接入供应商（P-05） | 不阻塞 WP15 开发，但阻塞语义化描述/分类定稿 | 当前仅保存配置与 `not_configured/not_integrated` 状态，不生成假描述/假分类；待用户明确供应商/模型后接入 |
| 版权/授权具体合规口径（P-03） | 不阻塞工程开工，但阻塞版权展示/合规验收定稿 | 已保存 `license_type/source_note` 字段并参与审核展示，具体校验/展示文案待确认 |
| 未生成缩略图（直接加载原图） | 不阻塞 WP15 | 预览可用性已满足；后续大批量图片墙可按需增加缩略图派生对象（仍存 KnowledgeStorage，不存 DB） |
| 未实现图片向量检索 | 不阻塞 WP15 | 当前提供元数据/关键词/OCR/标签检索；图片向量化与统一 Agent 资产检索按计划在 WP17 评估/接入 |
| 抽取/处理任务完成后需手动刷新（无轮询/推送） | 不阻塞 WP15 | 异步任务复用 `background_job`，后续交互优化 |
| 批量审核单次上限 200 张、上传默认上限 20MB（可配） | 不阻塞 WP15 | 运行参数配置化，按需调整环境/后续运营配置 |
| 真实大样本性能基准/OCR 筛选效果未测 | 不阻塞 WP15 开发 | 后续 WP18 验收按真实教材样本补测 |
| PG 087 迁移实跑未做 | 不阻塞 WP15 开发 | SQLite 自动化 + PG/SQLite SQL 双份齐平；上线门禁前（WP18/独立 PG 验收）必须复测 |
| 浏览器人工点验未执行 | 不阻塞 WP15 开发 | 用户验收执行项，可与 WP15 并行；未点验前不得宣称产品验收完成 |
| WP12/WP13 遗留：资产分页 UI、metadata JSON 可视化编辑、目录拖拽、标准列表 100 条、质检任务手动刷新 | 不阻塞 WP15 | 既有遗留，不影响 WP15 数据模型/接口建设，后续统一优化 |

- **结论**：WP14 无工程阻塞项，可继续 WP15；WP15 需遵守迁移 088 顺延 PG+SQLite 双份、复用统一资产/图片资产关系（配图引用 `uses_image`，不复制 blob）/审核/来源与不修改 Core/契约约束。PDF 图片提取、外部 AI 描述/分类与版权口径作为后续增强/待确认项跟踪，不阻塞开发但不得伪造或省略。

---

## WP15 — 试题与试卷库（2026-12-30）

### 1. 本阶段实际实现清单

1. **迁移 088（PG + SQLite 双份）**：`migrations/088_o5_exam_paper_question.sql` 与 `migrations/sqlite/088_o5_exam_paper_question.sql`：
   - 新增 `knowledge_exam_paper`（`asset_id/title/year/region/exam_type/subject/stage/grade/source_type/source_file_name/source_storage_backend/source_blob_key/source_sha256/source_mime_type/source_file_size/source_version_id/license_type/source_note/status/review_status/metadata` + 审计字段）；
   - 新增 `knowledge_exam_question`（`asset_id/paper_id/question_no/question_type/stem/options/answer/analysis/difficulty/knowledge_point_ids/score/source_page/source_page_end/source_bbox/source_text/source_paper_id/source_version_id/license_type/source_note/status/review_status/metadata` + 审计字段）；
   - 唯一索引 `(tenant_id, asset_id)`、试卷层级索引 `(tenant_id, scene_id, year, region, exam_type, subject)`、试题 `(tenant_id, scene_id, paper_id, question_no)` / `(question_type, difficulty)` / 状态索引；
   - `db.py` `CURRENT_VERSION="088"`、`TABLES` 增加 `knowledge_exam_paper`/`knowledge_exam_question`；PG/SQLite 各 88 个迁移文件齐平。
2. **可配置口径 `system_setting['knowledge_exam_config']`**：内置默认值与规范化/校验：题型（单选/多选/判断/填空/简答/计算/实验/材料分析/其他）、难度（容易/中等/困难）、学科默认列表、考试类型（月考/期中/期末/模拟/中考/高考/学业水平/竞赛/其他）、导入参数（`max_questions=500`、`max_file_size_mb=50`、允许扩展名、`auto_extract_enabled=false`、`auto_extract_note`）；提供 `GET/PUT /api/ops/knowledge/exams/config`（PUT 需 manage + 原因 + 审计），运行时校验与筛选枚举均读配置不写死；录入支持中文 label 自动归一为配置 value。
3. **试卷组织与 CRUD**：按年份→地区→考试类型→学科组织（同时保存学段/年级/标题/来源/许可证/来源说明/metadata）；创建/编辑草稿（仅草稿可编辑，其余 409 `KNOWLEDGE_EXAM_IMMUTABLE`）、列表（关键词/年份/地区/考试类型/学科/学段/年级/状态/审核筛选分页）、详情（含试题列表/来源/审核记录/自动抽题状态/文件链接）、`GET .../papers/facets` 派生层级树与统计 totals（试卷数/已发布/草稿/归档/有原文件/试题数/独立试题/缺答案/缺解析）。
4. **试题结构化**：字段含 `paper_id`（可空，支持独立试题）、`question_no`、`question_type`、`stem`、`options`（JSON 数组，支持字符串/对象/JSON 文本归一）、`answer`、`analysis`、`difficulty`、`knowledge_point_ids`、`score`、`source_page/source_page_end/source_bbox/source_text/source_paper_id/source_version_id`；无答案/解析保持空字符串并返回 `has_answer`/`has_analysis=false`，不伪造；列表/筛选（关键词/所属试卷/独立试题/题型/难度/状态/审核/知识点）与详情（来源/审核/配图/知识点/所属试卷）。
5. **原始试卷文件**：复用 KnowledgeStorage 存储（`knowledge_base_id="exams"` 对象 key），上传校验配置化扩展名/大小/空内容，保存 `storage_backend/blob_key/sha256/mime_type/file_size/version`，追加 `knowledge_asset_source` 来源（`source_ref_type=paper_file`）并更新资产 metadata；提供授权下载流接口（不暴露 `blob_key`，`X-Content-Type-Options: nosniff`）；不存文件二进制到 DB、不物理删除已发布/被引用资产（归档/停用为主）。
6. **结构化 JSON 批量导入**：`POST .../questions/import`：支持 `paper_id` 可选（无则独立试题）、`mode=skip_existing|upsert`、逐项字段校验并整批原子失败（422 `KNOWLEDGE_EXAM_IMPORT_INVALID`，`details.errors` 含 index/field/message，不写入任何数据）；同试卷按 `(paper_id, question_no)` 幂等跳过/upsert 更新草稿，独立试题按 `(question_no, stem)` 幂等；upsert 仅更新草稿，更新不重复追加来源；返回 created/updated/skipped/failed 与逐项结果。
7. **统一资产/关系/来源/审核**：试卷/试题分别登记 `knowledge_asset`（`asset_type=exam_paper/question`、`source_ref_type` 对应）；关系复用 `knowledge_asset_relation`：试题→试卷 `part_of_paper`、试题→图片 `uses_image`（引用 WP14 图片资产，不复制 blob，校验同场景且未归档）、试题→知识点资产 `tests_knowledge_point`（存在对应资产时建立，否则仅保存 ID）；来源写 `knowledge_asset_source`（试卷人工/上传/导入；试题来源试卷/版本/页码/bbox/原文/locator/extractor）；审核/发布生命周期 `draft → pending_review → ready(approved) → published → archived`，发布前提审核通过（409 `KNOWLEDGE_EXAM_REVIEW_REQUIRED`）、非法状态 409 `KNOWLEDGE_EXAM_INVALID_STATE`、每次动作写 `knowledge_asset_review`（`paper_review`/`question_review`，`ref_id` 业务 ID，只增）并镜像统一资产状态；支持测试/更新后重新审核（驳回回草稿）。
8. **未部署能力明确提示**：复杂试卷 OCR/版面自动抽题提供 `POST .../papers/{id}/auto-extract` 返回 501 `KNOWLEDGE_EXAM_AUTO_EXTRACT_UNAVAILABLE`（details `available=false` + 配置化提示文案「需人工录入/暂未开通」），不伪造抽取结果；试卷详情返回 `auto_extract` 状态供前端显示。
9. **运营端 API `ops_exams.py`（挂载 `bff.py`）**：配置 GET/PUT；场景下试卷列表/facets/创建/详情/编辑/原文件上传下载/actions/auto-extract；试题列表/创建/导入/详情/编辑/actions；复用 `ops.knowledge.read/manage` 权限码（未新增权限/未改角色矩阵）、tenant+scene 隔离（跨场景 404/空）、写操作审计（配置/创建/编辑/上传/导入/actions）、actions 与配置/导入要求 `X-Ops-Reason`，发布/归档额外一次性 reauth；`ops_center.py` 补充 `knowledge.exam.*` 审计动作与 `knowledge_exam_paper/question/config` 目标类型中文标签。
10. **运营端前端（products/cangqing-ops）**：
    - 新增 `src/pages/knowledge/SceneExams.tsx`：真实统计卡（试卷/已发布/试题/独立试题/缺答案/缺解析）、左侧年份→地区→考试类型→学科目录树、右侧「试卷库/试题库」双页签；
    - 试卷库：关键词/状态/审核筛选、新建/编辑试卷弹窗（标题/年份/地区/配置枚举考试类型与学科/学段/年级/版权/来源说明/metadata JSON）、详情 Drawer（状态/元数据/原始文件上传替换与下载/自动抽题「需人工录入/暂未开通」提示/试卷审核发布归档 SensitiveAction/试卷试题表/来源追溯/审核记录）；
    - 试题库：关键词/所属试卷（含独立试题）/题型/难度/状态筛选、新建/编辑试题弹窗（题号/所属试卷/题型/难度/分值/题干/动态选项列表/答案/解析/知识点 ID/配图多选图片素材/来源页码/bbox/原文/版本/版权说明）、结构化 JSON 批量导入弹窗（试卷/模式/JSON/原因 + 校验错误明细提示）、试题详情 Drawer（题干选项/无答案与解析明确提示/知识点/配图预览/来源原文/审核记录/生命周期操作）、独立试题列表；
    - `KnowledgeSceneDetailPage.tsx` 新增「试题试卷」页签；`routes.tsx` 新增 `/knowledge/:sceneId/exams`；`api/knowledge.ts` 新增 WP15 类型与真实 API 封装；`styles/layout.css` 新增 CSS 变量样式（表单网格/枚举行/题干/配图网格），单一字体、无 mock/写死业务数据、无数据空状态。

### 2. 本阶段涉及文件

- 迁移：`migrations/088_o5_exam_paper_question.sql`、`migrations/sqlite/088_o5_exam_paper_question.sql`（新）
- 后端：`knowledge_exams.py`（新）、`ops_exams.py`（新）、`bff.py`、`ops_center.py`、`runtime/storage/db.py`
- 前端：`products/cangqing-ops/src/pages/knowledge/SceneExams.tsx`（新）、`KnowledgeSceneDetailPage.tsx`、`src/api/knowledge.ts`、`src/router/routes.tsx`、`src/styles/layout.css`
- 测试：`tests/test_o5_wp15.py`（新，4 项）；`tests/test_o5_wp14.py`、`test_o5_wp13.py`、`test_o5_wp12.py`、`test_o5_knowledge.py` 迁移版本断言 087→088

### 3. 测试/构建证据（本阶段实测）

| 检查 | 结果 |
|---|---|
| WP15 专项测试 | `.venv` Python：`pytest tests/test_o5_wp15.py -q` → **4 passed in 7.95s**（覆盖迁移 088/配置默认与校验/试卷 CRUD 与层级筛选及场景隔离/结构化导入幂等与 upsert/整批校验失败原子性/独立试题/原文件存储来源下载/大小与扩展名校验/配图 uses_image 不复制 blob 与跨场景拒绝/知识点关系/无答案解析不伪造/试卷与试题审核发布归档/冻结不可编辑/自动抽题 501/API 权限 reason reauth 审计/只读账号） |
| O5 + ops 回归（9 文件） | `.venv` Python：`pytest tests/test_o5_wp15.py tests/test_o5_wp14.py tests/test_o5_wp13.py tests/test_o5_wp12.py tests/test_o5_wp11.py tests/test_o5_knowledge.py tests/test_o5_upgrade.py tests/test_ops_auth.py tests/test_ops_center.py -q` → **53 passed in 187.36s** |
| 运营端类型检查 | `pnpm exec tsc --noEmit` → **EXIT=0** |
| 运营端构建 | `pnpm build`（tsc --noEmit && vite build）→ **成功（built in 5m40s，EXIT=0）**；仅既有产物 chunk >500kB 提醒与品牌 svg 未解析提示 |
| 迁移双份一致性 | `migrations/` 与 `migrations/sqlite/` 均含 088，文件数齐平（88/88） |

### 4. 关键决策与已知限制

1. **口径确认**：按用户给定实现口径落地——题型/难度/学科/考试类型/导入阈值全部落 `system_setting['knowledge_exam_config']`（默认值仅缺省，运营可改）；原始文件只存 KnowledgeStorage + 来源引用；配图仅引用 WP14 图片资产（`uses_image`），不复制 blob；知识点首期存 JSON `knowledge_point_ids` 并在存在对应统一资产时建 `tests_knowledge_point` 关系，完整知识点图谱/实体由 WP16 承接；版权/授权仅保存字段（`license_type/source_note`）供审核展示，合规口径（P-03）仍待确认。
2. **状态与不可变**：试卷/试题仅 `draft` 可编辑、上传/替换原文件、导入（已归档/待审核/已发布返回 409 `KNOWLEDGE_EXAM_IMMUTABLE`）；发布必须审核通过；归档不物理删除；更新（含 upsert）不重复追加来源记录；统一资产状态与审核状态镜像同步。
3. **导入幂等语义**：有 `paper_id` 按 `(paper_id, question_no)` 去重（`skip_existing` 跳过 / `upsert` 仅更新草稿），独立试题按 `(question_no, stem)` 去重；同批次重复题号或字段非法整批 422 不落库；`upsert` 遇到非草稿既有试题跳过并标记 `not_editable`。
4. **配图与跨场景**：`image_ids` 必须为当前场景未归档 `knowledge_image_asset`，否则 422；关联通过 `knowledge_asset_relation(uses_image)`，不修改图片资产/blob；更新试题时仅重建该试题 `part_of_paper/uses_image/tests_knowledge_point` 关系，不动其他资产创建的关系。
5. **自动抽题**：当前只保存配置与明确 501 提示，不创建任务/不伪造抽取；待 MinerU/版面能力部署（P-05）后可在现有 `background_job` 上新增抽取任务类型。
6. **已知未完成/限制**：复杂试卷 OCR/版面自动抽题未实现（依赖 MinerU/版式未部署，当前提示需人工录入/暂未开通）；试卷文件解析为结构化试题未实现；未做试题全文/向量检索（当前关系型筛选 + 关键词 LIKE，统一资产检索/工具由 WP17 承接）；知识点筛选为 JSON LIKE，知识图谱实体/关系由 WP16 承接；未做试卷/试题批量审核与批量操作（仅单条 actions）；试卷列表/树/试题列表分页已支持但前端试卷选择器最多加载 200 条；PG 088 迁移实跑未做（SQLite 自动化 + 双份 SQL 齐平，上线前 WP18/独立 PG 验收必须复测）；浏览器人工点验未执行；WP12/WP13/WP14 遗留（资产分页 UI、metadata JSON 可视化编辑、目录拖拽、标准列表 100 条、质检任务手动刷新、图片缩略图/向量检索、PDF 图片提取、外部 AI 图片描述/分类）仍在。
7. **与并行修改关系**：仅修改/新增 O5 相关文件；未提交其他并行工作区文件；未 commit/push/reset/clean；未改 `packages/core` 与 `contracts/openapi/core.yaml`；未新建微服务/任务系统/图数据库；未提交 `.runtime`/模型权重。

### 5. 下一阶段（WP16 知识图谱）实现前提

- WP15 已提供试卷/试题业务表与统一资产衔接（试卷/试题资产、`part_of_paper`/`uses_image`/`tests_knowledge_point` 关系、来源追溯与审核发布），试题 `knowledge_point_ids` 可被 WP16 图谱实体引用/关联；后续可将知识点 ID 迁移到 `kg_entity` 并保持兼容。
- WP16 建议开始前确认：`kg_entity/kg_relation/kg_evidence` 表字段与 PG/SQLite 兼容查询方式（不引入图数据库）、实体归一化/合并拆分/人工锁定（`manual_locked`）、Agent 抽取配置与未配置不伪造、图谱审核发布与版本、运营端可视化方案。
- 继续遵守：迁移 089 顺延 PG+SQLite 双份并更新 `CURRENT_VERSION/TABLES`；不修改 Core/契约；不新建任务系统/微服务/图数据库；不自动 commit/push；每阶段更新 `mem.md` 与 `memory.md`。

### 6. 限制补齐与验收/阻塞判断（2026-12-30）

**验收结论：WP15 代码层与自动化验收通过，可进入 WP16 知识图谱开发。**

- 对照 WP15 约定范围：可按年份/地区/考试类型/学科管理试卷与试题（试卷 CRUD/层级筛选/facets/详情，已实现）；独立试题可存在（`paper_id=''`，已实现）；题干/选项/答案/解析/难度/分值/知识点/配图/来源完整（结构化字段、来源追溯、配图 `uses_image`、知识点关系，已实现）；配图引用图片资产不复制 blob（`uses_image` + 资产关系测试，已实现）；审核发布/权限/审计/reauth/原因/场景隔离（已实现）；无答案不伪造（空字符串 + `has_answer/has_analysis=false`，已实现）；原始文件 KnowledgeStorage 存储与来源追溯（上传/下载/来源记录，已实现）；复杂试卷自动抽题明确 501「需人工录入/暂未开通」（已实现）；迁移 088 双份齐平、`test_o5_wp15.py` 4 passed、O5+ops 回归 9 文件 53 passed、`tsc --noEmit` 0、`pnpm build` 成功；未改 Core/契约。

**未完成项与限制分类：**

| 事项 | 是否阻塞 WP16 | 说明/计划 |
|---|---|---|
| 复杂试卷 OCR/版面自动抽题未实现 | 不阻塞 WP16 开发 | 依赖 MinerU/版式能力未部署；当前明确 501 提示「需人工录入/暂未开通」，不伪造；后续能力部署后复用 background_job 增加抽取任务 |
| 试题未入全文/向量检索（统一资产检索） | 不阻塞 WP16 开发 | 当前关系型筛选/关键词 LIKE；统一资产检索与 Agent 工具（exam.search 等）由 WP17 承接 |
| 知识点实体/关系未图谱化 | 不阻塞 WP16 开发 | WP15 保存 `knowledge_point_ids` 并在存在资产时建 `tests_knowledge_point`；WP16 建设 kg_entity/kg_relation 后可迁移/关联 |
| 版权/授权合规口径（P-03） | 不阻塞 WP16 开发，但阻塞版权合规展示定稿 | 已保存 `license_type/source_note` 并展示/参与来源追溯，具体校验/展示文案待确认 |
| 试卷/试题批量审核、批量操作未做 | 不阻塞 WP16 | 当前单条 actions + 导入批量；后续按 UI 需求增补 |
| 前端试卷选择器最多加载 200 条 | 不阻塞 WP16 | 试卷列表分页已支持；选择器后续可改远程搜索 |
| PG 088 迁移实跑未做 | 不阻塞 WP16 开发 | SQLite 自动化 + PG/SQLite SQL 双份齐平；上线门禁前（WP18/独立 PG 验收）必须复测 |
| 浏览器人工点验未执行 | 不阻塞 WP16 开发 | 用户验收执行项，可与 WP16 并行；未点验前不得宣称产品验收完成 |
| WP12/WP13/WP14 遗留（资产分页 UI、metadata JSON 编辑、目录拖拽、标准 100 条、质检手动刷新、图片缩略图/向量检索、PDF 图片提取、外部 AI 描述分类） | 不阻塞 WP16 | 既有遗留，后续统一优化，不影响 WP16 图谱数据模型/接口建设 |

- **结论**：WP15 无工程阻塞项，可继续 WP16；WP16 需遵守迁移 089 顺延 PG+SQLite 双份、复用统一资产/来源/审核与不引入图数据库/不修改 Core/契约约束。自动抽题、统一检索与版权口径作为后续增强/待确认项跟踪，不阻塞开发但不得伪造或省略。

---

## WP16 — 知识图谱（2026-12-30）

### 1. 本阶段实际实现清单

1. **迁移 089（PG + SQLite 双份）**：`migrations/089_o5_kg_graph.sql` 与 `migrations/sqlite/089_o5_kg_graph.sql`：
   - 新增 `kg_entity`（`asset_id/entity_type/name/canonical_key/aliases/properties/status/review_status/source_kind/manual_locked/confidence/version/merged_into/metadata` + 审计字段）；
   - 新增 `kg_relation`（`source_entity_id/target_entity_id/relation_type/properties/status/review_status/source_kind/manual_locked/confidence/version/metadata` + 审计字段）；
   - 新增 `kg_evidence`（`entity_id/relation_id/source_asset_id/source_type/source_version_id/page_start/page_end/chapter_path/locator/bbox_json/quote/extractor/extractor_version/confidence/metadata` + 审计字段），只增不改；
   - 索引：实体 `(tenant_id, asset_id)` 唯一、`(tenant_id, scene_id, entity_type, canonical_key)` 唯一（`WHERE status <> 'merged'`）、`(entity_type,status,updated_at)`、`name`、`merged_into`；关系 `(tenant_id, scene_id, source_entity_id, target_entity_id, relation_type)` 唯一（`WHERE status <> 'archived'`）及 source/target/status 索引；证据 entity/relation/source 索引；
   - `db.py` `CURRENT_VERSION="089"`、`TABLES` 增加 `kg_entity`/`kg_relation`/`kg_evidence`；PG/SQLite 各 89 个迁移文件齐平。
2. **可配置抽取口径 `system_setting['knowledge_graph_extract']`**：默认值 + GET/PUT `/api/ops/knowledge/graph/config`（PUT 需 manage + 原因 + 审计）：`enabled=False`、`provider/model`、`prompt_template`、`max_entities=50`、`max_relations=100`、`min_confidence=0.0`、`entity_types`（知识点/章节/标准/概念/其他）、`relation_types`（包含知识点/前置知识/属于/考查/图示说明/引用/派生自/相关）、`auto_extract_note`；未知字段/非法枚举/范围返回 422 `KG_CONFIG_INVALID`，保存记录 actor/reason/time。
3. **实体模块 `knowledge_graph.py`**：
   - 归一化键 `normalize_canonical_key`（小写、去空白与中英文标点、最长 200）；同场景同实体类型同归一化键重复 409 `KG_ENTITY_DUPLICATE`（details 返回既有 `entity_id`），不同实体类型允许同名；
   - 统一资产衔接：知识点实体登记 `knowledge_asset(asset_type=knowledge_point)`，其余登记 `graph_entity`，`source_ref_type=kg_entity`、`source_ref_id=实体ID`、资产 ID 与实体 ID 一致（WP15 试题 `knowledge_point_ids` 可直接引用）；同时写 `knowledge_asset_source`；状态/审核状态镜像同步到 `knowledge_asset`（merged → asset archived）；
   - CRUD：创建（可带 evidence 数组）、列表（关键词/类型/状态/审核/来源/人工锁定/合并目标/仅已发布/分页 + relation_count）、详情（evidence/reviews/relations 双向关系 + other_entity/merged_from）、编辑（仅非归档/非合并；人工编辑未显式指定时自动 `manual_locked=true`，版本+1，写 `knowledge_asset_review` action=edit）；
   - 生命周期 `draft → pending_review → ready(approved) → published → archived`（+ `merged` 终态）：`submit_review/approve/reject/publish/archive`；发布需审核通过（409 `KG_REVIEW_REQUIRED`）、非法状态 409 `KG_INVALID_STATE`、每次动作写 `knowledge_asset_review`（`kg_entity_review`，ref_id=实体 ID）并镜像资产。
4. **关系模块**：`knowledge_graph.py` 关系字段/校验（起点≠终点、同场景、端点非归档/合并 422 `KG_ENTITY_UNAVAILABLE`、关系类型读配置枚举支持中文 label 归一）→ 重复边 409 `KG_RELATION_DUPLICATE`；创建（可带 evidence 数组）、列表（类型/状态/审核/来源/锁定/实体/仅已发布/分页 + 端点摘要/evidence_count）、详情（端点摘要/evidence/reviews）、编辑（自动人工锁定、重复边校验、写 `kg_relation_review` edit 记录）、生命周期（与实体一致，`kg_relation_review`，review `asset_id/ref_id` 使用关系 ID）。
5. **证据模块**：`POST .../graph/evidence` 追加来源证据（必须归到实体或关系，校验归属存在；字段支持来源资产/类型/版本/页码/章节/locator/bbox/原文/抽取器/置信度/metadata）；实体详情/关系详情返回证据列表；证据只增不改；实体追加证据写 `knowledge_asset_review`（`kg_evidence_review`，action=evidence_add）。
6. **实体合并/拆分**：
   - 合并 `POST .../graph/merge`（target_entity_id + source_entity_ids 非空、不可含目标；目标/源不可为已合并/归档 409 `KG_ENTITY_IMMUTABLE`）：别名并入目标、源关系迁移（自环或与既有非归档边重复的关系归档并在 metadata 记录 merged_from/merged_into_relation）、WP15 试题 `knowledge_point_ids` 引用替换为目标 ID、`knowledge_asset_relation(tests_knowledge_point)` 目标资产替换（重复则去重删除旧关系）、源实体 `status=merged` + `merged_into` + `manual_locked=1` + 资产 archived、目标 `manual_locked=1` 版本+1；双方写 `knowledge_asset_review` action=merge，返回目标详情 + `merge_summary` 统计；
   - 拆分 `POST .../graph/split`（entity_id/source_entity_id + name + 可选类型/属性/别名/relation_ids）：新建草稿实体（人工锁定），按 relation_ids 将源实体关联关系改挂新实体（校验归属与重复边），源实体人工锁定，双方写 action=split 审核记录；返回新实体/源实体详情与 migrated_relation_ids。
7. **图谱查询/邻域**：
   - `GET .../graph/query`（关键词/实体类型/关系类型/状态/来源/only_published/limit）返回实体与关系；
   - `GET .../graph/neighborhood/{entity_id}`（depth 1-4 应用层按层 BFS，兼容 PG/SQLite，不引入图数据库；支持 relation_types 过滤、only_published 过滤：仅 published 实体与关系，未发布起点在 only_published 下返回空；返回 nodes/edges/node_count/edge_count）。
8. **Agent 辅助抽取（复用 `background_job`）**：
   - `background_jobs.py` `JOB_TYPES` 增加 `knowledge_graph_extract` 并在 `default_handlers` 注册 `knowledge_graph.HANDLERS`；
   - `POST .../graph/extract`：未启用 409 `KG_EXTRACT_DISABLED`；启用但未配置 provider/model 501 `KG_EXTRACT_NOT_CONFIGURED`（不创建任务/实体，不伪造）；已配置则按 `idempotency_key`（默认随机）入队 `biz_key=graph-extract:{scene}:{key}`（幂等返回同一任务），返回 job_id/provider/model/status；`GET .../graph/extracts` 查询场景抽取任务（状态/尝试次数/最近错误/指令/来源资产/限制参数）；
   - 抽取适配器通过 `register_graph_extractor(provider, fn)` 注入（测试使用受控替身）；`process_graph_extract` 读取候选实体/关系，按 `max_entities/max_relations/min_confidence` 过滤，实体/关系统一以 `source_kind=ai_extracted`、`status=draft`、`manual_locked=false` 写入并追加证据（extractor=provider/model，来源资产/页码/locator/原文）；重复关系跳过；既有实体不覆盖人工锁定/已发布内容（仅未锁定且为 ai_extracted 草稿可补充别名/属性）；未注册适配器抛出 `graph_extract_not_integrated:{provider}`，任务记录明确失败原因且不创建任何数据；抽取器异常交由统一任务重试/死信。
9. **运营端 API `ops_graph.py`（挂载 `bff.py`）**：`GET/PUT /api/ops/knowledge/graph/config`；场景下 `/graph/entities`（GET/POST）、`/graph/entities/{id}`（GET/PATCH）、`/graph/entities/{id}/actions`、`/graph/relations`（GET/POST）、`/graph/relations/{id}`（GET/PATCH）、`/graph/relations/{id}/actions`、`/graph/evidence`、`/graph/merge`、`/graph/split`、`/graph/query`、`/graph/neighborhood/{id}`、`/graph/extract`（POST）、`/graph/extracts`（GET）；复用 `ops.knowledge.read/manage`（未新增权限/未改角色矩阵）、tenant+scene 隔离（跨场景 404/空）、写操作审计、配置/actions/merge/split 要求 `X-Ops-Reason`，publish/archive/merge/split 额外一次性 reauth；`ops_center.py` 补充 `knowledge.graph.*` 审计动作与 `kg_entity/kg_relation/kg_evidence/knowledge_graph_config` 目标类型标签。
10. **运营端前端（products/cangqing-ops）**：
    - 新增 `src/pages/knowledge/SceneGraph.tsx`：真实统计卡（实体/已发布实体/关系/已发布关系）、筛选栏（关键词/实体类型/状态/来源/人工锁定 + 刷新/新建实体/新建关系/发起抽取/图谱配置）、左侧 SVG 关系图可视化（按筛选加载子图、选中实体邻域 depth 1-3、仅已发布开关、节点状态着色与图例、点击节点查看详情）、右侧「实体/关系/抽取任务」三页签；
    - 实体：列表表格/分页/详情 Drawer（属性/别名/合并来源/关联关系/来源证据/审核记录/编辑/合并/拆分/追加证据/审核发布归档 SensitiveAction）；合并/拆分弹窗（原因必填，reauth 由前端自动补齐）；新建/编辑实体弹窗（名称/类型/归一化键/别名/置信度/人工锁定/属性 JSON）；
    - 关系：筛选（类型/状态/关联实体）、新建/编辑关系弹窗（起点/终点/类型/置信度/属性/可选证据字段）、详情 Drawer（端点/属性/证据/审核/流转动作/追加证据）；
    - 抽取：抽取配置弹窗（启停/供应商/模型/提示词/上限/最低置信度/实体类型与关系类型枚举编辑器/提示文案/原因）、发起抽取弹窗（说明/来源资产/幂等键/上限 + 未配置提示）、抽取任务记录表（状态/尝试次数/最近错误）；全部真实 API、CSS 变量、单一字体、无 mock/写死业务数据、空状态与未配置提示；
    - `KnowledgeSceneDetailPage.tsx` 新增「知识图谱」页签；`routes.tsx` 新增 `/knowledge/:sceneId/graph`；`api/knowledge.ts` 新增 WP16 类型/API 封装；`styles/layout.css` 新增 SVG 关系图/节点状态/图例 CSS 变量样式。

### 2. 本阶段涉及文件

- 迁移：`migrations/089_o5_kg_graph.sql`、`migrations/sqlite/089_o5_kg_graph.sql`（新）
- 后端：`knowledge_graph.py`（新）、`ops_graph.py`（新）、`bff.py`、`ops_center.py`、`background_jobs.py`、`runtime/storage/db.py`
- 前端：`products/cangqing-ops/src/pages/knowledge/SceneGraph.tsx`（新）、`KnowledgeSceneDetailPage.tsx`、`src/api/knowledge.ts`、`src/router/routes.tsx`、`src/styles/layout.css`
- 测试：`tests/test_o5_wp16.py`（新，4 项）；`tests/test_o5_wp15.py`、`test_o5_wp14.py`、`test_o5_wp13.py`、`test_o5_wp12.py`、`test_o5_knowledge.py` 迁移版本断言 088→089（`test_o5_wp15.py` 迁移计数 88→89）

### 3. 测试/构建证据（本阶段实测）

| 检查 | 结果 |
|---|---|
| WP16 专项测试 | `.venv` Python：`pytest tests/test_o5_wp16.py -q` → **4 passed in 9.17s**（覆盖迁移 089/配置默认与校验/实体与关系 CRUD 归一化去重与场景隔离/证据只增/人工锁定/审核发布归档与资产镜像/合并含重复关系去重与 WP15 试题知识点迁移/拆分与关系迁移/邻域查询与仅已发布过滤/抽取未开启 409、未配置 501、未接入 not_integrated 不伪造、受控替身抽取与人工锁定/已发布不被覆盖/API 权限 reason reauth 审计） |
| O5 + ops 回归（10 文件） | `.venv` Python：`pytest tests/test_o5_wp16.py tests/test_o5_wp15.py tests/test_o5_wp14.py tests/test_o5_wp13.py tests/test_o5_wp12.py tests/test_o5_wp11.py tests/test_o5_knowledge.py tests/test_o5_upgrade.py tests/test_ops_auth.py tests/test_ops_center.py -q` → **57 passed in 187.26s** |
| 运营端类型检查 | `pnpm exec tsc --noEmit` → **EXIT=0** |
| 运营端构建 | `pnpm build`（tsc --noEmit && vite build）→ **成功（built in 4m59s，EXIT=0）**；仅既有产物 chunk >500kB 提醒与品牌 svg 未解析提示 |
| 迁移双份一致性 | `migrations/` 与 `migrations/sqlite/` 均含 089，文件数齐平（89/89） |

### 4. 关键决策与已知限制

1. **不引入图数据库**：首期按用户口径使用 PG/SQLite 关系表（`kg_entity`/`kg_relation`/`kg_evidence`），邻域查询在应用层按层 BFS，兼容双库；不新增微服务/任务系统。
2. **主键与统一资产**：实体 ID 即统一资产 ID（知识点实体 asset_type=knowledge_point，其余 graph_entity），便于 WP15 试题 `knowledge_point_ids` 与 `knowledge_asset_relation(tests_knowledge_point)` 直接引用；关系不单独登记统一资产，审核记录以关系 ID 作为 `asset_id/ref_id`、`asset_type=kg_relation`、`review_type=kg_relation_review`。
3. **状态映射**：实体/关系状态采用与 WP13–WP15 一致的 `draft → pending_review → ready(approved) → published → archived`（实体额外 `merged` 终态），未采用规划中 `active` 命名；对外可用性以 `published` 为准（`only_published` 过滤）；`merged` 实体统一资产镜像为 `archived`。
4. **人工锁定保护**：人工编辑实体/关系默认自动 `manual_locked=true`（可显式传 false 解除）；自动抽取仅可补充未锁定且来源为 ai_extracted 的草稿实体别名/属性，绝不覆盖人工锁定、已发布、人工来源或非草稿内容；已合并/已归档实体不可编辑/作为端点。
5. **合并取舍**：合并保留源实体记录与证据（可追溯），源实体标记 `merged`/`merged_into`；关系按非归档唯一约束迁移并归档重复边；WP15 试题 `knowledge_point_ids` 与 `tests_knowledge_point` 统一资产关系同步替换并去重；源实体历史证据不迁移到目标（通过 merged_from 与源实体详情追溯）。
6. **抽取能力边界**：未内置真实外部 LLM 抽取供应商适配器（不修改 Core、不伪造抽取结果）；配置开启且填 provider/model 但未 `register_graph_extractor` 时任务失败并记录 `graph_extract_not_integrated:{provider}`；测试用受控替身验证候选写入/证据/阈值/人工锁定保护；后续接入真实供应商时在适配器层扩展并复用同一任务类型。
7. **已知未完成/限制**：真实模型抽取适配器未接入（需用户明确供应商/模型与权限/成本策略后接入）；未实现图谱可视化拖拽布局/编辑（当前为只读 SVG 邻域图 + 表单 CRUD）；未做图谱全文/向量检索（当前关系型筛选 + 邻域/关键词，Agent 统一 `kg.query` 由 WP17 承接）；证据不支持更新/删除（设计为只增）；PG 089 迁移实跑未做（SQLite 自动化 + 双份 SQL 齐平，上线门禁前 WP18/独立 PG 验收必须复测）；浏览器人工点验未执行；WP12–WP15 遗留（资产分页 UI、metadata JSON 编辑、目录拖拽、标准列表 100 条、质检手动刷新、图片缩略图/向量检索、PDF 图片提取、外部 AI 图片描述分类、复杂试卷自动抽题、试题统一检索、版权口径 P-03）仍在。
8. **与并行修改关系**：仅修改/新增 O5 相关文件；未提交其他并行工作区文件；未 commit/push/reset/clean；未改 `packages/core` 与 `contracts/openapi/core.yaml`；未新建微服务/任务系统/图数据库；未提交 `.runtime`/模型权重。

### 5. 下一阶段（WP17 统一智能体资产调用）实现前提

- WP16 已提供 `kg_entity/kg_relation/kg_evidence`、审核发布/合并拆分/人工锁定、邻域查询与 `only_published` 过滤，可作为 WP17 统一资产检索/读取的图谱来源；WP17 需复用现有 `kb.search/kb.read` 与 `search_for_agent/read_agent_chunks`，扩展图片/试题/图谱/标准检索并统一权限/发布/可用性/来源结构。
- WP17 建议开始前确认：统一工具命名与契约（`asset.search(kind=...)` 或分类工具）、授权范围（场景/知识库/Agent/资产类型/标准包/图片/试卷）、带图 Word/PDF 导出引擎与模板、调用监控/成本埋点口径。
- 继续遵守：迁移 090 顺延 PG+SQLite 双份并更新 `CURRENT_VERSION/TABLES`；不修改 Core/契约；不新建任务系统/图数据库；不自动 commit/push；每阶段更新 `mem.md` 与 `memory.md`。

### 6. 限制补齐与验收/阻塞判断（2026-12-30）

**验收结论：WP16 代码层与自动化验收通过，可进入 WP17 统一智能体资产调用开发。**

- 对照 WP16 约定范围：可人工管理实体/关系/知识点与来源证据（已实现）；自动抽取结果仅作为候选并留审核记录，人工锁定后重跑不覆盖（已实现，测试用受控替身验证）；支持合并/拆分/审核发布/归档（已实现）；Agent 可通过封装查询图谱（当前提供运营端 `graph/query` 与 `neighborhood`；Agent 工具契约/权限接入由 WP17 承接）；PG/SQLite 迁移双份齐平（已实现）；运营端可视化与审核流可用（已实现 SVG 关系图/实体与关系详情/证据/审核/合并拆分/配置/抽取任务；构建通过）。

**未完成项与限制分类：**

| 事项 | 是否阻塞 WP17 | 说明/计划 |
|---|---|---|
| 真实外部 LLM 抽取供应商适配器未接入 | 不阻塞 WP17 开发，但阻塞真实自动抽取上线 | 当前配置/任务/适配器注册接口已就绪，未注册适配器明确记录 not_integrated 不伪造；待用户确认供应商/模型后接入 |
| Agent 图谱查询工具（`kg.query` 等）与统一资产检索未接入 | 不阻塞 WP17 开发（即 WP17 工作内容） | WP16 已提供查询/邻域函数，WP17 统一工具/权限/来源结构并回归 `kb.search/kb.read` |
| 图谱可视化拖拽编辑/大规模布局未做 | 不阻塞 WP17 | 当前只读 SVG 邻域图 + 表单 CRUD 满足管理审核；大图布局与交互优化后续按需实施 |
| 证据不支持修正/删除 | 不阻塞 WP17 | 设计为只增；修正通过新增证据与审核记录留痕 |
| PG 089 迁移实跑未做 | 不阻塞 WP17 开发 | SQLite 自动化 + PG/SQLite SQL 双份齐平；上线门禁前（WP18/独立 PG 验收）必须复测 |
| 浏览器人工点验未执行 | 不阻塞 WP17 开发 | 用户验收执行项，可与 WP17 并行；未点验前不得宣称产品验收完成 |
| WP12–WP15 遗留（资产分页 UI、metadata JSON 编辑、目录拖拽、标准 100 条、质检手动刷新、图片缩略图/向量检索、PDF 图片提取、外部 AI 描述分类、复杂试卷自动抽题、试题统一检索、版权 P-03） | 不阻塞 WP17 | 既有遗留，后续统一优化，不影响 WP17 统一调用/导出数据模型建设 |

- **结论**：WP16 无工程阻塞项，可继续 WP17；WP17 需遵守迁移 090 顺延 PG+SQLite 双份、复用现有工具/检索/导出机制与不修改 Core/契约约束。真实抽取适配器、统一检索与组合导出作为后续阶段/待确认项跟踪，不阻塞开发但不得伪造或省略。

---

## WP17 — 统一智能体资产调用（2026-12-30）

### 1. 本阶段实际实现清单

1. **迁移 090（PG + SQLite 双份）**：`migrations/090_o5_asset_call_log.sql` 与 `migrations/sqlite/090_o5_asset_call_log.sql` 新增 `knowledge_asset_call_log`（`scene_id/employee_id/user_id/session_id/tool/action/kind/asset_id/query/status/error_code/hit_count/denied_count/duration_ms/sources/created_at` + tenant），索引 `(tenant, scene, created_at)` / `(tenant, employee_id, created_at)` / `(tenant, status, created_at)`；`db.py` `CURRENT_VERSION="090"`、`TABLES` 增加该表；PG/SQLite 各 90 个迁移文件齐平。
2. **统一资产调用核心 `knowledge_asset_hub.py`（新文件）**：
   - 授权模型：复用活动场景绑定 `knowledge_scene_agent_binding`（仅 active 绑定 + active 场景）；读取 `retrieval_profile.asset_auth`（`types` 默认 `["document"]`，可选 `image_ids/paper_ids/question_ids/standard_ids/document_ids/knowledge_point_ids` 白名单，`export_enabled` 默认 true；`normalize_asset_auth` 支持严格要求校验未知字段/非法类型/白名单长度）；支持 `asset_types` 兼容字段；未绑定返回 403 `ASSET_SCENE_NOT_BOUND`，类型未授权返回 403 `ASSET_PERMISSION_DENIED` 不隐式回退。
   - 统一检索 `search_assets`：`kind` 支持 `document/standard/image/question/exam_paper/knowledge_point/graph`；所有结果统一 `{kind,id,title,text,score,source:{asset_type,asset_id,scene_id,...},metadata}` 来源结构；仅返回 `published` 资产且按绑定场景与 ID 白名单过滤；文档复用 `search_for_agent`（需知识访问模式 scene/hybrid，legacy 明确 409 `ASSET_DOCUMENT_MODE_LEGACY` 禁止隐式回退）；标准额外校验已发布+生效时间+scope（`standard_visible`）；试题要求所属试卷已发布（独立试题除外）；知识点/图谱仅 published 实体；图片/试卷/试题/标准/图谱均关系型筛选+关键词（不使用未授权数据）。
   - 统一读取 `read_asset`：文档复用 `read_agent_chunks`（mode 校验/白名单）；图片/试题/试卷/标准/知识点（graph）按授权查找，分别返回 404 `ASSET_NOT_FOUND`（不存在/跨场景/不在授权范围）、403 `ASSET_NOT_PUBLISHED`（未发布）、403 `ASSET_PERMISSION_DENIED`（白名单外）、403 `ASSET_NOT_AVAILABLE`（标准未生效/scope 不匹配）；读取结果过滤未发布子项（试题/试卷图片、试卷草稿试题、图谱关系），不暴露对象存储 `blob_key`。
   - 调用监控：每次 search/read/export 写 `knowledge_asset_call_log`（成功/拒绝/错误、命中/拒绝计数、耗时 ms、查询与来源摘要；不记密钥/全文）；`list_call_logs` 支持场景/Agent/状态/工具/动作/类型筛选分页。
   - 组合导出 `export_document` / `build_export_docx`：按 `blocks`（`heading/paragraph/image/question/exam_paper/standard/knowledge_point/document_excerpt`）组合教材片段、标准、试题、试卷、知识点与图片；显式 `image` 块校验图片已发布+类型授权+白名单（未授权 403/未发布 403/不存在 404），从 KnowledgeStorage 读取真实字节并通过 python-docx 内嵌（`word/media`）；试题/试卷内配图逐张校验授权与发布，未授权/未发布图片跳过并写入 `skipped_images`/`warnings` 不嵌入；标准校验生效+scope，知识点关系仅已发布；Word 经项目工作区 `ChangeService.stage_write` 生成待审查变更（复用项目文件/版本/回收站机制，不直接覆盖正式文件），支持 `scene_id` 约束防跨场景导出；`format` 仅 `docx`，PDF 等其他格式明确 501 `ASSET_EXPORT_FORMAT_UNAVAILABLE`「暂未开通」；无项目上下文 422 `ASSET_EXPORT_PROJECT_REQUIRED`；导出返回 `path/size/sha256/change_set_id/embedded_images/skipped_images/warnings/sources`。
3. **智能体内置工具（`runtime/kernel/runner/builtin_tools.py`）**：新增 `asset.search`（query/kind/top_k）、`asset.read`（kind/asset_id/doc_id/file/start/count/max_chars）、`asset.export`（title/format/filename/blocks/project_id），按场景包白名单装配；调用 hub 并捕获 `O5Error` 返回结构化 `{error,message,details}`（不抛异常、不隐式回退）；导出自动使用会话项目/Session 上下文；`asset.search`/`asset.read` 加入只读工具集合 `READ_ONLY_TOOLS`（`runtime/kernel/graph/nodes.py`）；现有 `kb.search`/`kb.read` 行为未修改。
4. **运营端 API `ops_hub.py`（新文件，挂载 `bff.py`）**：
   - `GET /api/ops/knowledge/asset-hub/meta`（类型/白名单键/支持导出格式/PDF 暂未开通说明）；
   - `GET /api/ops/knowledge/scenes/{scene_id}/asset-calls`（调用监控筛选分页，read 权限，tenant+scene 隔离）；
   - `POST /api/ops/knowledge/scenes/{scene_id}/asset-export`（manage + `X-Ops-Reason` + 审计 `knowledge.asset.export`，传 `scene_id` 约束并返回待审查导出结果；PDF 501）；
   - `PUT /api/ops/knowledge/scenes/{scene_id}/agent-bindings/{binding_id}/asset-auth`（复用 `ops.knowledge.bind_agent` + `X-Ops-Reason` + 一次性 reauth + 审计 `knowledge.agent_binding.asset_auth.update`，严格校验 `asset_auth` 并合并写回 `retrieval_profile.asset_auth`；非 active 绑定 409）。
   - `ops_center.py` 补充 `knowledge.asset.export` 与 `knowledge.agent_binding.asset_auth.update` 审计动作标签。
5. **运营端前端（products/cangqing-ops）**：
   - `src/api/knowledge.ts` 新增 WP17 类型（`AssetAuthConfig/AssetHubMeta/AssetCallLog`）与真实 API（`getAssetHubMeta/listAssetCalls/updateBindingAssetAuth`）；
   - `KnowledgeSceneDetailPage.tsx` 场景「智能体关联」扩展：Agent 绑定表新增「资产授权（统一调用）」列（允许资产类型 tags、白名单项数、Word 导出开关、配置按钮）与资产授权配置 Modal（类型多选、文档/标准/图片/试卷/试题/知识点白名单、Word 组合导出开关、原因必填；reauth 由客户端自动补齐）；新增「统一资产调用监控」卡片展示真实调用日志（时间/Agent/工具动作/类型/成功·拒绝·错误/命中拒绝/耗时/查询，刷新与分页）；全部真实接口、CSS 变量、无 mock。
   - 现有运营端知识场景页签保持；`SceneGraph`/`SceneExams`/`SceneImages` 等不受影响。

### 2. 本阶段涉及文件

- 迁移：`migrations/090_o5_asset_call_log.sql`、`migrations/sqlite/090_o5_asset_call_log.sql`（新）
- 后端：`knowledge_asset_hub.py`（新）、`ops_hub.py`（新）、`runtime/kernel/runner/builtin_tools.py`、`runtime/kernel/graph/nodes.py`、`bff.py`、`ops_center.py`、`runtime/storage/db.py`
- 前端：`products/cangqing-ops/src/pages/knowledge/KnowledgeSceneDetailPage.tsx`、`src/api/knowledge.ts`
- 测试：`tests/test_o5_wp17.py`（新，3 项）；`tests/test_o5_wp16.py`、`test_o5_wp15.py`、`test_o5_wp14.py`、`test_o5_wp13.py`、`test_o5_wp12.py`、`test_o5_knowledge.py` 迁移版本断言 089→090（WP16/WP15 迁移计数 89→90）

### 3. 测试/构建证据（本阶段实测）

| 检查 | 结果 |
|---|---|
| WP17 专项测试 | `.venv` Python：`pytest tests/test_o5_wp17.py -q` → **3 passed in 37.38s**（覆盖迁移 090/统一检索各类型统一来源结构/仅已发布过滤/统一读取过滤子项且不暴露 blob_key/未绑定·未授权类型·白名单·未发布·跨场景拒绝/文档 legacy 不隐式回退/调用监控成功与拒绝记录/带图 Word 导出内嵌真实 media 与文本·草稿图片跳过告警·待审查变更登记·PDF 501·无项目 422·越权图片拒绝·内置工具 search/read/export/未授权结构化错误/运营 API 权限 reason reauth 审计与只读账号限制） |
| O5 + ops 回归（11 文件） | `.venv` Python：`pytest tests/test_o5_wp17.py tests/test_o5_wp16.py tests/test_o5_wp15.py tests/test_o5_wp14.py tests/test_o5_wp13.py tests/test_o5_wp12.py tests/test_o5_wp11.py tests/test_o5_knowledge.py tests/test_o5_upgrade.py tests/test_ops_auth.py tests/test_ops_center.py -q` → **60 passed in 219.99s** |
| 运营端类型检查 | `pnpm exec tsc --noEmit` → **EXIT=0** |
| 运营端构建 | `pnpm build`（tsc --noEmit && vite build）→ **成功（built in 4m33s，EXIT=0）**；仅既有产物 chunk >500kB 提醒与品牌 svg 未解析提示 |
| 迁移双份一致性 | `migrations/` 与 `migrations/sqlite/` 均含 090，文件数齐平（90/90） |

### 4. 关键决策与已知限制

1. **工具命名与契约口径**：采用统一工具 `asset.search` / `asset.read` / `asset.export`（`kind` 枚举区分 document/standard/image/question/exam_paper/knowledge_point/graph），而非拆分为 image.search/exam.search/kg.query/standard.search 多个工具；现有 `kb.search` / `kb.read` 保持不变并回归通过；文档统一入口复用既有 `search_for_agent`/`read_agent_chunks`，不复制检索实现。
2. **授权口径**：绑定 `retrieval_profile.asset_auth.types` 缺省仅 `document`（安全默认，避免存量绑定意外暴露图片/试题/图谱）；运营通过「配置资产授权」扩展类型与 ID 白名单；`types`/白名单均需严格校验（未知类型/字段 422）；统一调用只返回 `published` 资产，未发布/未授权/跨场景不返回且不隐式回退 legacy（文档模式 legacy 时明确 409 而非静默走旧库）。
3. **导出范围与格式**：当前仅 Word（docx）组合导出，PDF 明确 501「暂未开通」不伪造；Word 经 `ChangeService.stage_write` 仅生成项目工作区待审查变更（不直接覆盖正式文件，沿用接受/拒绝/版本/回收站机制）；导出要求项目上下文（会话项目或显式 project_id）；显式图片块未授权/未发布直接拒绝，试题/试卷自动配图逐张校验，未授权/未发布图片跳过并告警，不嵌入未授权图片。
4. **监控与隐私**：调用监控落 `knowledge_asset_call_log`（团队/运营可统计命中/拒绝/耗时/来源摘要），不记录密钥、blob_key 或完整资产正文；`sources` 仅保存来源摘要；读取结果不暴露对象存储 `blob_key`。
5. **已知未完成/限制**：PDF 导出未实现（明确 501）；组合导出未实现模板/字体嵌入细粒度配置（使用 python-docx 默认中文字体设置 Microsoft YaHei，版式较基础）；统一资产检索目前为关系型筛选+关键词/既有文档混合检索，未对图片/试题/图谱建立向量索引（按需后续评估，不混用 Embedding）；未接入真实外部抽取供应商（WP16 限制延续）；运营端未单独建设调用质量/效果评估页（WP18 统一整合）与导出预览 UI（当前仅监控与授权配置，导出由 Agent 工具/运营 API 调用）；PG 090 迁移实跑未做（SQLite 自动化 + 双份 SQL 齐平，上线门禁前 WP18/独立 PG 验收必须复测）；浏览器人工点验未执行；WP12–WP16 遗留（资产分页 UI、metadata JSON 编辑、目录拖拽、标准列表 100 条、质检手动刷新、图片缩略图/向量检索、PDF 图片提取、外部 AI 图片描述分类、复杂试卷自动抽题、真实图谱抽取适配器、图谱拖拽布局、版权 P-03）仍在。
6. **与并行修改关系**：仅修改/新增 O5/WP17 相关文件；未提交其他并行工作区文件；未 commit/push/reset/clean；未改 `packages/core` 与 `contracts/openapi/core.yaml`；未新建微服务/任务系统/图数据库；未提交 `.runtime`/模型权重。

### 5. 下一阶段（WP18 整体验收与产品化）实现前提

- WP17 已提供统一资产检索/读取/授权/调用监控与带图 Word 组合导出基础；WP18 需按 `docs/O5/audit/O5_分阶段实施计划.md` 完成整体验收、运营端人工点验清单、Web/小程序真实消费链路验证、性能/资源复测（真实教材/统一检索/导出）、PG 全链路迁移（含 085–090）与文档/状态收口。
- 继续遵守：不修改 Core/契约；不新建微服务/任务系统/图数据库；不自动 commit/push；每阶段更新 `mem.md` 与 `memory.md`。

### 6. 限制补齐与验收/阻塞判断（2026-12-30）

**验收结论：WP17 代码层与自动化验收通过，可进入 WP18 整体验收与产品化（或按用户安排收口）。**

- 对照 WP17 约定范围：Agent 经统一权限/可用性检查可真实调用文档+图片+试题+试卷+标准+知识点/图谱查询（已实现并由测试覆盖）；未授权/未发布/跨场景拒绝且不隐式回退（已实现）；所有结果带统一来源并可溯源（已实现）；可生成带真实内嵌图片的 Word 且经待审查变更落项目工作区（已实现，测试断言 docx media/文本）；PDF 按决策明确 501 暂未开通；调用有监控记录（已写入 `knowledge_asset_call_log` 并提供运营 API/前端监控）；现有 `kb.search/kb.read` 回归通过；运营端绑定资产授权扩展视图与监控卡片可用；迁移 090 双份齐平；`test_o5_wp17.py` 3 passed、O5+ops 回归 11 文件 60 passed、`tsc --noEmit` 0、`pnpm build` 成功；未改 Core/契约。

**未完成项与限制分类：**

| 事项 | 是否阻塞 WP18 收口 | 说明/计划 |
|---|---|---|
| PDF 导出未实现（明确 501） | 不阻塞代码收口，阻塞 PDF 交付形态验收定稿 | 当前仅支持 docx；如产品确认需要 PDF，需评审导出引擎/字体/版式与性能后再实现 |
| 真实外部 LLM 抽取适配器未接入（WP16 遗留） | 不阻塞 WP18 代码层收口，阻塞真实自动抽取上线 | 适配器接口/任务已就绪，未接入不伪造；待用户确认供应商/模型 |
| 统一资产检索未建图片/试题/图谱向量索引 | 不阻塞 WP18 基础收口 | 当前关系型筛选+关键词+文档既有混合检索；按真实性能/质量评估决定是否引入，不混用 Embedding |
| 运营端调用质量/效果评估页与导出预览 UI 未做 | 不阻塞 WP18 代码层收口 | 监控数据/API 已具备，WP18 按验收清单整合呈现 |
| PG 085–090 迁移/全链路实跑未做 | **上线门禁前必须补齐** | SQLite 自动化 + PG/SQLite SQL 双份齐平；WP18/独立 PG 验收必须复测 085–090 与 PG 全链路 |
| 浏览器/三端人工点验未执行 | **产品验收前必须补齐** | 需按运营端/Web/小程序逐项点验并记录，未点验前不得宣称产品验收完成 |
| WP12–WP16 遗留 | 不阻塞 WP17 收口 | 既有遗留项延续跟踪，按 WP18 验收清单统一评估优先级 |

- **结论**：WP17 无工程阻塞项，可进入 WP18 整体验收与产品化收口；最终上线门禁仍需补齐 PG 全链路实跑、浏览器/三端人工点验与 PDF/真实抽取等产品待确认项。不得将未实现能力描述为已实现或伪造成功。

---

## WP18（专项）— 运营端调用质量评估与导出预览（2026-12-30）

> 本轮按用户明确要求实现 WP18 的「运营端调用质量评估与导出预览」部分；WP18 整体验收/产品化（PG 085–090 实跑、三端人工点验、真实教材性能复测、PDF/真实抽取等）仍需后续补齐，不宣称 WP18 全部完成。

### 1. 本阶段实际实现清单

1. **迁移**：本专项无新增迁移，`CURRENT_VERSION="090"` 维持；评估配置落既有 `system_setting['knowledge_asset_eval_config']`，调用质量聚合复用 WP17 `knowledge_asset_call_log`。
2. **评估配置与调用质量（`knowledge_asset_hub.py`）**：
   - `DEFAULT_EVAL_CONFIG`：`window_days=7`、`min_calls_for_eval=5`、`denial_rate_warning=0.2`、`error_rate_warning=0.05`、`avg_duration_warning_ms=2000`、`p95_duration_warning_ms=5000`、`note`（明确不伪造评分/结论）；`get_eval_config` / `save_eval_config` 校验未知字段、范围（窗口 1–90、样本数≥1、比率 0–1、耗时 1–600000ms），记录 actor/reason/time。
   - `get_call_quality(db, tenant, scene_id, days?, employee_id?, kind?, tool?, action?)`：按时间窗口（默认读配置，可覆盖 1–90 天）聚合真实调用日志：`totals`（calls/ok/denied/error/hit_count/denied_count/success_rate/denial_rate/error_rate/avg_duration_ms/p50/p95/max）、`by_kind`、`by_tool`（含 tool/action 拆分）、`by_employee`（Top 50）、`trend`（按日）、`denial_reasons`（拒绝/错误码分布）、`evaluation`：`empty`（无数据）/`insufficient_data`（调用数低于最少样本，返回 `insufficient_samples` 原因）/`healthy`/`attention`（按配置阈值判定拒绝率、错误率、平均耗时、P95 耗时并返回原因、value、threshold）；返回窗口与阈值快照，不输出伪造评分。
3. **导出预览（`knowledge_asset_hub.py`）**：
   - `build_export_docx` 扩展返回 `preview_blocks` 结构化预览块：`heading`（level/text）、`paragraph`、`image`（image_id/asset_id/title/caption/width_inches/mime_type/sha256/size）、`question`（题号/题型/题干/选项/答案解析/是否含答案解析/配图逐张 embedded 状态与跳过原因）、`exam_paper`（标题/元信息/已发布题目预览）、`standard`（标题/摘要/版本/类型/生效期）、`knowledge_point`（名称/属性/已发布关系行）、`document_excerpt`（标题/摘录正文/引用来源/来源对象）；图片仍从 KnowledgeStorage 真实读取并校验授权+发布，未发布/未授权配图跳过并告警，显式图片块越权/未发布拒绝。
   - 新增 `preview_export(db, tenant, employee_id, payload, scene_id?, user_id?, tool)`：真实生成 docx 字节（返回 `size/sha256`）与结构化预览，不写项目文件、不需要 project_id；要求活动绑定与 `export_enabled`；`format` 仅 docx，PDF 等其他格式明确 501 `ASSET_EXPORT_FORMAT_UNAVAILABLE`；支持 `scene_id` 约束防跨场景；记录调用监控 action=`export_preview`、kind=`export_preview`（成功/拒绝/错误、耗时、来源摘要）；返回 `preview_blocks/embedded_images/skipped_images/warnings/sources/pdf_status/pdf_note`。
4. **运营端 API（`ops_hub.py`）**：
   - `GET /api/ops/knowledge/asset-hub/eval-config`（read）；
   - `PUT /api/ops/knowledge/asset-hub/eval-config`（manage + 原因 + 审计 `knowledge.asset.eval_config.update`，目标类型 `knowledge_asset_eval_config`）；
   - `GET /api/ops/knowledge/scenes/{scene_id}/asset-calls/quality`（read，支持 days/employee_id/kind/tool/action 筛选，tenant+scene 隔离，场景不存在 404）；
   - `POST /api/ops/knowledge/scenes/{scene_id}/asset-export/preview`（read + 审计 `knowledge.asset.export_preview`，`employee_id` 必填，scene 约束，PDF 501）；
   - `ops_center.py` 补充 `knowledge.asset.eval_config.update`、`knowledge.asset.export_preview` 审计动作标签与 `knowledge_asset_eval_config` 目标类型标签。
5. **运营端前端（products/cangqing-ops）**：
   - 新增 `src/pages/knowledge/SceneAssetQuality.tsx`，在场景「智能体关联」中替换 WP17 简单监控卡片：
     - **调用质量评估页签**：时间窗口（默认/7/14/30/90 天）、Agent、资产类型筛选 + 刷新 + 评估阈值配置弹窗；评估状态 Alert（空/样本不足/健康/需关注及原因）；8 个指标卡（调用总数/成功率/拒绝率/错误率/平均耗时/P95/命中/拒绝次数）；SVG 每日趋势堆叠柱状图（成功/拒绝/错误，CSS 变量着色）与拒绝/错误原因分布；按资产类型表格（含成功率 Progress）、Agent 调用排行、按工具/动作表格；最近调用明细表（刷新/分页）。
     - **导出预览页签**：文档设置（执行 Agent 下拉自当前绑定、标题、可选项目路径）；内容块编排（8 种块类型：标题/段落/图片/试题/试卷/标准/知识点/教材摘录，逐块表单输入与开关：是否含答案/解析/配图、图片图注/英寸宽、教材关键词/限定文档/条数；支持添加/移除）；「生成 Word 预览」调用真实预览 API；预览弹窗渲染文档内容（标题/段落/真实图片通过授权图片内容地址加载/试题选项答案解析与配图嵌入或跳过标记/试卷题目/标准/知识点/教材摘录+引用），展示标题/路径/大小/内嵌图片数/PDF 暂未开通说明、警告与跳过图片标签、来源清单表；可选「导出到项目」区填写 project_id 与原因调用真实导出 API，展示待审查变更集结果（接受后成为正式文件，可版本回退/回收站）。
   - `src/api/knowledge.ts` 新增 WP18 类型与 API（`getAssetEvalConfig/putAssetEvalConfig/getAssetCallQuality/previewAssetExport/exportAssets`）；
   - `src/styles/layout.css` 新增质量评估趋势图/预览文档/试题预览/图片/来源卡片等 CSS 变量样式（单一字体，无硬编码业务数据/mock）；
   - `KnowledgeSceneDetailPage.tsx` 接入 `SceneAssetQuality`，保留原有 Agent 绑定资产授权配置 Modal。

### 2. 本阶段涉及文件

- 后端：`knowledge_asset_hub.py`、`ops_hub.py`、`ops_center.py`
- 前端：`products/cangqing-ops/src/pages/knowledge/SceneAssetQuality.tsx`（新）、`KnowledgeSceneDetailPage.tsx`、`src/api/knowledge.ts`、`src/styles/layout.css`
- 测试：`tests/test_o5_wp18.py`（新，3 项）
- 无新增迁移（迁移保持 090 双份齐平）

### 3. 测试/构建证据（本阶段实测）

| 检查 | 结果 |
|---|---|
| WP18 专项测试 | `.venv` Python：`pytest tests/test_o5_wp18.py -q` → **3 passed in 28.75s**（覆盖无新迁移维持 090；评估配置默认/校验/保存与 meta；空数据状态；真实调用日志聚合 totals/by_kind/by_tool/by_employee/trend/denial_reasons/窗口过滤/维度筛选；阈值评估 attention/healthy/insufficient_data；预览块结构与图片元数据、试题答案解析与草稿配图跳过告警、PDF 501、无内容块 422、越权图片 403、跨场景绑定 403、监控 export_preview 记录；运营 API 权限/原因/审计/只读账号限制/场景隔离） |
| O5 + ops 回归（12 文件） | `.venv` Python：`pytest tests/test_o5_wp18.py tests/test_o5_wp17.py tests/test_o5_wp16.py tests/test_o5_wp15.py tests/test_o5_wp14.py tests/test_o5_wp13.py tests/test_o5_wp12.py tests/test_o5_wp11.py tests/test_o5_knowledge.py tests/test_o5_upgrade.py tests/test_ops_auth.py tests/test_ops_center.py -q` → **63 passed in 247.17s** |
| 运营端类型检查 | `pnpm exec tsc --noEmit` → **EXIT=0** |
| 运营端构建 | `pnpm build`（tsc --noEmit && vite build）→ **成功（built in 5m6s，EXIT=0）**；仅既有产物 chunk >500kB 提醒与品牌 svg 未解析提示 |
| 迁移双份一致性 | 无新增迁移，`migrations/` 与 `migrations/sqlite/` 仍各 90 份齐平 |

### 4. 关键决策与已知限制

1. **无新表/无新迁移**：评估阈值存 `system_setting['knowledge_asset_eval_config']`，质量聚合直接按租户/场景读取 `knowledge_asset_call_log`，避免为统计再建重复表；不引入新服务/图数据库/任务系统。
2. **真实数据口径**：调用质量所有指标/趋势/评估原因均基于真实调用日志计算；空窗口返回 `empty`、样本数低于 `min_calls_for_eval` 返回 `insufficient_data` 并说明原因，不输出伪造评分/结论；阈值可配置且保存审计。
3. **导出预览口径**：预览与正式导出共用 `build_export_docx` 渲染与权限/发布校验，保证所见即所得；预览只在内存生成 docx（返回 size/sha256）与结构化预览块，不要求 project_id、不写项目文件；直接导出仍需 project_id（当前预览弹窗手工输入，未做项目选择器）并生成待审查变更；PDF 继续明确 501 暂未开通。
4. **权限口径**：评估配置 GET/质量查询/预览使用 `ops.knowledge.read`，配置 PUT 使用 `ops.knowledge.manage` + 原因 + 审计；预览/导出沿用执行 Agent 当前绑定与 `asset_auth`（含 `export_enabled`、类型与 ID 白名单）以及 `scene_id` 约束，不绕过资产授权；只读运营账号可查看质量与预览、不可改阈值或导出到项目。
5. **已知限制/未完成**：① 本专项不含全局跨场景质量大盘（当前按场景）；② 质量查询单场景窗口最多读取 50000 条日志在应用层计算分位，未做预聚合/历史归档表；③ 导出预览前端的项目选择器未实现（需手工填 project_id/原因）；④ PDF 导出/预览未实现（501）；⑤ 统一检索未建图片/试题/图谱向量索引、真实外部 LLM 抽取适配器未接入（WP16/17 遗留延续）；⑥ PG 085–090 全链路实跑、浏览器/三端人工点验、真实教材性能复测与 WP18 整体验收仍未完成；⑦ WP12–WP16 遗留项仍在。
6. **并行修改说明**：本阶段仅改/新增 O5/WP18 相关文件；运营端构建期间发现无关 `pages/billing/*` 与 `RouterView.tsx` 正被并行修改导致中途构建失败，未触碰这些无关文件；在并行状态稳定后 `tsc --noEmit` 与 `pnpm build` 通过。未 commit/push/reset/clean，未改 `packages/core` 与 `contracts/openapi/core.yaml`，未提交 `.runtime`/模型权重。

### 5. WP18 整体收口前置条件

- 后续 WP18 整体验收需补齐：PG 全链路（含 085–090）实跑与双库一致性、运营端/Web/小程序浏览器与真机人工点验记录、真实教材与统一导出性能/资源复测、评估阈值与预览/导出体验确认（项目选择器、PDF 是否立项、真实抽取适配器接入需用户确认）。
- 继续遵守：迁移顺延 PG+SQLite 双份、不修改 Core/契约、不新建微服务/任务系统/图数据库、不自动 commit/push；每阶段更新 `mem.md` 与 `memory.md`。

### 6. 验收/阻塞判断（2026-12-30）

**结论：WP18「运营端调用质量评估与导出预览」专项代码层与自动化验收通过；WP18 整体收口仍待上述 PG/人工点验/性能与产品确认项补齐，不宣称 WP18 全部完成。**

- 已验证：调用质量指标与阈值评估基于真实日志（测试覆盖空/样本不足/健康/需关注与阈值调整）；导出预览返回结构化内容与真实图片元数据、试题解析与未发布配图跳过告警、PDF 501、越权/跨场景拒绝；预览/评估 API 权限、原因、审计与只读限制；运营端质量评估与预览页签真实 API 接入、CSS 变量、无 mock；`test_o5_wp18.py` 3 passed、12 文件回归 63 passed、`tsc --noEmit` EXIT=0、`pnpm build` 成功；无新增迁移版本保持 090；未改 Core/契约。

---

## O5 补充 — RapidOCR 正式引入与默认策略对齐（2026-12-30）

> 基于用户确认的最终选型（RapidOCR ONNXRuntime CPU 唯一 OCR 引擎）与两个真实示例文件实测，完成 OCR 集成收口与默认策略对齐；不新增迁移（当前 `CURRENT_VERSION=091` 来自并行退款流程迁移）。

### 1. 实际改动清单

1. **依赖正式纳入主依赖**：`products/cangqing/service/pyproject.toml` 将 `rapidocr-onnxruntime>=1.2.3`、`pypdfium2>=4` 纳入 `[project].dependencies`（保留原 `knowledge-ocr` extra 兼容），确保部署默认具备 RapidOCR CPU + PDF 页面渲染能力；模型随包/部署目录离线可用，不入库。
2. **解析配置化补全（`runtime/kernel/knowledge/parsing/settings.py`）**：
   - 默认值对齐实际样本与资源约束：`ocr_images_enabled=False`（DOCX 内嵌图片 OCR 默认关闭，避免 2482 张图无效 OCR）、`ocr_page_min_chars=30`（PDF 文本层字符数低于该值才按低文本/扫描页触发 OCR）、`ocr_dpi=160`、`ocr_max_image_side=2000`；
   - 环境变量覆盖：`CQ_KB_PDF_NATIVE_MIN_CHARS`（低文本阈值）、`CQ_KB_OCR_DPI`、`CQ_KB_OCR_MAX_IMAGE_SIDE`、`CQ_KB_OCR_IMAGES` 等，仍遵循默认 < DB(`system_setting['knowledge_parsing']`) < 环境变量。
3. **OCR 引擎实现对齐（`parsing/ocr.py` / `parsing/engine.py`）**：
   - `ocr_dpi()`/`ocr_max_image_side()` 读取解析配置（DB+env），`ocr_status()` 增加 `max_image_side`；
   - `_ocr_local` 识别前按 `ocr_max_image_side` 等比缩放输入图（PIL LANCZOS），控制内存峰值与耗时；
   - `pdf_native_min_chars()` 读取 `ocr_page_min_chars` 配置；`ocr_images_enabled` 与 DOCX 图片 OCR 默认改为 `False`；
   - PDF 仍为「文本层优先，仅低文本/扫描页触发 RapidOCR」，整本 OCR 需显式 `CQ_KB_PDF_ENGINE=ocr`；OCR 失败页保留原生少量文本回退并告警，不伪造文本。
4. **运营端 API/前端配置暴露**：
   - `ops_knowledge.py` `_embedding_runtime_payload` 的 `parser.ocr_images_enabled` 默认 False，配置返回包含新字段，PUT 允许保存 `ocr_page_min_chars/ocr_dpi/ocr_max_image_side`；
   - 运营端 `api/knowledge.ts` 类型与 `KnowledgeSceneDetailPage.tsx` 场景设置表单新增三项配置与说明文案（OCR 默认 RapidOCR CPU、低文本/扫描页按需触发、Word 内嵌图片 OCR 默认关闭），更新 `启用 Word 内嵌图片 OCR` 标签提示。
5. **测试**：新增 `tests/test_o5_ocr_rapidocr.py`（4 项：配置默认值/环境变量/状态；OCR 开关与最长边缩放；PDF 仅低文本页触发 OCR、原生页不触发；DOCX 图片默认不 OCR、显式开启后 OCR 写入 figure）；更新 `test_o5_wp11.py`（默认 OCR 配置/接口断言）、`test_o5_upgrade.py`（DOCX 图片 OCR 用例显式开启，验证默认关闭变更）；O5 既有测试迁移版本断言随并行迁移同步至 091（PG/SQLite 各 91 份齐平）。

### 2. 真实示例文件实测（当前实现）

| 样本 | 实测结果 |
|---|---|
| **沪科版 PDF（548 页，21,110,788 字节）** | `parse_structured`（auto）耗时 **38.7s**；`parser=pypdf+rapidocr`；总块 1574，字符 262,485；`scanned_page_count=4`、`ocr_pages=4`、`ocr_succeeded_pages=4`（第 1/318/319/548 低文本页全部 OCR 成功，产出 11 个 OCR 块，封面识别到“义务教育教科书 物理 八年级 全一册”等，ISBN 有误识为 `15BN`）；warnings 为空；OCR 状态 `rapidocr_onnxruntime`、可用、DPI 160、max_image_side 2000。pypdf 输出若干坏指针/XForm 告警但解析成功。 |
| **北师大版 DOCX（22,596,903 字节）** | `parse_structured` 默认配置耗时 **6.29s**；`parser=python-docx`；总块 8642（heading 241、figure 2482、paragraph 5417、caption 421、table 81）；图片资产保存 2482 张/18,146,425 字节；字符 294,588；warnings 为空；默认 `ocr_images_enabled=False`，图片无 OCR（0 张 OCR 文本），图占位 `[图片]` 保留，避免 2482 张图无效耗时。 |

### 3. 测试/构建证据

| 检查 | 结果 |
|---|---|
| OCR 专项 + 相关回归 | `.venv` Python：`pytest tests/test_o5_ocr_rapidocr.py tests/test_o5_wp11.py tests/test_o5_upgrade.py -q` → **21 passed in 45.34s**（含真实 RapidOCR 扫描 PDF 集成测试） |
| O5 + ops 回归（13 文件） | `.venv` Python：`pytest tests/test_o5_ocr_rapidocr.py tests/test_o5_wp18.py tests/test_o5_wp17.py tests/test_o5_wp16.py tests/test_o5_wp15.py tests/test_o5_wp14.py tests/test_o5_wp13.py tests/test_o5_wp12.py tests/test_o5_wp11.py tests/test_o5_knowledge.py tests/test_o5_upgrade.py tests/test_ops_auth.py tests/test_ops_center.py -q` → **67 passed in 238.23s** |
| 运营端类型检查 | `pnpm exec tsc --noEmit` → **EXIT=0** |
| 运营端构建 | `pnpm build`（tsc --noEmit && vite build）→ **成功（built in 3m26s，EXIT=0）**；仅既有产物 chunk >500kB 提醒与品牌 svg 未解析提示 |
| 迁移双份一致性 | PG/SQLite 各 91 份齐平（091 为并行退款流程迁移；O5 本次无新迁移） |

### 4. 已知限制（OCR 相关）

1. **适用范围**：RapidOCR 仅作低文本/扫描页与按需图片 OCR；不做完整版面理解、表格结构还原、公式识别；复杂表格/双栏/公式仍按现有启发式或“受限/暂未识别”处理，不伪造结构。
2. **准确率边界**：实测封面少量字符/ISBN 误识（`15BN`/`1SBN` 等），正文扫描页与手写/低质扫描需用户后续用完整样本做 CER/章节归属基准；当前仅覆盖印刷体中文识别。
3. **DOCX 图片 OCR**：默认关闭；如运营开启，2482 张图会带来显著耗时/资源消耗，建议仅对少量图片按需任务启用，并保持疑似文字筛选。
4. **解析质量遗留**：PDF 阅读顺序/重复页眉/目录错序，DOCX 标题层级启发式（241 headings）与图注/图表绑定仍有优化空间；pypdf 对坏对象输出告警但不阻断。
5. **未完成**：模型性能/RSS 峰值本机未采集（psutil 未安装）；PG 091 全链路实跑、浏览器/三端人工点验、正式性能基准与 OCR 准确率基准待后续；PDF/真实抽取等既有遗留延续。

### 5. 验收/阻塞判断

**结论：RapidOCR 已在当前工程中正式纳入依赖并按实际教材样本完成默认策略收口与验证，可进入用户整体测试（上传→解析→文本/图片→图谱）。** 当前样本实测表明：沪科 PDF 仅 4/548 页触发 OCR（38.7s）、北师大 DOCX 默认不跑图片 OCR（6.29s）、文本/图片/表格均可解析；OCR 准确率与性能基准、PG 全链路与三端人工点验仍作为上线门禁项。

### 6. 本地开发模型环境修复与验证数据（2026-12-30 追加）

- **根因**：`dev_local.ps1` 默认设置 `CQ_KB_MODEL_DIR=deploy\models\all-MiniLM-L6-v2\onnx`（384 维旧模型），环境变量优先级高于控制台 Embedding 配置，导致配置显示 BGE 512（`embedding_profile` 为 512）但实际模型输出 384，加工在 embedding 阶段报 `KNOWLEDGE_EMBEDDING_MISMATCH: embedding 维度不一致（384 != 512）`。
- **修复**：移除 `dev_local.ps1` 对 `CQ_KB_MODEL_DIR` 的强制默认赋值，由 `resolve_model_dir` 按当前配置模型解析 `deploy/models/<model>/onnx`（BGE 512 / MiniLM 384 均可按配置自动匹配）；如需覆盖在 `.runtime/cangqing/local.env` 显式配置。
- **修复后验证**：
  - 场景「教育」/知识库「化学」失败文档（117 页化学 PDF，原 384 != 512）重试加工成功：237 切片/237 embedding/237 向量/237 FTS，`retrieval_health=healthy`，profile `BAAI/bge-small-zh-v1.5:512`，耗时 14.72s；
  - 新建验收场景「初中物理教材验收」（scene_id `d69bc2d0e24e482e87645820fa6ab49d`，base_id `13ac9bfb93064589bef7e184cb392e45`，active）重新上传并处理两个教材样本：
    - 沪科版 PDF 548 页：`pypdf+rapidocr`，1081 切片/1081 embedding/1081 向量/1081 FTS，`healthy`，耗时 94.61s；PDF 图片资产 0（PDF 图片提取仍未实现）；
    - 北师大版 DOCX：`python-docx`，4626 切片/4626 embedding/4626 向量/4626 FTS，`healthy`，耗时 296.79s；`extract_images_from_document` found 2482 / created 2354 / dedup 128（sha256 去重），耗时 24.31s；
    - 场景总计 5707 chunk、2354 张图片素材（draft），场景已激活；图谱实体为 0（需人工或后续 Agent 抽取适配器，不伪造）。
  - 本地 8000/8101/8004/8100 后端已按修复后脚本重启并健康；用户可在运营端查看该验收场景的文档解析、切片、图片素材。

### 7. 教材结构规则图谱（无需外部 LLM，2026-12-30 追加）

- **背景**：WP16 图谱抽取依赖外部 LLM 适配器（未接入时 not_integrated 不伪造），用户反馈“图谱为空、难道用户自己录入？”；为满足小服务器本地自动初始化图谱需求，新增**本地教材结构规则图谱生成**，不调用任何外部模型。
- **实现**：
  - `knowledge_graph.build_structure_graph`：读取场景内已解析文档（status ready/processing）的 `knowledge_document_chapter` 章节表，按规则识别 `第X章 名称` → `chapter` 实体、`第X节 名称` → `knowledge_point` 实体；过滤仅编号、空标题与封面/版权/栏目噪声；按章节归属建立 `knowledge_point --part_of--> chapter` 与 `chapter --has_knowledge_point--> knowledge_point` 关系；每个实体/关系写入 `kg_evidence`（source_type=document、来源资产/版本/页码/章节路径/原文标题、extractor=structure_rule:v1、confidence 0.9、metadata 文档/章节 ID）；实体/关系统一 `source_kind=import`、`status=draft`、`manual_locked=false`，重复执行幂等且不覆盖已有实体/关系/人工锁定；不做语义/概念/公式抽取（明确标限制说明）。
  - `knowledge_graph.batch_graph_action`：批量审核发布（kind=entity/relation/all，action=approve_publish 或单步/驳回/归档；必须提供 ids 或 filter 限定范围防误操作；单次最多 500；逐条复用 WP16 状态机/审核记录，approve_publish 写入提交审核→通过→发布完整留痕；已发布跳过）。
  - `ops_graph.py`：`POST /api/ops/knowledge/scenes/{scene_id}/graph/build-structure`（manage + 审计 `knowledge.graph.build_structure`）、`POST .../graph/batch-action`（manage + 原因 + reauth for publish/approve_publish/archive + 审计 `knowledge.graph.batch_action`）；`ops_center.py` 补动作标签。
  - 运营端 `SceneGraph.tsx`：操作栏新增「从教材目录生成」（显示创建/跳过统计并刷新列表/子图）与「发布全部导入候选」（SensitiveAction 原因+reauth，对 `filter={source_kind:'import'}` 一键提交审核→通过→发布）；`api/knowledge.ts` 增加 `buildGraphStructure/batchGraphAction` 与类型；Alert 更新说明。
- **验证数据**：对验收场景「初中物理教材验收」运行 `build_structure_graph` 生成 **149 实体（50 chapter + 99 knowledge_point）、324 关系（162 part_of + 162 has_knowledge_point）、473 条来源证据**，全部为 `source_kind=import`/`draft` 候选（未自动发布，等待一键审核发布）。
- **测试**：新增 `tests/test_o5_structure_graph.py` 2 项（章节/噪声过滤/关系与证据生成；幂等；人工编辑锁定不覆盖；批量 approve_publish 审核留痕/发布/重复跳过/参数校验；API 权限/原因/reauth/审计/只读限制）；`pytest tests/test_o5_structure_graph.py tests/test_o5_wp16.py tests/test_ops_auth.py tests/test_ops_center.py -q` → **18 passed in 27.36s**；`cangqing-ops tsc --noEmit` EXIT=0；`pnpm build` 成功（built in 3m34s，EXIT=0）。
- **限制**：仅从章/节标题生成层级/归属关系，不做概念/语义/先修关系抽取（后续可由外部 LLM 适配器补充）；DOCX 标题层级启发式导致章标题可能有重复（已按 canonical_key 去重），非“第X章/节”样式的小节标题不生成；候选在审核发布前对 `only_published` 查询/Agent 不可见（运营端列表默认可见草稿）。

### 8. 自然用户出题默认行为与真实教材配图链路修复（2026-12-30 追加）

- **背景**：真实教师用户只会说“帮我组一套初中物理电学题，覆盖几个章节的知识点，配上课本里的插图和电路图，最后给我 Word”，不会写工具名/检索字段/JSON 路径。此前 `editor-assistant` 官方提示词未内置这些默认行为，且 `asset.materialize` 未复用当前轮 `ChangeContext`，导致图片落在独立变更集、`skill.exec` 工作副本取不到刚写入的教材图。
- **修复**：
  - `examples/packs/editor-assistant/persona/prompt.md` 新增「默认工作方式（用户只会说自然需求）」：出题先查教材与图谱、自然语言提到课本图/教材图时按主题关键词检索已发布图片并 `asset.materialize`、电路图用 `rlc-circuit-drawing-generator` 生成黑白 JPG、跨知识点默认覆盖 ≥3 个知识点/章节、一套题默认 `exam-word` Word 交付；不向用户暴露工具名和调用步骤。
  - `examples/packs/editor-assistant/pack.yaml` 白名单补齐 `kb.read`/`asset.search`/`asset.read`/`asset.export`/`asset.materialize`；`exam-word` 技能说明（源码与运行时 DB `skill.instruction` 同步）明确真实教材图用 `asset.materialize` 返回的 `path` 写入 `figure`，不要写 `/work/...`；`rlc` 技能 manifest usage 更正为 SVG→1600px JPG。
  - `knowledge_asset_hub.materialize_image(..., change_context=None)` 复用 runner 当前轮变更上下文；`builtin_tools.asset.materialize` 传入 `change_context`，确保同轮 `project.write_file`、`asset.materialize`、`skill.exec` 在同一 change set，技能工作副本可读取教材图。
  - `exam-word/scripts/build_exam_docx.py`（源码与运行时）兼容 `figure` 中的 `/work/...` 前缀（映射到当前工作目录相对路径），同时仍推荐写相对 `path`。
- **验证**：`pytest tests/test_o5_wp17.py -q` → 3 passed（新增断言 `asset.materialize` 返回的 `change_set_id` 与同轮 `ChangeContext` 一致）；本地 DB `editor-assistant` 的 `memory_official.persona.system_prompt` 与 `skill.exam-word.instruction` 已同步；后端 8000/8100/8101/8004 已重启并健康。
- **用户自然输入示例**：“帮我组一套初中物理电学题，覆盖几个章节的知识点，配上课本里的插图和电路图，最后给我 Word。”无需提及任何工具名、检索参数或文件路径。

### 9. 对照原 CQ 仓核查技能/提示词/输出文档迁移缺失与修复（2026-12-30 追加）

- **对照结论（原 CQ：`D:\project\CQ`）**：
  - `examples/packs/editor-assistant` 下 prompt、knowledge（00–08、课标/规范、6 张电路参考图）、模板 `初中物理试题标准格式.docx`（sha256 `6ab265…`）、`exam-word`/`rlc-circuit-drawing-generator` 源码与平台一致（仅有本次新增的默认规则与 `/work` 路径兼容改动），不是提示词正文缺失。
  - **确属迁移缺失**：运行时技能目录缺少 `requirements.txt`（CQ 有：`exam-word`→`python-docx>=1.1`；`rlc`→`schemdraw>=0.19`/`matplotlib>=3.8`），且 `runtime/skill-envs` 未迁入；平台 DB 里两个技能 `requirements=''`、`install_status='pending'`。导致 Web 对话中 `skill.exec` 实际落到主服务 venv，缺 `schemdraw` 等依赖，模型只能用 Pillow 手绘电路（出现导线画穿电阻、变阻器符号不规范），并反复探测环境耗尽 30 轮，最终把工具调用标记当作正文输出。
  - **额外发现**：① `keyword_index.ensure_synced` 把 O5 场景 FTS collection（`tenant:scene:base`）当 legacy 孤儿在启动时删除，导致重启后场景关键词检索为空；② `dev_local.ps1` 强制 `CQ_CHROMA_DIR=data/chroma` 与已入库向量目录 `.runtime/cangqing/chroma` 不一致，重启后文档向量检索为空；③ `asset.search` 图片/图谱对多关键词整串 LIKE 匹配，自然语言拼接关键词（如“电路 电流 电压”）返回空；④ `rlc` 渲染脚本在 Windows 路径注入与沙箱无界面执行时存在 `\U` 转义与 `os.startfile` 被拦截问题。
- **修复内容**：
  - 技能依赖：`examples/packs/.../skills/*/requirements.txt` 与运行时技能目录补齐 requirements；通过 `deps.ensure_venv` 构建独立技能 venv（`exam-word` 安装 python-docx；`rlc` 安装 schemdraw、resvg-py、pillow；**不装 matplotlib**：Windows `winguard` 禁止 matplotlib 的 `ctypes.dlopen`，改用 Schemdraw 原生 SVG 后端 + resvg 渲染 1600px JPG，仍使用 Schemdraw 标准符号）；更新 skill.json（requirements/venv/requirements_hash/files）与 DB `skill.requirements/install_status/instruction`。
  - 技能标准：`rlc` SKILL.md（源码/运行时/DB）新增「初中物理教材电路图规范」；`schemdraw-guide.md` 更正 `MeterA/MeterV`、`ResistorIEC`（长方形）、`PotentiometerIEC`（滑动变阻器）、`Lamp2`（圆圈内叉）、`elm.Dot()` 节点；`render_circuit.py` 关闭 Schemdraw 自动 show、修复 Windows `.save` 路径转义、支持直接输出 1600px JPG/PNG（SVG→resvg）并清理临时文件；`svg_to_jpg.py` 优先 resvg-py、兼容 Schemdraw pt 尺寸与占位 dasharray。
  - 提示词：`editor-assistant` persona prompt 增补默认自然语言工作方式与“禁止 Pillow 手绘/自造 SVG 替代标准符号”“按技能内置电路图规范执行”，同步 DB `memory_official.persona.system_prompt`。
  - 检索与启动：`keyword_index.ensure_synced` 跳过 O5 场景 collection（新增回归测试）；`dev_local.ps1` 移除强制 `CQ_CHROMA_DIR`，按 `chroma_store` 默认规则解析到 SQLite 同目录 `chroma/`；`asset.search` 图片/图谱支持多关键词 OR + 词长/字段加权排序（候选 120–400）。
  - 场景标准知识：将 pack `knowledge/library` 的 9 份规范（00–08）导入验收场景（`标准规范_*.md`，86 切片），并全量重建场景 FTS（5793 条，含两本教材），使 `kb.search`/`asset.search` 能命中课程/出题/格式/电路图标准。
- **验证**：
  - winguard + 技能 venv 下：`rlc` 直接输出 1600×530 JPG 成功（Schemdraw `ResistorIEC/MeterA/BatteryCell/Switch`）；`exam-word` 输出 docx 成功，含 `word/media/image1.png`、`<w:drawing>` 1 个、`<m:oMath>` 10 个，题干/解析文本正确（与 CQ 模板/脚本一致，仅保留本次 `/work` 路径兼容）。
  - 本地默认环境检索：`search_for_agent("欧姆定律")` hybrid 向量 30/关键词 30 命中教材；`asset.search` 多关键词图片返回电路图/电压表/滑动变阻器教材图，文档返回 `标准规范_03_中考出题规范.md` 等；重启后 `knowledge_fts.db` 场景 collection 仍为 5793 条，未再被误删。
  - 回归：`pytest tests/test_o5_wp17.py tests/test_knowledge_hybrid.py -q` → **23 passed**；后端 8000/8100/8101/8004 已重启并健康。
- **限制**：电路参考图 PNG 未作为场景图片资产发布；实际 JPG 版面/符号仍需用户在前端点验；CQ 的 `matplotlib` 直出低分辨率 PNG 路线不再使用（已由 SVG+resvg 1600px JPG 替代）；未新增迁移、未改 Core/契约、未 commit/push。

### 10. Web 端未输出 Word（30 轮耗尽 + 单题多图缺失 + 工具标记泄漏）修复（2026-12-30 追加）

- **用户反馈截图**：Web 对话只产出 `exam-content.json`、`circuit.jpg`，没有 Word；最终回复是原始 `<｜DSML｜ calls>` 工具标记文本。
- **定位**：会话 `ddb813c9-…` / run `71b79548-…` 共 30 轮（43 次工具调用）耗尽硬上限。消耗原因：① 同一道题想同时配“课本图+电路图”，而 `exam-word` 原仅支持单个 `figure`，模型用 `--help` 与 `_probe.json` 反复试探（6 轮）；② 反复重写/读回电路脚本约 5 次；③ 第 30 轮模型在工具被禁用后仍想调用 `project.write_file` 写组稿 JSON，输出被当作正文，`exam-word` 从未执行，因此没有 Word。
- **修复**：
  - `exam-word/scripts/build_exam_docx.py`（源码+运行时）新增 `figures` 数组/`figure` 数组支持（单题最多 6 张，支持 `{path,width}`，按顺序居中排版）；SKILL.md 与 DB `skill.instruction` 同步说明“同题可同时配课本图+电路图，无需拆题/试探”。实测 winguard 下生成 docx 含 `word/media/image1.png`、`image2.jpg`、2 个 `<w:drawing>` 与 OMML。
  - `editor-assistant` prompt 增补：检索 1—3 次选定图片；电路脚本最多生成并修正 1 次；禁止 `--help`/`_probe` 试探；图片与 JSON 就绪后立即调用 `exam-word` 交付 Word；同题用 `figures` 配两张图。已同步 DB。
  - `runtime/kernel/graph/nodes.py`：清理最终轮/异常回复中的原始工具调用标记（DSML/`<tool_call`/`<invoke` 等），截断泄露内容并追加“本轮达到上限，请回复继续”提示；新增测试 `test_generate_final_turn_strips_raw_tool_markup`。
  - 验收环境将单轮模型调用上限由 30 调整为 40（`.runtime/cangqing/local.env` `CQ_MAX_TURNS=40` + DB `graph_def.max_turns=40`），避免正常链路在收尾前被截断；代码默认值仍保持 30。
- **验证**：`pytest tests/test_context_trim_turn_cap.py tests/test_o5_wp17.py tests/test_knowledge_hybrid.py -q` → **34 passed**；后端栈已重启健康；`/work` 双图 docx 与独立技能 venv 验证通过。
- **说明**：失败会话的中间产物仍在项目工作区待审查变更中；需新开会话重发自然需求完成端到端验收。

### 11. 已交付 Word 未在对话/小程序/项目文件展示修复（2026-12-30 追加）

- **用户反馈**：助手回复“已完成 Word 交付。文件：`交付/初中物理_电学综合题.docx`”，但在 Web 对话无文件卡片、小程序无展示、项目文件里也找不到。
- **定位**：该 docx 实际已生成并注册在变更集 `83bbccaaf8254904951fec65a2ef62c0`（413/71386 bytes pending），但 `FINAL_DELIVERABLE_EXTS` 按设计保留待审查；`auto_accept_intermediates` 只自动接受中间产物（exam-content.json/circuit.jpg/教材图），不自动接受正式交付文档。消费端 `cangqing_executor._emit_file_artifacts` 只从正式 `project_files` 查路径，pending 文件被跳过导致无 `artifact_created`；Web 依赖项目文件/产物生成卡片、小程序依赖 `artifact_created`，而项目文件列表仅列正式文件 → 三处都看不到。
- **修复**：
  - `ChangeService.auto_accept_turn_deliverables(project_id, turn_key)`：把本轮变更集中待审查的正式交付文档（docx/xlsx/pptx/pdf/md，added/modified/renamed）自动接受为正式 `project_file`（保留版本历史/回退），不改 `auto_accept_intermediates` 的审阅红线（控制台仍保留通用 Diff 审查）。
  - `ChatRunRequest` 与 BFF `/api/runs` 透传 `client_type` 到 Core metadata；消费端（`client_type != console`，含 Web/小程序/微信渠道）在 `cangqing_executor` 收口后自动入库交付文档，推送 `artifact_created`，并把 `artifacts` 写入最终助手消息 `meta`；控制台请求加 `X-CQ-Client: console` 保持待审查流程。
  - Web `ChatPage.applyLoadedMessages` 与小程序 `mapMessages` 读取 `meta.artifacts` 回填历史文件卡片；小程序 artifact 卡片增加 `bindtap="handleAttachmentTap"`，可直接打开/下载 Word。
  - 已对本次失败的会话 `378ca411-…` 执行交付文档补入库：`交付/初中物理_电学综合题.docx`（71386 bytes）现已是正式项目文件，消息 meta 已补 artifacts，刷新即可在项目文件/对话卡片/小程序看到。
- **验证**：新增 `test_auto_accept_turn_deliverables_publishes_consumer_docx`；`pytest tests/test_context_trim_turn_cap.py tests/test_refresh_and_intermediate_regression.py tests/test_stream_persist_p0e.py tests/test_bff.py -q` → **43 passed**；Web/console `tsc --noEmit` 通过；小程序 `pnpm typecheck && pnpm build` 通过；后端栈已重启健康。
- **限制**：小程序需在开发者工具重新编译/刷新以加载最新 `pkg-chat`（已执行 `pnpm build`）；控制台仍保留交付文档待审查机制，不自动入库。
