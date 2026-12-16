# 最小调用示例（合成，不是正式案例）

本目录只演示输入与输出接口。所有论文、数值、图号和产物路径都以 `EXAMPLE` 标识，不能作为科研事实、正式测试答案或已生成文件的证据。

## 输入

- `case.example.json`：合成 case 标识、两页约束和一个 JSON Schema 形式的 `output_contract`。
- `evidence.example.json`：两个来源、任务元数据证据和一条合成结果证据。
- `slide_plan.example.json`：两页主张、bullets、一个示例视觉资产和分离备注。
- `result.example.json`：保留原契约字段的部分结果外形；明确未生成真实产物。

## 调用流程

在真实使用中，将示例路径替换为实际 PDF、模板和裁剪图，并由 Agent 阅读实际论文后重写所有主张与证据：

```bash
python scripts/ppt_skill.py init --input /input --work /app/work --output /app/output
python scripts/ppt_skill.py inspect-deck --source-deck /input/ACTUAL_TEMPLATE.pptx --report /app/work/deck_inventory.json
python scripts/ppt_skill.py build --plan /app/work/slide_plan.json --evidence /app/work/evidence.json --source-deck /input/ACTUAL_TEMPLATE.pptx --output /app/output/presentation.pptx --report /app/work/build_report.json
python scripts/ppt_skill.py render --deck /app/output/presentation.pptx --output-dir /app/output --preview-dir /app/output/previews
```

实际查看两张或全部渲染页并写 `visual_review.json` 后，再运行 `verify`。不要直接运行示例 JSON 后把其占位路径报告为真实输出。
