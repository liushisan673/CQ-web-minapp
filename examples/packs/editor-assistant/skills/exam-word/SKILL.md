---
name: exam-word
description: 把初中物理组稿 JSON 生成标准 Word 试题文档，公式使用可编辑的 Word 原生 OMML 公式。
---

# 初中物理试题 Word 生成

本技能用于把已经审定的组稿内容生成 `.docx`，不负责代替组稿、命题和审稿。

## 何时使用

- 用户要求默认产出 Word 试题；
- 题目已经包含题干、答案、解析；
- 公式需要以 Microsoft Word 原生公式呈现；
- 需要使用 `templates/初中物理试题标准格式.docx` 的版式。

## 输入 JSON

写入工作区，例如 `output/exam-content.json`：

```json
{
  "title": "",
  "questions": [
    {
      "type": "choice",
      "number": 1,
      "difficulty": 0.85,
      "stem": "某金属块的质量为 $m$，体积为 $V$，密度 $\\rho$ 的表达式是（　　）",
      "options": [
        "$\\rho=mV$",
        "$\\rho=\\frac{m}{V}$",
        "$\\rho=\\frac{V}{m}$",
        "$\\rho=m+V$"
      ],
      "answer": "B",
      "solution": "由密度定义可知 $\\rho=\\frac{m}{V}$，故选 B。"
    }
  ]
}
```

要求：

- `type`：`choice` / `fill` / `calculation` / `experiment` / `comprehensive`
- `number`：题号
- `difficulty`：0.1—0.9
- `stem`：题干，可含 `$...$` 公式
- `figure`：可选，配图路径，通常为 `.jpg`；图片放在题干下方、选项上方，居中
- `figureWidth`：可选，图片宽度（cm），默认 13，范围 5—15
- 选择题必须有 4 个选项
- `answer`：答案
- `solution`：解析
- 默认不写 `title`，Word 正文只保留题目、答案、解析

## 配图

需要配图时，先使用 `make-textbook-figure` 生成黑白教材图并转成 JPG，再在题目 JSON 中写：

```json
{
  "type": "comprehensive",
  "figure": "output/声学综合题图.jpg",
  "figureWidth": 12
}
```

排版要求：

- 图放在题干下方、选项上方，水平居中。
- 宽度一般 8—13 cm；复杂图不超过 15 cm。
- 图宽不要超过版心。
- 不在图内写答案，不把解析写进图。
- 默认 JPG；也支持 PNG。
- 图与题干之间、图与选项之间留出适当间距，由脚本统一控制。

## 公式语法

只支持下列安全子集：

```text
\frac{分子}{分母}
\sqrt{内容}
^{上标}
_{下标}
\text{正体文字}
\alpha \beta \gamma \delta \Delta \epsilon \theta \lambda \mu \pi \rho \sigma \tau \phi \omega \Omega \eta
\times \cdot \div \pm \approx \le \ge \ne \infty \degree \rightarrow
```

示例：

```text
$\rho=\frac{m}{V}$
$s=vt$
$10^{-3}$
$\sqrt{2}$
$v=5\text{ m/s}
$10\ \Omega$   → 10 Ω
$
```

禁止：

- LaTeX 以外的复杂宏
- 图片公式
- 纯文本 `a/b` 分式
- 纯文本上下标

## 执行

先取得技能摘要中 `exam-word` 的**绝对目录**，再运行：

```bash
SKILL_DIR="<技能摘要中的 exam-word 绝对目录>"
AGENT_HOME="<系统提示中的 agent workspace 绝对路径>"
OUTPUT_DIR="output/${NANOBOT_SESSION_ID:-unknown}"
mkdir -p "$OUTPUT_DIR"
python "$SKILL_DIR/scripts/build_exam_docx.py" \
  --input "$OUTPUT_DIR/exam-content.json" \
  --output "$OUTPUT_DIR/初中物理_组稿_YYYYMMDD.docx" \
  --template "$AGENT_HOME/templates/初中物理试题标准格式.docx"
```

所有产出都放在 `output/<会话ID>/` 下，不要写到 `output/` 根目录。

不要假设当前项目目录里有 `skills/` 或 `templates/`；它们位于 agent workspace（安装目录）。

脚本输出绝对路径。必须检查文件存在后再回复用户。

## 输出检查

```text
[ ] 题号、题型、难度系数齐全
[ ] 选择题有 4 个选项
[ ] 每题有【答案】
[ ] 每题有【解答】
[ ] 公式为 OMML，分式为叠式
[ ] 配图存在且为 JPG/PNG
[ ] 配图位于题干下方、选项上方
[ ] 配图宽度不超过版心
[ ] 没有图片公式
[ ] 没有 LaTeX 源码
[ ] Word 已生成
```

如果脚本失败：

- 明确告诉用户失败原因；
- 不要把聊天里的文本假装成 Word；
- 不要覆盖已有文件。
