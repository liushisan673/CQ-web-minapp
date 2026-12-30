# O5_WP10 稳定性与 PG 全链路验证报告

> 阶段：O5 WP10（连续入库稳定性、中断恢复、幂等/重试、FTS 降级修复、PostgreSQL 全链路、运营端人工点验准备）
> 日期：2026-12-30
> 数据文件：`wp10_stability.json`、`wp10_resume.json`、`wp10_degrade.json`、`wp10_pg_fullchain.json`（均在 `docs/O5/performance/data/`）
> 脚本：`wp10_stability.py`、`wp10_resume.py`、`wp10_child_ingest.py`、`wp10_degrade.py`、`wp10_pg_fullchain.py`、`pg_helper.py`、`harness.py`
> 环境：Windows 11 / Intel Core Ultra 5 225（10 核）/ 15.38 GB / `.venv` Python 3.14.6 / onnxruntime 1.32.0 / Chroma 1.5.9 / RapidOCR 1.2.3 / Embedding=BGE-small-zh-v1.5（512 维）；参数：`CQ_BACKGROUND_JOB_CONCURRENCY=2`、`CQ_KB_CHUNK_TARGET_CHARS=260`、`CQ_KB_CHUNK_MAX_CHARS=330`、`CQ_KB_MAX_CHUNKS_PER_DOC=20000`、`CQ_KB_OCR_IMAGES=0`（DOCX 不在本批）、`CQ_KB_OCR_CONCURRENCY=1`（默认）。
> 约束：未修改业务代码；未连接任何生产数据库；PG 使用独立嵌入式测试实例、一次性测试库（测试完成后 DROP/DATABASE 并停止实例）。

## 1. 连续多文档入库稳定性（真实 Scheduler + 真实组件）

### 1.1 测试设计

- 环境：独立 SQLite 工作目录 + 真实 Chroma（目录持久化）+ 真实 SQLite FTS5 + 真实 Local KnowledgeStorage + 真实 RapidOCR + 真实 BGE ONNX。
- 上传 8 份真实派生教材样本到 `background_job` 队列，由真实 `SchedulerService.run_background_jobs()` 以 `CQ_BACKGROUND_JOB_CONCURRENCY=2` 有界线程池非阻塞领取执行；主循环轮询至全部任务终态（轮询 310 轮、间隔 0.3s，仅用于等待）。
- 样本类型交替：原生 PDF(小)→扫描 PDF(OCR 大)→原生 PDF→混合 PDF(OCR)→XLSX(小)→连续 3 份原生 PDF。

### 1.2 逐任务结果

| 文件 | 大小 | 状态 | 切片数 | 加工耗时（started→finished） | 排队等待（created→started） | 页数（已处理/总页） |
|---|---|---|---|---|---|---|
| pdf_native_p20_29.pdf | 1.89 MB | succeeded | 26 | 4.0 s | 1.0 s | 10/10 |
| pdf_scan_p20_27.pdf | 1.23 MB | succeeded | 24 | 99.6 s（含 8 页 OCR；并发下与混合 PDF 的 OCR 信号量串行等待） | 1.3 s | 8/8 |
| pdf_native_p70_79.pdf | 1.93 MB | succeeded | 26 | 2.7 s | 4.9 s | 10/10 |
| pdf_mixed_p20_29.pdf | 2.49 MB | succeeded | 28 | 69.6 s（含 5 页 OCR） | 7.7 s | 10/10 |
| real_docx_tables_derived.xlsx | 5.9 KB | succeeded | 4 | 6.5 s（含队列后段并发排队与 BGE 加载/推理） | 77.3 s | 1/1 |
| pdf_native_p118_127.pdf | 1.90 MB | succeeded | 33 | 5.8 s | 84.1 s | 10/10 |
| pdf_native_p190_199.pdf | 1.92 MB | succeeded | 28 | 6.8 s | 89.6 s | 10/10 |
| pdf_native_p220_229.pdf | 1.99 MB | succeeded | 26 | 3.9 s | 96.5 s | 10/10 |

### 1.3 汇总指标

| 指标 | 实测值 |
|---|---|
| 总任务数 / 成功 / 失败 / 跳过 | 8 / 8 / 0 / 0 |
| 批量总墙钟（并发 2） | **100.40 s** |
| 单任务加工耗时 平均 / P95 / 合计 | 24.87 s / 69.64 s / 198.92 s |
| 相对串行加速比（sum 加工耗时 / wall） | **1.98×**（并发度 2 有效） |
| 进程 CPU 时间 / 平均 CPU 占用 | 751.28 s / 748.2%（多线程 CPU 口径，>100% 属正常） |
| 峰值内存（WorkingSet 峰值） | **1,956.39 MB**（平均 690.81 MB，采样 435 次） |
| KnowledgeStorage 资产/文件 | 16 个文件、13,572,493 bytes（含 PDF 结构化产物/原始文件/资产；XLSX 等） |
| 任务 outbox | succeeded 8 / pending 0 |
| 知识库健康 | `healthy`、`retrieval_mode=hybrid`、documents_ready=8、vector/FTS 可用 |

### 1.4 数据一致性检查（禁止只看任务 completed）

| 检查项 | 结果 |
|---|---|
| 所有 ingest_run status=succeeded | ✅ true |
| 所有文档 status=ready | ✅ true |
| DB `knowledge_scene_chunk` 行数 = Σ run.chunk_count | ✅ 195 = 195 |
| Chroma 向量数 = Σ run.chunk_count | ✅ 195 = 195 |
| FTS 行数 = Σ run.chunk_count | ✅ 195 = 195 |
| Σ embedding_count = Σ chunk_count | ✅ 195 = 195 |
| Σ vector_indexed_count = Σ chunk_count | ✅ 195 = 195 |
| Σ fts_indexed_count = Σ chunk_count | ✅ 195 = 195 |
| outbox 全部 succeeded 且无 pending | ✅ true |
| 每个 PDF 的 processed_pages = total_pages > 0 | ✅ true |
| 空切片文档 | 无 |
| 结构化产物引用（`structured_ref`） | 每个成功 run 均有值（PDF/扫描/混合均生成 `artifacts/structured-v2.json`；可由 KnowledgeStorage 读取） |

**结论**：8 份混合类型真实样本连续入库全部成功，并发度 2 实际加速 1.98×，Chunk/Embedding/Chroma/FTS/数据库计数逐项一致，未出现任务标记完成但数据缺失的情况。**PASS**（就本批样本与规模而言）。

### 1.5 检索探针（同一知识库多文档）

| 查询 | 结果健康/模式 | Top1 页码 | Top1 章节 | Top1 角色 | 判断 |
|---|---|---|---|---|---|
| 什么是参照物 | healthy / hybrid | 2 | 第一节　动与静 11 | content | ✅ 命中（p.2 = 源 PDF 第 21 页参照物定义） |
| 声音是由什么产生的 | healthy / hybrid | 2 | 第一节动与静 | content | ⚠️ 本批 8 份派生样本**不含第二章声现象内容**（只入库了 ch1/ch3/ch5/ch8/ch9 的页面窗口），无正确目标，Top1 为不相关资料属预期 |
| 密度计算公式 | healthy / hybrid | 6 | “2. 2022 年 11 月 30 日… > 第二节” | content | ❌ 语料中 p118-127 含密度定义（p.124–125 对应派生第 7–8 页），Top1 返回第一章速度公式片段，属真实检索 miss（章节标题污染 + 公式分式失真） |
| 什么是机械效率 | healthy / hybrid | 1 | 第一节动与静 | content | ⚠️ 本批样本未包含第十一章简单机械页面，无正确目标，属预期 |

> 说明：探针仅用于入库后可用性抽查；完整的检索质量评测见 WP08（51 题、全量教材语料）。`密度计算公式` miss 与 WP08 中公式题失败原因一致（PDF 公式分式拉平、章节标题污染）。

## 2. 幂等与重复处理（SQLite 真实链路）

| 场景 | 实测结果 |
|---|---|
| 相同 Idempotency-Key 重复上传（`wp10-idem-key-0001`，同库同 KB） | 第二次返回 `replayed=true`，`document_id/version_id/ingest_run_id` 与第一次完全一致 |
| 重复执行已完成 run（`process_ingest_run` 第二次、第三次） | 返回 `{"status":"succeeded","skipped":true}`；重跑前后 Chunk/Chroma/FTS 计数完全不变（195→195 等） |
| 同名同内容再次上传（默认 `duplicate_mode=new_version`） | 复用同一 document，创建 version 2；处理后 versions=[v2 ready, v1 superseded]；DB 切片/Chroma/FTS 各增加 26（旧版本切片/向量/FTS 保留，未清理，见第 6 节说明） |
| 旧版本是否泄漏到检索 | 复核检索 top5（query=什么是参照物）：5 条结果全部属于各自文档的 `current_version_id`；`idem_sample.pdf` 命中 v2；**superseded 的 v1 未出现在结果中**（top1 为同库另一文档 `pdf_native_p20_29.pdf` 的当前版本，属跨文档命中，不是旧版本泄漏） |
| `retry_document` 相同 idempotency_key 重放（见第 4 节） | 返回同一 run_id、`replayed=true` |

## 3. 任务中断后的断点恢复（真实子进程中途终止）

- 样本：真实 60 页教材子集 `pdf_resume_p20_79.pdf`（3,434,151 bytes，174 切片）。独立子进程执行 `process_ingest_run`，父进程轮询数据库，在“结构化产物与分片已落库、embedding 进行中”后 `taskkill /T /F` 终止子进程树。
- 终止时持久化状态（`wp10_resume.json → killed_state`）：

| 项 | 值 |
|---|---|
| 终止时刻 | 启动后 12.22 s |
| run status / stage / progress | `embedding` / `embedding` / 58% |
| structured_ref | `.../artifacts/structured-v2.json`（已落盘） |
| 切片数（已落 DB） | 174 |
| 已 Embedding / 已写向量 / FTS | 32 / 32 / 0 |
| `parser_result.stages_done` | `["structured", "chunked"]` |
| 结构化产物可读字节数 | 197,110 bytes（合法 JSON） |

- 断点恢复（同一 run 重入 `process_ingest_run`）：

| 指标 | 恢复运行 | 基线（新 KB 完整加工同一文件，不中断） |
|---|---|---|
| 耗时 | **9.77 s** | 13.03 s |
| 峰值 RSS / 平均 CPU | 1,549.24 MB / 637.5% | — |
| 结果 | succeeded, retrieval_health=healthy | succeeded |
| chunk / embedding / vector / fts | 174 / 174 / 174 / 174 | 174 / 174 / 174 / 174 |
| `stages_done` | `["structured","chunked","embedded","indexed"]` | 同 |
| `structured_ref` 是否保持不变 | ✅ true | — |
| DB 切片行数 / 是否重复切片 | 174 / ✅ 不重复 | 174 |
| Chroma 向量 = 切片 / FTS = 切片 | 174 = 174 / 174 = 174（✅） | — |
| 较完整基线节省 | **3.26 s**（约 25%，对应跳过解析/OCR/切片阶段） | — |

**结论**：中断后同一 run 可重入，复用已落盘结构化产物与分片，无重复切片/重复向量，最终计数一致。**PASS**。

## 4. 部分失败后的重试与 FTS 降级/修复（真实故障注入）

### 4.1 FTS 降级（`CQ_KB_FTS_PATH` 指向一个目录 → SQLite 真实打开失败）

| 项 | 实测结果 |
|---|---|
| 入库结果 | succeeded；`retrieval_health=degraded`；chunk=26、embedding=26、vector=26、**fts_indexed_count=0**；warnings=`["KNOWLEDGE_RETRIEVAL_DEGRADED"]`，`fts_error="fts_index_write_failed"` |
| outbox | 记录 status=pending（target=fts） |
| 降级期检索 | `retrieval_health=degraded`、`retrieval_mode=vector_only`、返回 5 条结果、Top1 页码=2（向量检索仍可用）；warning=`KNOWLEDGE_RETRIEVAL_DEGRADED` |
| 基库健康 | degraded |

**降级语义符合冻结架构**：FTS 失败时不阻断入库、不伪报 hybrid，明确返回 degraded/vector_only，检索继续可用。

### 4.2 FTS 修复：发现真实缺陷（需要修复后才能宣称闭环）

恢复 `CQ_KB_FTS_PATH` 为正常路径后执行 `process_outbox` 修复该 pending outbox：

```
OperationalError: ambiguous column name: id
outbox_status=pending, outbox_attempt=1, outbox_last_error="ambiguous column name: id"
```

- **根因**：`products/cangqing/service/cangqing_product/knowledge_ingestion.py` `process_outbox()` 的 `operation == "upsert"` 分支（约第 1099–1107 行）执行：
  ```sql
  SELECT id, chunk_no, kind, heading_path, locator, text, file_name
  FROM knowledge_scene_chunk c JOIN knowledge_scene_document d
    ON d.id = c.document_id AND d.tenant_id = c.tenant_id
  WHERE c.tenant_id = ? AND c.scene_id = ? AND c.knowledge_base_id = ?
    AND c.document_version_id = ? AND d.deleted_at IS NULL
  ```
  两张表都有 `id`，未限定 `c.id/c.chunk_no/...`，SQLite 与 PostgreSQL 都会报列名歧义；`process_outbox` 捕获异常后把 outbox 置回 pending 并抛出，因此**后台 FTS 修复/补偿路径实际不可用**（同时影响 SQLite 与 PG）。
- **本轮处理**：按约束未修改业务代码，只记录缺陷与证据；改用 O5 既有索引重建路径验证可恢复：`rebuild_base_index` 耗时 1.56 s、`fts_ok=true`、FTS 行数=26=切片数、基库 `healthy`、检索 `hybrid` 返回 5 条。**重建可作为临时恢复手段，但不能替代 outbox 自动修复**。
- **建议修复**（待用户确认后实施）：在 SQL 中为所有列加表别名 `c.id, c.chunk_no, c.kind, c.heading_path, c.locator, c.text, d.file_name`，并补 PG/SQLite 回归测试覆盖 `process_outbox` upsert 分支。
- **结论**：FTS 降级 ✅ PASS；FTS 自动修复 ❌ FAIL（已知缺陷，阻塞“FTS 故障自动恢复”生产准备结论）。

### 4.3 失败注入与重试（真实扫描 PDF + OCR 关闭）

| 步骤 | 实测结果 |
|---|---|
| 上传 2 页真实扫描样本（`pdf_scan_p20_21.pdf`，无文字层），`CQ_KB_OCR_ENABLED=0`，首次 `process_ingest_run` | 调用方捕获到 `RuntimeError: 知识解析失败: PDF 为扫描版/图片页，但 OCR 不可用…`；run：`status=failed`、`stage=parsing`、`error_code=KNOWLEDGE_OCR_UNAVAILABLE`、chunk=0、vector=0、fts=0；version `failed`、doc `failed`；DB 切片=0、Chroma=0、FTS=0 |
| 说明（行为观察） | 解析错误码 `KNOWLEDGE_OCR_UNAVAILABLE` 不在 `process_ingest_run` 直接返回失败的列表（`KNOWLEDGE_EMPTY_TEXT/PARSE_FAILED/MINERU_UNAVAILABLE`）中，因此会先标记失败再抛出 `RuntimeError`；在后台任务路径表现为 job 异常重试/死信，需注意调用方/任务处理语义 |
| 重试（同一 idempotency key 重放） | 返回同一 run_id、`replayed=true` |
| OCR 仍关闭时处理重试 run | 再次失败 `KNOWLEDGE_OCR_UNAVAILABLE`；run.attempt=3（见下方编号观察） |
| 开启 OCR 后新 key 重试并处理 | **成功**：`status=succeeded`、`stage=completed`、attempt=5、`chunk=6 / embedding=6 / vector=6 / fts=6`、`retrieval_health=healthy`、total_pages=2、processed_pages=2；doc `status=ready` 且 `current_version_id` 为该版本；DB 切片=6、Chroma=6、FTS=6（一致）；检索 `hybrid` 返回 5 条且 Top1 页码存在 |
| 观察：attempt 编号 | `retry_document` 已把新 run 的 attempt 设为 2/4，随后 `process_ingest_run` 开头又 `attempt = run.attempt + 1`，导致首次重试 run 最终 attempt=3、第二次=5（编号跳号，不影响功能，但会影响重试次数统计/运维排查，建议后续统一口径） |

**结论**：失败不污染索引（0 切片/0 向量/0 FTS）、重试可恢复且最终计数一致。**PASS**（附 attempt 编号与异常传播行为观察）。

## 5. PostgreSQL 全链路验证（独立测试实例与测试数据库）

### 5.1 测试实例与隔离

- 使用独立嵌入式 PostgreSQL（`pgserver`，运行于独立 Python 3.12 环境 `C:\Users\13186\AppData\Local\Temp\pg312`，二进制位于其 site-packages），数据目录 `.runtime/o5_perf/runs/pgdata`；主测试进程通过 psycopg 3.3.10 连接 `127.0.0.1:<port>`。
- 每次运行创建一次性数据库 `o5_wp10_<hex>`；**不连接任何生产/本地业务数据库**；测试结束后 DROP 测试库并终止实例。
- 同一测试库上真实使用：SQLite 业务迁移 001–084（PG）、Local KnowledgeStorage、Chroma、SQLite FTS5（独立文件）、BGE-small-zh-v1.5 ONNX。

### 5.2 迁移与数据结构

| 验证 | 结果 |
|---|---|
| `Database.init()` 全量 fresh 应用 001–084 | ✅ `schema_current=true`、applied_count=84、尾部 080/081/082/083/084 均在；表数 179 |
| 9 张 O5 表存在 | ✅ `knowledge_scene`、`knowledge_base`、`knowledge_scene_document`、`knowledge_document_version`、`knowledge_scene_chunk`、`knowledge_scene_agent_binding`、`knowledge_ingest_run`、`knowledge_index_outbox`、`knowledge_config_version` 全部存在 |
| JSON 字段 | ✅ `knowledge_scene_chunk.metadata` JSON 字符串可解析，含 `_source`（章节/页码/角色） |
| 时间字段 | ✅ run 的 `created_at/started_at/finished_at` 非空且 `finished_at >= started_at`；PG 原始行返回 `datetime` 对象（SQLite 为字符串），业务 JSON 输出依赖既有序列化/`iso_value` 转换，本轮全链路接口返回正常 |
| 结构化产物引用 | ✅ `structured_ref` 指向的 `structured-v2.json` 可从 KnowledgeStorage 读取且长度 >100 |

### 5.3 全链路业务结果

| 环节 | 实测结果 |
|---|---|
| 上传+加工原生 PDF 子集（10 页） | succeeded，耗时 3.07 s，chunks=26，`embedding/vector/fts=26/26/26`，pages=10/10，embedding_profile=`local_onnx:BAAI/bge-small-zh-v1.5:512:bge-small-zh-v1.5` |
| 上传+加工 XLSX（真实表格导出） | succeeded，chunks=4，pages=1/1 |
| 计数一致性（初始） | DB chunks=30、Chroma=30、FTS=30、Σrun=30（全部相等 ✅） |
| 混合检索（PDF：什么是参照物） | healthy/hybrid，返回 5 条；Top1 `page_start=2`、`page_end=2`、`locator=p.2`、`chapter_path=第一节　动与静 11`、`content_role=content`、命中文本“叫做参照物（reference object）” |
| 混合检索（XLSX：停车距离 45 km/h） | healthy/hybrid，返回 5 条；Top1 `kind=text`、`page_start=null`（XLSX 共 4 切片：2 个 text sheet 摘要块 + 2 个 table 块，Top1 命中 sheet 摘要 text 块，内容可检索） |
| 唯一约束 | 重复 `scene_key` 创建场景 → `O5Error KNOWLEDGE_SCENE_KEY_CONFLICT`（与 SQLite 一致） |
| 事务/失败回滚 | OCR 关闭 + 2 页扫描 PDF：run `failed`、`error_code=KNOWLEDGE_OCR_UNAVAILABLE`、chunk=0、vector=0、fts=0；失败后全库计数仍为 30/30/30（无残留半成品） |
| 失败重试（开启 OCR） | 20.15 s 成功：chunk=6、embedding=6、vector=6、fts=6、healthy、pages=2/2；该版本 DB 切片=6、全库 Chroma=36、FTS=36（30+6 ✅）；retry 相同 key 重放返回同一 run/`replayed=true` |
| 并发入库（2 线程、各自独立 `Database()` PG 连接，两个 10 页真实 PDF 子集） | 2 个任务均 succeeded（26 / 28 chunks），墙钟 5.06 s；总计 DB=Chroma=FTS=90（30+6+26+28 ✅） |
| 中断恢复（30 页真实教材子集，独立子进程在 embedding 期间被终止） | 终止时：status=embedding、progress=62%、chunk_count=90、embedding_count=32、vector=32、fts=0、structured_ref 已保存；恢复（同一 run）耗时 5.64 s 成功，chunk/embedding/vector/fts=90/90/90/90，`stages_done=["structured","chunked","embedded","indexed"]`，structured_ref 未变，无重复切片；总计 DB=Chroma=FTS=180 ✅ |
| 删除与关联数据清理（软删 XLSX 文档 → process_outbox delete） | cleanup outbox succeeded；doc status=`deleted`、`deleted_at` 已设置；该文档切片剩余 0；全库切片 180→176（移除 4），Chroma=176、FTS=176（与 DB 相等 ✅）；其余文档检索正常（healthy/hybrid，Top1 页码=22）；结构化产物/资产/原始文件清理逻辑在 delete 分支中执行（无异常） |
| 最终一致性 | DB chunks=176、Chroma=176、FTS=176（✅ 全部相等） |

### 5.4 PG 与 SQLite 行为一致性（同一最小链路对比）

在 PG 测试之后，另起独立 SQLite 工作目录执行同样链路（迁移、重复 scene_key、XLSX 上传/加工、检索、OCR 关闭失败、软删清理），对比结果：

| 对比项 | PG | SQLite | 是否一致 |
|---|---|---|---|
| 重复 scene_key 错误码 | `KNOWLEDGE_SCENE_KEY_CONFLICT` | `KNOWLEDGE_SCENE_KEY_CONFLICT` | ✅ |
| XLSX 加工状态 / 切片数 / health | succeeded / 4 / healthy | succeeded / 4 / healthy | ✅ |
| 检索模式 / Top1 kind | hybrid / text | hybrid / text | ✅ |
| OCR 关闭失败 error_code / chunk 数 | `KNOWLEDGE_OCR_UNAVAILABLE` / 0 | `KNOWLEDGE_OCR_UNAVAILABLE` / 0 | ✅ |
| 软删后文档状态 / 文档切片剩余 | deleted / 0 | deleted / 0 | ✅ |
| 删除后全库剩余切片/Chroma/FTS | 176 / 176 / 176（该库还有其他文档：6 个文档共 176 切片） | 0 / 0 / 0（该 SQLite 库只有被删的 1 个文档，4 切片全删） | ⚠️ 数值差异仅因两环境语料文档数量不同；文档级删除与计数联动行为一致 |
| 检索返回条数 | 5（语料多，填满 top_k） | 4（仅剩被删文档以外无结果；实际库中删除后为空） | ⚠️ 语料规模差异，非行为差异 |

> 补充观察：
> - PG 原始查询行的时间字段为 `datetime` 对象而 SQLite 为 `str`；本轮所有业务读写/JSON 输出均正常（服务层已有 `iso_value`/序列化处理），但新增代码若直接比较/序列化原始行需注意兼容。
> - XLSX 解析产出 2 个 text 块（sheet 摘要）+ 2 个 table 块（WP09 实测），检索 Top1 命中 sheet 摘要 text 块；DOCX 表格块为 table kind。不同来源表格/摘要的 kind 表达不同，检索可命中内容，不构成故障；若需按 kind 过滤表格需确认统一口径。
> - `knowledge_index_outbox` 的 FTS 修复 `ambiguous column name: id` 缺陷在 PG 同样存在（SQL 相同），本轮 PG 未走该分支（通过正常入库 + 重建索引），该缺陷按第 4.2 节统一跟踪。

### 5.5 PG 结论

- **PG 全链路业务验证通过**（迁移 001–084、上传/加工/任务状态/结构化产物引用/Chunk/Embedding Profile/Chroma/FTS/混合检索/引用页码/失败重试/中断恢复/并发/软删清理与关联数据/事务与唯一约束/JSON 与时间字段），并完成与 SQLite 的最小链路一致性对比。
- **未覆盖/待生产准备**：生产 PG 迁移窗口与备份回滚演练、连接池/长连接/超时参数、多实例部署下的 Scheduler 租约与 FTS 本地文件共享限制、生产权限/SSL/审计配置、超过测试规模的数据量压测。PG 迁移具备“进入生产迁移准备阶段”的技术条件，但需先修复 FTS outbox 修复缺陷并在实际生产参数下复测。

## 6. 运营端 O5 人工点验（代码/类型核验 + 待用户执行的手动点验清单）

> 用户偏好自行在前端验证，本轮执行了静态/类型核验并给出逐项点验步骤与代码层状态记录；**未替代用户做浏览器人工点验**。

### 6.1 已完成核验

- `products/cangqing-ops` 运行 `node_modules/.bin/tsc --noEmit` → 退出码 0（无类型错误）。
- 代码层核验（`src/pages/knowledge/KnowledgeSceneDetailPage.tsx`）：
  - 文档列表：状态标签（queued/parsing/chunking/embedding/indexing/succeeded/failed/cancelled/dead_letter）、切片/Embedding/向量/FTS 计数列、失败文档不隐藏、空状态 `暂无文档`、加载失败 `ErrorState + 重试`。
  - 文档详情抽屉：最近加工进度 `Progress`、页数（已处理/总页）、Embedding Profile、Chunk/Embedding/向量/FTS 计数、检索健康、错误码/原因展示、版本列表（空状态 `暂无版本`）、切片列表（空状态 `暂无切片` + 加载更多）、重试失败提示。
  - 入库任务页签：阶段中文映射、进度条、页数、四项计数、检索健康、空状态 `暂无加工任务`、加载失败重试。
  - 场景设置 → `EmbeddingSettingsCard`（`知识库 Embedding 与解析运行时`）：当前 Embedding Profile、PDF 解析引擎、OCR 可用/引擎/并发、MinerU 已配置/未配置回退提示；Provider/模型（预设下拉）/模型目录/max_tokens/dimension/pooling/query_prefix/model_version 表单；保存提示需重建索引；刷新状态按钮；仅 `ops.knowledge.manage` 可见。
  - 重建索引（确认弹窗 + “重建任务已入队”）、回退旧索引（确认弹窗“将把当前索引切换回上一代 collection 与 Embedding profile…”+“已回退到上一代索引”）。
  - 降级展示：`base.retrieval_health === 'degraded'` 显示 Alert“当前知识库处于降级检索（vector_only）…恢复后自动回到混合检索”；健康原因中文映射含 `fts_unavailable`、`vector_unavailable`、`embedding_profile_mismatch` 等；场景/知识库健康标签。
  - 检索测试：health 标签、结果来源包含 “第 N 页” 页码标签（`page_start`）、章节/角色定位；无命中 `EmptyState 无命中结果`；执行失败 `message.error('检索测试失败')`。
  - 空/加载/失败/反馈：各 Card/表格 `loading`、`EmptyState`、`ErrorState`、操作成功/失败 `message` 均已实现；新增样式使用 CSS 变量（既有约定）。

### 6.2 发现的展示与能力不一致（记录，不擅自大改 UI）

1. **上传提示文案过时**：`KnowledgeSceneDetailPage.tsx` 第 925 行上传区说明仍为“支持 .md/.txt/.csv/.json/.yaml/.pdf/.docx/.xlsx（**PDF 无 OCR，扫描件会失败**）”。实际 O5 WP01 已支持 PDF 扫描页 RapidOCR + 混合页自动路由（本轮 WP09/WP10 已实测扫描 PDF 成功入库），文案与后端能力不一致，可能误导运营人员。建议后续改为“支持 …；扫描 PDF 自动 OCR（CPU 较慢），复杂公式/表格解析能力受限”等准确描述（本阶段未修改业务前端代码）。
2. **XLSX 检索 Top1 为 sheet 摘要 text 块（XLSX 同时有 2 个 table 块 + 2 个 text 摘要块）**：检索测试/文档抽屉切片类型展示会显示摘要块为文本，属正常解析产物构成；若运营期望“表格问题优先定位 table 块”需在后续调优或角色标注中处理，非 UI 错误。
3. `EmbeddingSettingsCard` 仅在具备 `ops.knowledge.manage` 权限时渲染（只读角色看不到当前 Profile 状态）；属权限设计，记录为待确认是否应对只读角色展示状态摘要。

### 6.3 待用户人工点验步骤（逐页记录正常/加载/空/失败/降级/反馈）

准备：按仓库本地启动方式启动运营端（`cangqing-ops` dev 5177）与后端（`CQ_AUTH_ENABLED=1`，gateway 8000 / BFF 8101），以具备知识库权限的运营账号登录；准备 1 个空场景、1 个已入库文档场景、1 个扫描 PDF 样本（可用 `.runtime/o5_perf/samples/pdf_scan_p20_27.pdf` 或真实扫描件），以及在「场景设置」中可切换 Embedding 配置的测试知识库。

| # | 页面/操作 | 正常状态 | 加载状态 | 空状态 | 失败状态 | 降级状态 | 操作反馈 |
|---|---|---|---|---|---|---|---|
| 1 | 知识场景列表（`#/knowledge` 或菜单进入） | 场景卡片/表格展示名称、状态、知识库数/文档数、检索健康 | 首次进入 Card/列表 loading | 无场景显示空状态与新建入口 | 断网/接口异常显示 ErrorState 可重试 | 场景健康 degraded/unavailable 标签 | 新建/编辑/归档成功 toast；失败 error toast |
| 2 | 场景详情-概览/知识库列表 | 统计卡（可用/总/失败文档）、健康 Alert 显示 vector/FTS 可用性与模式 | 卡片/表格 loading | 无知识库显示 `暂无知识库` | `加载场景失败`/`加载知识库失败` + 重试 | 健康 Alert warning/error 与中文原因 | 启用/停用/归档/重建/回退 toast |
| 3 | 文档列表 | 行内状态、切片/Embedding/向量/FTS 计数、失败文档不隐藏 | 表格 loading | `暂无文档` | `加载文档失败` + 重试 | 文档健康 degraded 标签 | 上传成功/失败 toast |
| 4 | 上传文档 | 上传原生 PDF/DOCX/XLSX 成功入队，列表出现 queued→加工进度 | 上传按钮 loading | — | 上传非法/超限/未选文件 error toast | — | 成功后列表自动刷新；“PDF 无 OCR”文案问题见 6.2 |
| 5 | 文档详情抽屉 | 进度条+阶段中文、页数（已处理/总页）、Embedding Profile、四项计数、版本与切片列表、页码/角色标签 | 抽屉内容 loading | `暂无版本` / `暂无切片` | `加载文档详情失败` / `加载切片失败` + 重试；加工错误 Alert 含 error_code | 抽屉内检索健康 degraded 标签 | 重试按钮反馈“重试失败/成功” |
| 6 | 加工任务页签 | 阶段映射、Progress、页数、计数、健康 | 表格 loading | `暂无加工任务` | `加载加工任务失败` + 重试 | degraded 标签 | 刷新可看到状态变化 |
| 7 | 场景设置 → Embedding 与解析运行时 | 展示当前 Profile、PDF 引擎、OCR 可用/并发、MinerU 未配置提示；表单回填当前配置 | Card loading / 刷新状态 | — | 加载失败 toast“加载 Embedding 配置失败”；保存失败 toast | 当前配置与知识库索引不一致时检索/健康会明确报 `embedding_profile_mismatch` | 保存成功 toast 提示需重建索引；写操作需 `ops.knowledge.manage` |
| 8 | 切换 Embedding 模型/维度后不重建 | — | — | — | 新文档入库/检索返回 `KNOWLEDGE_EMBEDDING_MISMATCH` 语义（前端 toast/健康原因） | 健康显示 `unavailable / embedding_profile_mismatch` | 提示“先重建索引” |
| 9 | 重建索引 | 确认弹窗 → “重建任务已入队”，任务页签出现 rebuild 任务 | 按钮 loading | — | 失败 toast/任务失败原因可见 | 重建前旧索引仍可用（临时 collection 校验后切换） | 成功后可看到索引 Profile/collection 变化 |
| 10 | 回退旧索引 | 确认弹窗说明切换回上一代 collection/profile → “已回退到上一代索引” | 按钮 loading | 无旧索引时按钮应禁用/提示不可用（代码按 has_previous 控制） | 失败 toast | 回退后检索正常 | 成功/失败 toast |
| 11 | 检索测试 | 输入问题执行 → 结果列表含 health 标签、来源“第 N 页”标签、章节/角色定位；hybrid 正常 | 执行按钮 loading | `无命中结果` 空状态 | `检索测试失败` toast（如索引不可用/模型不一致） | FTS 降级时显示 degraded 标签并仍返回向量结果（可临时用无效 `CQ_KB_FTS_PATH` 模拟，见 WP10 第 4 节） | 执行反馈与错误信息可见 |
| 12 | 文档/任务/切片操作反馈 | 所有操作均有成功/失败 message；无静默失败 | — | — | — | — | 记录未反馈/与后端状态不一致项（如有） |

> 建议用户按上表操作后把发现的展示/交互问题反馈，再决定是否开展 UI 修复；本轮按约束不做大规模 UI 改造。

## 7. 稳定性与生产准备结论（摘要，详见综合验收报告）

1. **已验证通过**：8 份混合真实样本并发连续入库（100.4s、1.98× 加速、计数一致）、幂等与重复执行、新版本切换与旧版本检索隔离、中断断点恢复（节省 3.26s、无重复切片）、失败不污染索引并可重试成功、FTS 降级 vector_only、PG 全链路（迁移、入库、检索、引用、失败重试、并发、中断恢复、删除清理、与 SQLite 一致性）。
2. **发现需修复/决策的缺陷与风险**：
   - ❌ `process_outbox` FTS 修复 SQL `ambiguous column name: id`（SQLite/PG 均存在，阻塞自动修复路径）；
   - ⚠️ `KNOWLEDGE_OCR_UNAVAILABLE` 等错误在 `process_ingest_run` 抛出 `RuntimeError` 而非统一返回失败结果，需明确后台任务重试/死信语义；
   - ⚠️ 重试 run 的 `attempt` 编号跳号（3/5 而非 2/3）；
   - ⚠️ 旧版本切片/向量/FTS 保留导致存储与索引随版本线性增长（本轮实测每次新版本 +26 切片/向量/FTS），需容量规划或旧版本清理策略；
   - ⚠️ 大型教材默认参数：`CQ_O5_KNOWLEDGE_MAX_PDF_PAGES=500` 拒绝 548 页真实教材、`CQ_KB_MAX_CHUNKS_PER_DOC=2000` 截断大型图文 DOCX（约 40% 内容）、DOCX 图片 OCR 默认开启导致约 18–47 分钟/本（收益低）；
   - ⚠️ PG 原始行时间类型差异与 XLSX table chunk kind 差异（非阻塞，建议统一）；
   - 人工点验待用户执行；UI 上传提示文案过时。
