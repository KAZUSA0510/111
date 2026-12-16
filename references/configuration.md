# 配置与映射字段说明

案例合同规定的文件名和字段始终优先。本说明用于合同只要求“可复用映射和样式配置”而未规定具体结构的情况。

## series_spec.json：运行时科学清单

此文件位于 `/app/work`，是生成与验收依据，不必作为最终结果交付，除非合同要求。顶层应记录合同解析后的 `asset_mapping_path` 和 `style_config_path`，供新增/替换图及审计脚本读取；若使用本 Skill 的回退配置结构，可设 `validate_asset_hashes`、`validate_style_config` 和 `validate_binding_targets` 为 `true`，启用来源、样式字段及 node/stage/object 绑定检查。

每张 figure 建议包含：

- `figure_id`：与案例一致的稳定 ID；
- `operation`：`preserve`、`restyle`、`replace` 或 `add`；
- `source_path`：真实输入路径；
- `svg`、`png`：合同要求的最终输出路径；
- `orientation`：`landscape`、`portrait`、`square`，或案例给出的明确方向；
- `node_ids`、`node_count`：科学节点及其预期数量；
- `preserve_text`：需要逐字保留的文本数组；
- `relations`：连线起止、方向和分组的自然语言或结构化记录；
- `asset_counts`：以 `asset_id` 为键的预期实例数。

最终 SVG 中每个语义节点用唯一 `data-node-id` 标记，每个指定素材实例用 `data-asset-id` 标记。这些属性不显示在图面上，但能让审计脚本检查数量。不得把普通装饰元素计为科学节点。

## asset_mapping.json：素材到图稿/阶段的绑定

顶层包含 `schema_version`、`case_id`、`series_id`、`assets` 和可选 `style_references`。

每个 `assets` 元素至少包含：

- `asset_id`：案例给定 ID；无 ID 时使用稳定、可读且不冲突的 ID；
- `source_path` 与 `sha256`：真实来源及文件摘要；
- `object`：素材代表的科学对象，不自行扩展含义；
- `kind`：如 `image`、`icon`、`object_rendering`；
- `bindings`：一个或多个绑定，每项写明 `figure_id`、`stage_id`/`node_id`/`object` 和 `instance_count`；
- 可选 `approved_master`：记录已经确认并统一风格的素材母版路径、SHA-256、格式及来源；各绑定可再记录 `transform`（位置、等比缩放、旋转）或 SVG `symbol_id`，避免同系列重复画出不同版本。

`style_references` 单独记录风格来源，避免把参考图误用为内容素材。若同一素材用于多个阶段，就写多个明确绑定，而不是只写“全套图使用”。

## style_config.json：全系列唯一样式源

顶层包含 `schema_version`、`case_id`、`series_id`、`reference_figure_id` 和最终实际采用的规则：

- `canvas`：背景、方向规则、边距；
- `palette`：语义角色到 HEX/明确色彩值的映射；
- `typography`：实际字体族、回退字体、字号、字重、行距、对齐；
- `shape`：填充、描边、线宽、圆角、阴影；
- `icons`：画法、母版/素材规则和缩放；
- `connectors`：线型、箭头、线端和标签位置；
- `layout`：对齐、间距、标题和图例规则；
- `exceptions`：案例明确要求的局部例外；
- `sources`：每类规则的来源（`explicit`、`reference` 或 `default`）。

颜色不要只写“蓝色”，字体不要只写“无衬线”，而要记录最终实际值。若某值无法从输入确认，应记录实际采用的回退值及 `default` 来源。新增图读取该文件，不在提示词中另造一套样式。

## 配置更新时机

- 锚图确认后冻结样式；后续仅记录显式例外或纠正“配置与实际不一致”。
- 新增素材绑定时更新 `asset_mapping.json`，不改变无关绑定。
- 替换图后更新对应 figure 的输出信息，保留其他 figure 的绑定和科学清单。
- 交付前核对配置与最终图稿，删除计划中存在但最终未使用的映射。
