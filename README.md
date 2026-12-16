# Evidence-linked Paper to Academic PPT Skill

一个面向 Agent 的“论文转学术 PPT” Skill：从实际论文与模板/起始演示稿出发，生成主线清晰、逐页可追溯、可编辑且经过真实渲染检查的学术汇报。仓库只含 UTF-8 文本资源，不包含正式案例答案或预生成 PPT/PDF。

## 核心能力

- **论证重组**：以研究问题、核心方法、关键证据和限制组织页序，不机械复刻论文目录。
- **页级证据台账**：区分本文结果、方法、他人工作、示意图、限制与任务元数据；保留物理 PDF 页、图表/章节定位、短引、数值条件和资产哈希。
- **模板保真**：直接加载实际 PPTX，显式决定已有页保留/删除权限，使用真实母版、版式和占位符。
- **讲解备注分离**：备注记录口头解释、过渡和追问证据，而非复制页面文字。
- **交付核验**：导出 PDF 和逐页 PNG，检查页数、证据 ID、PPTX 完整性、备注、越界、字体和当前渲染哈希；最终状态由实际视觉复核决定。

## 目录

- `SKILL.md`：Agent 触发描述、执行契约与完整工作流。
- `scripts/ppt_skill.py`：输入清点、PDF 提取/渲染/裁剪、PPTX 构建、渲染与校验。
- `scripts/validate_skill_package.py`：提交包文本、大小、符号链接和凭证自检。
- `schemas/`：slide plan、证据台账和实际视觉复核的 JSON Schema。
- `references/`：质量门槛、异常处置和诚实降级规则。
- `examples/`：明确标注的合成最小接口示例，不是科研事实或正式案例结果。
- `SUBMISSION.md`：本题作品说明。
- `VALIDATION.md`：实际执行的合成回归测试、结果与证据边界。
- `GITHUB_URL.txt`：本题公开作品链接（提交时填写）。

## 依赖与适用条件

推荐 Python 3.10+、`python-pptx` 1.x、Pillow、`jsonschema`，以及 `pdftotext`、`pdfinfo`、`pdftoppm`、LibreOffice/soffice、fontconfig。科学事实不依赖这些工具自动推断：Agent 必须阅读实际材料并填写证据台账和 slide plan。

适用于有论文/研究材料，且需要生成或改编学术 PPT 的任务。若模板是实际起始 deck，题面必须说明允许编辑/保留的页面；若 PDF 加密、材料缺失或 Office 渲染不可用，Skill 会保存部分产物并报告限制，不伪造完成状态。

在允许安装依赖的环境中：

```bash
python -m pip install --target /app/work/pydeps python-pptx Pillow jsonschema
export PYTHONPATH=/app/work/pydeps:${PYTHONPATH:-}
```

## 调用方式

将本目录安装为 `/skills/weekly-skill` 后，由 Agent 读取 `SKILL.md`。主要命令为：

```bash
SKILL=/skills/weekly-skill
python "$SKILL/scripts/ppt_skill.py" init --input /input --work /app/work --output /app/output
python "$SKILL/scripts/ppt_skill.py" inspect-deck --source-deck ACTUAL.pptx --report /app/work/deck_inventory.json
python "$SKILL/scripts/ppt_skill.py" extract-pdf --pdf ACTUAL.pdf --out /app/work/paper
# Agent 阅读实际文本/页面，创建 evidence.json 与 slide_plan.json。
python "$SKILL/scripts/ppt_skill.py" build --plan /app/work/slide_plan.json --evidence /app/work/evidence.json --source-deck ACTUAL.pptx --output /app/output/presentation.pptx --report /app/work/build_report.json
python "$SKILL/scripts/ppt_skill.py" render --deck /app/output/presentation.pptx --output-dir /app/output --preview-dir /app/output/previews
# Agent 实际查看 PNG，记录 visual_review.json。
python "$SKILL/scripts/ppt_skill.py" verify --case /input/case.json --plan /app/output/slide_plan.json --evidence /app/output/evidence_map.json --deck /app/output/presentation.pptx --constraints /app/work/constraints.json --output-dir /app/output --report /app/output/verification_report.json
```

完整参数见 `python scripts/ppt_skill.py <subcommand> --help`。

## 输出约定

运行时产物写入 `/app/output`：可编辑 PPTX、真实 PDF/PNG、最终 slide plan、证据映射、输入来源与哈希、运行/修改记录、视觉复核、自动验证报告以及含原始 `output_contract` 全部字段和 `case_id` 的 `result.json`。中间文件写入 `/app/work`。

## 限制

- 脚本验证证据链接和文件结构，不自动证明科学解释正确；必须回查原文。
- 文本溢出检测是启发式预警，真实视觉检查不可省略。
- 论文图片嵌入后仍属于图片；页面标题、要点、来源行和备注保持可编辑，不宣称论文数据图已转换为可编辑矢量图。
- 通用自动布局不能覆盖所有特殊模板；复杂版式需根据 `inspect-deck` 的占位符和坐标在 plan 中显式指定。
- 本地合成示例只验证接口，不构成相对基础 Agent 的质量或效率增益证据。正式效果由平台固定案例对照评估。

## 维护与贡献

修改工作流时同步更新 `SKILL.md`、JSON Schema、示例和本说明。新增规则应能用实际输入复跑，并保留失败路径。发布前运行：

```bash
python scripts/validate_skill_package.py --root .
```

不得提交真实账号凭证、API Key、符号链接、缓存或二进制 Office/PDF 文件。
