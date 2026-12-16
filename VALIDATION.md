# 本地合成验证记录

验证日期：2026-12-16。以下测试只使用临时生成的合成材料，不包含组织方固定案例、白板或正式答案。临时 PPTX/PDF/PNG 不进入提交包，以符合 text-only 限制。

## 环境

- Python 3.12.4
- `python-pptx` 1.0.2
- Pillow 12.2.0
- `jsonschema` 4.25.1
- LibreOffice 24.2.7.2
- Poppler `pdftotext` 24.02.0

## 已执行测试

| 测试 | 实际结果 | 覆盖点 |
|---|---|---|
| 模板示例页删除后新建两页 | 完成 PPTX、PDF 和两张 PNG；最终 0 failures。一个 notes theme 新增警告经 XML diff 核查后显式接受 | 输入哈希、PDF 文本/页渲染、图件裁剪、真实母版、备注、导出与契约 |
| 图件错误裁剪后修复 | 首次实际看图发现坐标标题被裁掉；改用完整源页，重新构建和渲染后坐标轴、单位与图例可见 | 真实视觉检查不能由 XML 检查替代；change log 保留修复 |
| 起始 deck 编辑/保留/插入 | 最终 `verify` 为 `pass`，0 failures、0 warnings | 编辑原第 1 页、原样保留原第 2 页、选择性删除原第 3 页、新页插入最终第 2 页 |
| 保留页一致性 | 源保留页与最终第 3 页的形状文本及备注比较均为 `True`；构建报告中的 `source_xml_unchanged=true` | 防止以新建 deck 冒充起始 deck 改编 |
| 旧内容清理与页序 | 失效形状 `StaleClaim` 不存在；最终标题顺序为编辑页、插入页、保留页 | 防止旧科学主张混入和插入错位 |
| 陈旧视觉复核 | 旧 PPTX 哈希导致 `verify=fail`，`result.status` 自动由 `complete` 降为 `partial` | 防止把上一轮视觉复核套用到新 deck |
| 非法动作矩阵 | `action=new` 同时携带 `slide_index` 被拒绝，未生成目标 PPTX | 防止误编辑已有页 |
| 组合式输出契约 | `allOf` 与本地 `$ref` 均返回空字面字段清单，不把组合关键字当作结果字段；通用附加属性保守跳过 | 防止合法组合 Schema 永远无法通过 |
| Blank 版式 | 无标题占位符页面生成可编辑命名标题框，`deck_title` 能读回完整标题 | 防止正确页面因版式无标题占位符被误判 |
| 多个乱序插入请求 | 计划中先声明 `insert_at=3`、后声明 `insert_at=2`，最终分别位于第 3、2 页；保留页位于第 4 页 | 防止中间页序偏移被回写位置掩盖 |
| 过期构建报告 | `build_report.output_sha256` 与当前 deck 不一致时，保留页/模板检查为 `fail`，结果被降级 | 防止构建后未授权修改绕过保真检查 |
| 严格输出契约 | `additionalProperties:false` 初始化结果仅含 `case_id/status/deck`；真实 JSON Schema 校验能检出额外字段 | 防止通用字段破坏原契约 |
| 空文本 PDF | 返回 `partial`，`failure_class=text_layer_missing_or_low_coverage`，非空白字符数为 0 | 触发 OCR/限制路径，不虚报提取成功 |
| 提交包静态检查 | 通过；仅缺待用户公开仓库后填写的 `GITHUB_URL.txt` | UTF-8、文件数/大小、JSON/Python 语法、frontmatter、凭证和符号链接 |

## 边界

这些结果证明所列合成接口和失败路径按预期运行，不证明对所有论文、模板或字体组合都可靠，也不构成相对基础 Agent 的科学质量、效率或分数增益。正式效果仍由平台在三个固定案例上比较基础 Agent 与加载 Skill 的 Agent。
