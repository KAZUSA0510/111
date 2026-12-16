# 系列科研图素材与风格统一 Skill

本包用于指导 AI 在给定已有图稿、指定素材和风格参考的情况下，实际生成风格统一的系列科研图，并保留科学文本、节点数量、连线关系和布局方向。新增或替换图稿继续读取同一素材映射与样式配置，而不是重新定义风格。

## 入口与组成

- `SKILL.md`：平台读取的主入口，包含完整执行流程和硬性质量门槛。
- `references/production-playbook.md`：生图/编辑提示词模板、参考图顺序和失败处理。
- `references/configuration.md`：科学清单、素材映射和样式配置字段说明。
- `references/delivery-checklist.md`：最终科学、视觉和文件核对表。
- `examples/`：明确标注为 example-only 的配置结构示例，不是测试案例结果。
- `scripts/audit_outputs.py`：合同/本地 `$ref`、结果字段、文件、SVG 可编辑结构、PNG 完整像素流、方向、节点和素材目标绑定审计。
- `scripts/render_svg.py`：从最终 SVG 生成真实 PNG 预览。
- `scripts/lint_submission.py`：文本文件类型、数量/大小、frontmatter、必交说明和明显凭证风险检查。
- `tests/`：只在临时目录创建测试图的可重复自测试。

## 平台运行输入与输出

运行时读取：

- `/input/case.json`，尤其是当前案例的 `output_contract`；
- 当前任务提供的 `task.md`；
- 输入目录中的图稿、素材与参考图；
- `environment/resources.yaml` 中声明的实际工具。

中间文件写入 `/app/work`，最终文件写入 `/app/output`。必须生成合同要求的实际图稿、可复用素材映射、样式配置和 `/app/output/result.json`。示例路径和字段只在没有明确合同规定时作为回退，不能覆盖案例要求。

平台挂载入口为 `/skills/weekly-skill/SKILL.md`。运行代理应先完整读取该文件，再按案例需要使用 references 和 scripts。

## 命令

审计运行结果：

```bash
python /skills/weekly-skill/scripts/audit_outputs.py \
  --case /input/case.json \
  --output /app/output \
  --spec /app/work/series_spec.json \
  --report /app/work/output_audit.json
```

从最终 SVG 渲染 PNG：

```bash
python /skills/weekly-skill/scripts/render_svg.py final.svg preview.png
```

也可指定 `--renderer rsvg-convert`、`inkscape`、`cairosvg` 或 `imagemagick`，并用 `--width`/`--height` 设置预览尺寸。脚本自动寻找已有后端，不自动安装软件；所有后端不可用时返回失败，不生成占位图。

本地检查提交包：

```bash
python scripts/lint_submission.py . --require-github
```

运行自测试：

```bash
python tests/test_audit_outputs.py
python tests/test_render_svg.py
python tests/test_lint_submission.py
```

审计、lint 和测试仅依赖 Python 标准库。真实 SVG 渲染需要 `rsvg-convert`、Inkscape、CairoSVG、ImageMagick 中至少一个；测试在没有渲染器时会跳过成功渲染用例，但仍检查损坏 SVG 不产生伪 PNG。

## 输入与输出的适用限制

- 适用于科学流程图、机制图、阶段图、带指定图标/素材的示意图及需要延续既有系列风格的新增/替换图。
- 不自行创造案例未给出的科学结论、实验数据或对象对应关系；不处理只要求“更高级”而没有内容源/样式依据的泛化美化。
- 生图模型可能误写科学文本、改变节点或漏用素材，因此含精确结构的交付必须经过源清单核对，必要时以可编辑 SVG 确定性修复。
- 自动脚本不能证明所有科学关系、美学质量或 SVG/PNG 视觉同版，最终仍须由运行代理查看实际图片。
- 对非 JSON Schema 形式的 `output_contract`，脚本只执行可识别检查，代理必须按合同手工逐项核对。
- 原始指定素材为光栅图时，是否可嵌入 SVG 由案例合同决定；整图光栅嵌入不等于可编辑矢量交付。

## GitHub 与最终提交

公开仓库应包含本 Skill 的源文件，便于评审直接打开 `SKILL.md` 和 `SUBMISSION.md`。最终提交目录根路径还必须有 `GITHUB_URL.txt`：第一行写无需登录即可访问的本作品 GitHub 仓库、目录或文件链接，第二行可选写包内相对路径（例如 `SKILL.md`）。

不要把 PNG、PDF、DOCX、压缩包、缓存、符号链接或任何凭证放入提交目录。测试生成的图像只存在于系统临时目录，不属于本包。
