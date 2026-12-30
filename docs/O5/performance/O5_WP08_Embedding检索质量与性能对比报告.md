# O5_WP08 Embedding 检索质量与性能对比报告

> 阶段：O5 WP08（MiniLM vs BGE-small-zh-v1.5，真实教材语料 + 真实组件）
> 日期：2026-12-30
> 结论数据：`docs/O5/performance/data/wp08_minilm.json`、`wp08_bge.json`、`wp08_summary.json`、`wp08_questions_annotated_minilm.json`、`wp08_questions_annotated_bge.json`
> 说明：本阶段只给出正式切换建议，**未修改默认 Embedding 配置**，未修改业务代码。

## 1. 结论摘要

1. 在**完全相同**的真实语料（沪科版 548 页 PDF + 北师大版 DOCX，共 6,356 个切片）、相同 Chunker 配置（260/330/40）、相同 51 个人工标注问题、相同 TopK=10 / candidate_k=30 / RRF k=60 条件下：
   - **纯向量检索**：MiniLM 几乎不可用（Recall@1=0%、Recall@5=1.96%、Recall@10=3.92%、MRR@10=0.0074）；BGE-small-zh-v1.5 为 Recall@1=29.41%、Recall@5=56.86%、Recall@10=68.63%、MRR@10=0.4093。
   - **现有混合检索（BM25 + 向量 + RRF k=60）**：MiniLM 为 Recall@5=37.25%、Recall@10=58.82%、MRR@10=0.1955；BGE-small-zh-v1.5 为 Recall@1=37.25%、Recall@5=64.71%、Recall@10=88.24%、MRR@10=0.4960。
   - 相对 MiniLM，BGE 在混合检索下 **Recall@1 +35.29pp、Recall@5 +27.46pp、Recall@10 +29.42pp、MRR@10 +0.3005、Top1 命中率 +35.29pp**；纯向量下提升更大（Recall@5 +54.90pp）。
2. 推荐：**中文教育教材检索默认切换为 `BAAI/bge-small-zh-v1.5`（512 维、cls、query 前缀）并保留现有混合检索（hybrid）**；不建议使用纯向量模式（BGE 纯向量 Recall@10 68.63% 显著低于混合 88.24%）。切换为正式建议，需运营按知识库执行「重建索引」后生效，不自动修改用户当前默认配置。
3. 性能代价：BGE 单条 Query 平均总耗时 145.98 ms（混合，P95 224.96 ms），MiniLM 99.65 ms（P95 123.03 ms）；BGE 入库约慢 1.2–1.6 倍（整本 PDF 入库 104.91s vs 88.46s；DOCX 286.66s vs 179.49s），峰值内存（来自修复后的 WP09/WP10 实测）单任务约 1.25–1.55 GB、并发 2 任务约 1.96 GB。综合质量提升，推荐接受该资源成本，但部署前需按并发规模评估内存。

## 2. 测试环境与模型配置

- 环境：Windows 11 / Intel Core Ultra 5 225（10 核）/ 15.38 GB 内存 / Python 3.14.6 / onnxruntime 1.32.0 / chromadb 1.5.9 / CPU 推理；参数详见 `test_config.json` 与 WP07 报告。
- 模型配置（两模型分别独立进程、独立工作目录，真实入库到各自真实 SQLite + Chroma + FTS5）：

| 项 | MiniLM | BGE-small-zh-v1.5 |
|---|---|---|
| Profile | `local_onnx:all-MiniLM-L6-v2:384:sentence-transformers/all-MiniLM-L6-v2` | `local_onnx:BAAI/bge-small-zh-v1.5:512:bge-small-zh-v1.5` |
| 维度 / 池化 | 384 / mean | 512 / cls |
| max_tokens / query 前缀 | 256 / 无 | 512 / `为这个句子生成表示以用于检索相关文章：` |
| 权重目录 | `products/cangqing/deploy/models/all-MiniLM-L6-v2/onnx`（90.4 MB） | `.runtime/models/bge-small-zh-v1.5/onnx`（94.85 MB） |
| 确定性 / L2 范数 | 确定性一致 / 1.0 | 确定性一致 / 1.0 |

- 语料入库：真实 PDF（`CQ_KB_OCR_IMAGES=0` 只影响 DOCX；PDF 原生 + 3 个稀疏页 RapidOCR）与真实 DOCX（内嵌图片提取入库、图片 OCR 关闭，图片 OCR 抽样在 WP09 单独实测；`CQ_KB_MAX_CHUNKS_PER_DOC=20000`）。两模型语料切片数完全一致：**PDF 1,569 + DOCX 4,787 = 6,356 切片**（`text=3,786`、`figure=2,482`、`table=84`、`caption=4`）；Chroma 向量数 = FTS 行数 = 6,356，与 DB 切片数一致、无重复向量。

## 3. 入库性能（真实组件，单进程；两模型同机同配置；入库期间未捕获有效 RSS，见第 8 节说明）

| 指标 | MiniLM | BGE-small-zh-v1.5 |
|---|---|---|
| PDF 548 页加工耗时（含解析+OCR 3 页+切片+Embedding+Chroma+FTS） | 88.46 s | 104.91 s |
| PDF 切片数 | 1,569 | 1,569 |
| PDF 单位切片耗时（总耗时/切片） | ≈56.4 ms/切片（含解析/索引） | ≈66.9 ms/切片（含解析/索引） |
| DOCX 加工耗时（OCR 关闭，含 4,787 切片） | 179.49 s | 286.66 s |
| DOCX 切片数 | 4,787 | 4,787 |
| 两文件连续入库总墙钟（wall） | 269.83 s | 393.27 s |
| 两文件入库进程 CPU 时间 / 平均 CPU | 1,646.16 s / 610.1% | 2,627.39 s / 668.1% |
| 模型纯推理吞吐（真实切片 96 条，batch=32） | 39.41 切片/s，25.37 ms/切片 | 22.71 切片/s，44.03 ms/切片 |
| 长文本 1,800 字单条推理 | 0.029 s（截断到 256 token） | 0.078 s（截断到 512 token） |
| 单条短查询 Embedding（20 次） | 平均 34.57 ms，P50 26.71，P95 68.31 | 平均 50.43 ms，P50 45.65，P95 79.92 |
| 入库峰值内存（修复后实测，见 WP09/WP10） | 未单独捕获（见第 8 节） | 单任务约 1,549 MB（WP10 resume），解析阶段 536–594 MB（WP09）；并发 2 峰值 1,956 MB（WP10 稳定性） |

> 说明：DOCX 加工耗时包含 2,354 个图片资产写盘（WP09 实测资产保存约 55.33s）、4,787 切片 Embedding、Chroma 写入与 FTS 索引。入库阶段耗时按单文件完整流水线统计，不与“单切片推理耗时”混比。

## 4. 检索质量对比（51 题，人工标注真值；正序+逆序两轮，质量取两轮更优 rank，耗时取全部样本）

指标定义：Recall@k = 前 k 条结果中是否命中任一标注相关 chunk（每题相关 chunk 集合由证据片段匹配，非模型生成）；MRR@10 = 首个相关结果倒数排名（未命中记 0）；Top1 命中率 = Recall@1；章节/页码/角色命中率 = 前 5 条结果中任一结果的 `source.chapter_path` 含期望章节、`page_start/page_end` 覆盖期望页、`content_role`（或 table/figure kind）匹配期望角色。

### 4.1 纯向量模式（mode=vector）

| 指标 | MiniLM | BGE-small-zh-v1.5 | 差值（BGE−MiniLM） |
|---|---|---|---|
| Recall@1 / Top1 命中率 | 0.00% | 29.41% | +29.41pp |
| Recall@3 | 0.00% | 45.10% | +45.10pp |
| Recall@5 | 1.96% | 56.86% | +54.90pp |
| Recall@10 | 3.92% | 68.63% | +64.71pp |
| MRR@10 | 0.0074 | 0.4093 | +0.4019 |
| 正确章节命中率@5 | 11.76% | 66.67% | +54.91pp |
| 正确页码命中率@5 | 3.92% | 43.14% | +39.22pp |
| 正确内容角色命中率@5 | 82.35% | 92.16% | +9.81pp |

### 4.2 现有混合检索模式（mode=hybrid：BM25 + 向量 + RRF k=60）

| 指标 | MiniLM | BGE-small-zh-v1.5 | 差值（BGE−MiniLM） |
|---|---|---|---|
| Recall@1 / Top1 命中率 | 1.96% | 37.25% | +35.29pp |
| Recall@3 | 29.41% | 50.98% | +21.57pp |
| Recall@5 | 37.25% | 64.71% | +27.46pp |
| Recall@10 | 58.82% | 88.24% | +29.42pp |
| MRR@10 | 0.1955 | 0.4960 | +0.3005 |
| 正确章节命中率@5 | 62.75% | 72.55% | +9.80pp |
| 正确页码命中率@5 | 29.41% | 47.06% | +17.65pp |
| 正确内容角色命中率@5 | 86.27% | 90.20% | +3.93pp |

> 关键观察：MiniLM 纯向量几乎无法命中中文语义（Recall@5 1.96%），混合模式将其 Recall@10 拉高到 58.82% 主要依靠 BM25 关键词路；BGE 在向量路就能提供有效语义召回（纯向量 R@10 68.63%），混合后达到 88.24%，**向量 + 关键词两路互补明显**。两模型 hybrid 下章节/页码命中率都不高，主要受 WP09 解析质量影响（PDF 章节标题误判、标题块不进入 chunk 正文、DOCX 无章节/页码），不是单纯的 Embedding 问题。

### 4.3 分文档/分题型（hybrid）

| 子集 | 题数 | MiniLM R@1 / R@5 / R@10 / MRR | BGE R@1 / R@5 / R@10 / MRR |
|---|---|---|---|
| PDF（沪科版） | 36 | 2.78% / 33.33% / 61.11% / 0.1943 | 36.11% / 63.89% / 88.89% / 0.4856 |
| DOCX（北师大版） | 15 | 0.00% / 46.67% / 53.33% / 0.1984 | 40.00% / 66.67% / 86.67% / 0.5211 |
| concept_definition | 22 | 0.00% / 27.27% / 54.55% / 0.1604 | 36.36% / 63.64% / 90.91% / 0.4793 |
| knowledge_explain | 8 | 0.00% / 37.50% / 50.00% / 0.2083 | 25.00% / 50.00% / 100.00% / 0.3974 |
| formula | 9 | 0.00% / 11.11% / 44.44% / 0.0827 | 11.11% / 44.44% / 66.67% / 0.2583 |
| table_data | 5 | 0.00% / 60.00% / 80.00% / 0.2500 | 80.00% / 100.00% / 100.00% / 0.9000 |
| example_locate | 4 | 0.00% / 100.00% / 100.00% / 0.3208 | 50.00% / 100.00% / 100.00% / 0.6875 |
| chapter_locate | 2 | 0.00% / 50.00% / 50.00% / 0.2500 | 50.00% / 50.00% / 50.00% / 0.5000 |
| cross_chapter | 1 | 100% / 100% / 100% / 1.0 | 100% / 100% / 100% / 1.0 |

## 5. 检索性能指标

### 5.1 端到端检索（51 题 × 2 轮 = 102 次；同机同进程，预热后测量）

| 模式 | 指标 | MiniLM | BGE-small-zh-v1.5 |
|---|---|---|---|
| vector | 总耗时 平均 / P50 / P95 | 44.70 / 42.44 / 59.81 ms | 73.00 / 70.80 / 92.14 ms |
| vector | 向量路径（Embedding+Chroma+加载切片） | 42.60 / 40.64 / 57.68 ms | 70.89 / 68.56 / 89.25 ms |
| vector | 关键词路径 | 0（未启用） | 0（未启用） |
| vector | RRF/融合及其他开销（elapsed−vector−keyword） | 2.10 / 1.89 / 2.32 ms | 2.11 / 1.83 / 3.38 ms |
| hybrid | 总耗时 平均 / P50 / P95 | 99.65 / 96.90 / 123.03 ms | 145.98 / 132.05 / 224.96 ms |
| hybrid | 向量路径（含查询 Embedding） | 45.28 / 43.50 / 65.04 ms | 84.62 / 74.59 / 144.19 ms |
| hybrid | 关键词路径（FTS5/BM25） | 52.12 / 50.61 / 66.39 ms | 58.67 / 54.84 / 84.94 ms |
| hybrid | RRF 融合及其他开销 | 2.26 / 1.98 / 4.14 ms | 2.69 / 1.97 / 6.27 ms |

### 5.2 组件单独计时（真实调用，51 条 Query 各 1 次）

| 组件 | MiniLM 平均 / P95 | BGE 平均 / P95 |
|---|---|---|
| `embed_query`（单条查询向量化，含加载后预热态） | 16.72 / 26.85 ms（2026-12-30 实测于 vector 模式，见 `wp08_minilm.json`） | 46.28 / 76.66 ms（`wp08_bge.json`） |
| Chroma `search`（top_k=30，6,356 向量集合） | 13.22–13.69 / 15.9–16.3 ms | 15.29–15.52 / 17.0–19.5 ms |
| FTS5 `keyword_index.search`（top_k=30） | 16.33–20.47 / 22.7–33.8 ms | 20.47–23.41 / 28.2–34.2 ms |
| Reranker | 未启用（`rerank.enabled=false`），未实测 | 同左 |

> 说明：上表 `embed_query` 在 vector/hybrid 两个模式各采样 51 次，均值略有差异（MiniLM 16.72/17.23 ms；BGE 46.28/50.96 ms），表内取 vector 模式均值。`vector_path_ms` 包含 `embed_query + Chroma 搜索 + 回表加载切片`，因此大于两个单独计时之和的简单相加是合理的（还有 DB 读取与校验）。

## 6. 语义质量分析（结合真实成功/失败案例）

1. **同义表达/改写**：如 `PDF-DEF-03`“表示物体振动快慢的物理量叫什么？它的单位是什么？”（未出现“频率”二字）BGE 混合 Top1 命中第 54 页“频率（frequency）…单位是赫兹”；`PDF-DEF-06`“光折射时遵循哪些规律？”BGE Top1 命中第 83 页。BGE 对同义改写的语义匹配明显优于 MiniLM（后者主要靠 BM25 词面命中）。
2. **教材术语召回**：精确术语/定义题（concept_definition 22 题）BGE 混合 R@10=90.91%、MRR=0.4793；MiniLM 混合 R@10=54.55%、MRR=0.1604。表格数据题 BGE 混合 Top1 命中率 80%（4/5），如“停车距离表中 45 km/h 对应的停车距离”Top1 命中（DOCX 表格 chunk）；MiniLM Top1 为 0%。
3. **题干与答案错误关联**：真实样本无“参考答案”版块，无法构造答案定位真值；例题定位 `example_locate` BGE 混合 R@5=100%、MRR=0.6875（Top1 命中 2/4），MiniLM R@5=100% 但 Top1 命中 0、MRR=0.3208。BGE 更能把“例题”角色块排到前面；但 chunk 的 `content_role=example` 识别依赖标题/正文前缀，2/4 例题的定位仍落在同页普通文本块上。
4. **章节相似但语义不同混淆**：失败案例如 `PDF-DEF-09`“牛顿第一定律的内容是什么？”BGE 混合 Top1 为“第十二章 欧姆定律”片段（rank 6 才命中第 170 页正确 chunk）；`PDF-DEF-14`“欧姆定律的内容是什么？”Top1 同样落在错误章节片段（rank 7）。原因混合了（a）PDF 章节标题误判导致 `chapter_path` 污染（WP09 失败样本 F-PDF-HEADING，仅 6.89% 块章节前缀有效），（b）相似“定律/公式”语篇的语义混淆。说明检索质量不仅取决于模型，也依赖解析章节质量。
5. **数学符号与专业术语**：公式题 `formula` BGE 混合 R@5=44.44%、R@10=66.67%、MRR=0.2583，MiniLM R@5=11.11%、R@10=44.44%、MRR=0.0827。失败案例 `PDF-FORM-03`“压强的计算公式用符号怎么表示？”两模型均未命中（rank None）：原 PDF 分式抽取为 `p = S F`（应为 p=F/S），真值片段 `p=SF` 虽存在于文本但顺序失真，语义/词面均受损；`PDF-FORM-05`“机械功的定义”因段落在“力”与“物体”之间被版面拆开，两模型均未命中。公式/上下标问题需 MinerU 或专门公式保留策略。
6. **长文本与短文本**：统一 Chunker（260/330 字）下，BGE（512 token）可完整容纳切片+上下文头，MiniLM（256 token）对较长切片会被截断（长文本 1,800 字推理 0.029s 为截断后耗时），这放大了 MiniLM 语义损失；同时 BGE 长文本单条推理 0.078s（512 token）仍是 CPU 可接受量级。
7. **跨教材重复内容的判定口径影响**：两本教材知识重叠（如都讲“平面镜成像/声音/密度”），BGE 若干“未命中”的 Top1 实际是**另一本教材中语义正确的同一知识点**（如 `PDF-EX-01` Top1 命中 DOCX 中“声音是由物体振动产生”的同义段落，但按严格真值（指定 PDF 页码/证据片段）记为 rank 8）。因此本报告 Recall 为**严格来源定位口径**，真实教学问答可用性会高于该数字；建议后续补充“跨书同义命中”人工复核指标。

## 7. 典型成功与失败案例

### 7.1 典型成功案例（BGE 混合 Top1 命中，MiniLM 未 Top1）

| question_id | 题型 | 问题 | MiniLM rank | BGE rank | BGE Top1 来源 |
|---|---|---|---|---|---|
| PDF-DEF-01 | concept_definition | 什么是参照物？ | 4 | 1 | 第 21 页，第一章 |
| PDF-DEF-11 | concept_definition | 物理学中压强的定义是什么？ | 8 | 1 | 第 191 页，第八章 |
| PDF-DEF-12 | concept_definition | 什么是机械效率？ | 2 | 1 | 第 279 页，第十一章 |
| PDF-FORM-06 | formula | 功率是怎样定义的？ | 7 | 1 | 第 246 页，第十章 |
| PDF-DEF-03 | concept_definition | 表示物体振动快慢的物理量叫什么？它的单位是什么？ | 2 | 1 | 第 54 页，第二章 |
| PDF-CH-02 | chapter_locate | “快与慢”是第一章的第几节，内容在哪一页？ | 2 | 1 | 第 24 页，第一章 |
| DOCX-EXAMPLE-02 | example_locate | 大连湾海底隧道例题中设计速度是多少？ | 3 | 1 | DOCX 段落 1608，例题块 |

> 说明：`wp08_summary.json` 的 `cases` 保存了 51 题两模型 rank 与 Top1 预览；BGE Top1 命中且 MiniLM 未 Top1 的题目共 18 题。

### 7.2 典型失败案例（BGE 混合 rank >5 或未命中，共 18 题中的代表）

| question_id | 题型 | 问题 | BGE rank | BGE Top1 情况 | 原因归类 |
|---|---|---|---|---|---|
| PDF-CH-01 | chapter_locate | 沪科版物理第一章的章名是什么？ | 未命中 | 命中 DOCX 封面/无页码块 | 章节标题块不进入 chunk 正文 + 跨教材同内容；章节路径污染 |
| PDF-EX-01 | knowledge_explain | 声音是由什么产生的？ | 8 | Top1 为 DOCX 中同义内容（按严格真值未计命中） | 跨教材同义命中；严格来源判定 |
| PDF-DEF-05 | concept_definition | 平面镜成像时像与物体的大小和位置有什么关系？ | 6 | Top1 为 DOCX 中同义句 | 跨教材同义命中；PDF 解析文本/排版 |
| PDF-DEF-08 | concept_definition | 密度是怎样定义的？ | 7 | Top1 为密度应用/测量段落 | 语义相近段落混淆 + 密度公式分式拉平 |
| PDF-DEF-09 | concept_definition | 牛顿第一定律的内容是什么？ | 6 | Top1 为“第十二章 欧姆定律” | 章节相似/章节路径污染 |
| PDF-FORM-03 | formula | 压强的计算公式用符号怎么表示？ | 未命中 | 第 191 页压强定义段落 | 分式版面丢失（`p = S F` 顺序错误） |
| PDF-FORM-04 | formula | 阿基米德原理的表达式是什么？ | 6 | 第 227 页标题/引入段（非公式段） | 公式符号/分式与上下文拆分 |
| PDF-FORM-05 | formula | 物理学中机械功是怎样定义的？ | 未命中 | 机械功定义附近片段 | 段落跨行/版面拆分导致证据片段不在同一 chunk |
| PDF-EX-04 | knowledge_explain | 同种液体内部的压强随深度如何变化？ | 7 | 液体压强引入段 | 语义相近段落排序；公式结论段拆分 |
| PDF-EX-05 | knowledge_explain | 浸没在液体中的物体什么时候上浮、什么时候下沉？ | 10 | 浮力引入段 | 语义分散 + 章节/页码定位弱 |
| PDF-DEF-14 | concept_definition | 欧姆定律的内容是什么？ | 7 | “第十二章 1 欧姆定律”标题类片段 | 标题/正文分离 + 章节误判 |
| DOCX-DEF-03 | concept_definition | 音调是由什么决定的？ | 5 | 音调相关片段排序偏后（MiniLM rank 2） | DOCX 表格/图片块占比高（2,482/4,787）导致图块与文本块竞争排序；MiniLM 在该题靠 BM25 词面更好 |

> 补充：PDF 4 道 `table_data` 题 BGE 混合 4/5 Top1 命中（表 2-1、表 5-2、表 10-1 等），但 `content_role=table` 角色命中依赖 chunker 角色元数据；PDF 解析没有 table 块（见 WP09），表格仅以段落文本+关键词命中，严格 role 命中率受限。

## 8. 模型差异分析与推荐配置依据

1. **核心差异在中文语义能力**：MiniLM 是英文通用小模型（384 维/mean/256 token），中文语义向量几乎无区分度（纯向量 R@1=0、R@5=1.96%）；BGE-small-zh-v1.5 针对中文检索训练（512 维/cls/query 前缀/512 token），纯向量即可达到 R@5=56.86%，与 BM25 混合后 R@10=88.24%。
2. **混合检索是必需项**：两种模型 hybrid 都显著优于纯 vector（BGE R@10 68.63%→88.24%；MiniLM 3.92%→58.82%）；原因是教材包含大量专有名词/公式/表格数字，BM25 关键词路对精确词面（“750 W”“14591423”“参照物”）贡献明显。坚持冻结架构的「BM25 + 向量 + RRF k=60」不变。
3. **成本**：BGE 查询延迟约 MiniLM 的 1.46 倍（145.98 vs 99.65 ms 均值），入库慢约 19%（PDF）至 60%（DOCX）；推理吞吐 22.71 vs 39.41 切片/s；主要消耗在 512 token 长度与 CLS 池化。对教育教材场景（查询延迟 <225 ms P95、单文件 1–5 分钟入库）可接受；CPU 优先部署需控制并发（`CQ_BACKGROUND_JOB_CONCURRENCY=2` 时峰值内存约 1.96 GB）。
4. **推荐配置**：
   - Embedding：`provider=local_onnx`、`model=BAAI/bge-small-zh-v1.5`、`dimension=512`、`pooling=cls`、`max_tokens=512`、`query_prefix=为这个句子生成表示以用于检索相关文章：`、`model_version=bge-small-zh-v1.5`、`model_dir` 指向部署目录（当前 `.runtime/models/bge-small-zh-v1.5/onnx`，正式环境需部署到部署目录）。
   - 检索：保持 `mode=hybrid`、`rrf_k=60`、`top_k` 按产品默认（本轮评测 10）、`candidate_k=30`。
   - Chunker：当前按模型自适应或统一 260/330 均可；切换模型后**必须对每个知识库重建索引**（系统已有 profile 一致性拦截与临时 collection 校验切换/回退机制）。
   - 不切换默认配置：本轮仅建议，未修改任何默认配置/代码；是否上线切换、切换窗口由用户决定。

## 9. 测试完整性与限制说明

- 本轮仅对比 MiniLM 与 BGE-small-zh-v1.5；BGE-M3 未加载/未测；未测其他 reranker（`rerank.enabled=false`，未测其耗时与收益）。
- **WP08 两次运行的进程内存采样未记录到有效值**：`wp08_*.json` 的 `ingestion_resources.peak_rss_mb` 为 0（运行时 harness `current_rss_mb()` 的 ctypes 声明缺陷，已修复）；CPU 统计有效；本报告第 1/3 节中的内存数字来自修复后 WP09/WP10 实测，非 WP08 运行值，已在该 JSON 中加注说明。
- 语料中 DOCX 图片 OCR 关闭（2,482 个 figure 切片正文为 `[图片]` 或图注文字），图片内文字对检索的贡献未纳入本轮；图像 OCR 在 WP09 做 40 张真实抽样实测。
- 真值判定为严格来源定位口径（指定教材/页/证据片段），两本教材同内容重叠会导致部分命中被判定为 miss（见第 6.7 节）；建议后续增加跨书同义命中复核。
- 问题集规模 51 题、单一标注者；未按学科（物理之外）覆盖；结论外推需补充样本。
- 检索质量受解析质量影响（章节 attribution 6.89%、DOCX 无章节/页码），已在 WP09 报告中单列并需在第三阶段修复。

## 10. 交付物

- 脚本：`products/cangqing/service/benchmarks/o5_perf/wp08_retrieval_eval.py`（`minilm` / `bge` / `summarize`）
- 数据：`docs/O5/performance/data/wp08_minilm.json`、`wp08_bge.json`、`wp08_summary.json`、`wp08_questions_annotated_minilm.json`、`wp08_questions_annotated_bge.json`
- 日志：`docs/O5/performance/logs/run_console_outputs.txt`（含两次运行终端输出）
