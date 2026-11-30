---
name: 江西省声环境质量月报
description: 每月 2 日基于预计算证据包生成江西省声环境质量月报：全省与地市达标率及声级概况、重点超标点位与时段、趋势变化、声源结构，产出标准报告包。
aliases:
  - 江西噪声月报
  - 声环境质量月报
  - 噪声月报
required_tools:
  - execute_python
  - create_report_package
---

# 江西省声环境质量月报

## 概述
面向江西省声环境质量管理用户的月度例行报告。证据包生成程序（fetcher）已在每月 2 日 08:10 取数（为 1 日审核入库留出时间）、清洗、汇总并绘好图；本技能只约束**如何基于证据包写文字、如何成稿交付**，不再约束取数调用。

## 时间范围与口径

- 报告期固定为**上一自然月**（1 日 00:00 至月末 23:59:59），由证据包 `period` 锁定；不得改用本月数据或自行推算日期。
- 对比基准：`previous` 为上月，`year_on_year` 为去年同月，`trend` 为证据包一次取回的连续月序列；趋势与对比数值全部以证据包为准。
- 地域为江西省 11 个设区市，默认全省口径，城市排序与明细均由证据包给出。
- 评判依据 GB 3096 功能区限值；昼间 Ld 为 06:00-22:00、夜间 Ln 为 22:00-06:00，昼夜分别评价，不合并成单一结论。综合达标率按昼间 60%、夜间 40% 加权。
- 证据包已把缺测值 `-99` 归一为缺测、不参与统计。`data_quality.missing_ratio` 与 `warnings` 反映缺测与接口未返回情况，叙述时须如实说明，不得把缺测当作 100% 达标。
- 数据口径为平台审核数据；接口未返回的类别（如 0 类、4b 类功能区、声源结构）在报告中标为“—”，不得虚构。

## 章节结构与写作要求

正文固定四章，章节标题与表格、图表全部由 `write_qmd_report_from_evidence` 组装；Agent 只提供 `agent_text` 的文字：

1. **一、声环境质量概况**：全省昼/夜达标率与平均声级、综合达标率；地市排名最好与最差各 3 名、各功能区达标率是否均衡；出现明显短板要指名城市与功能区。
2. **二、重点问题分析**：超标最集中的城市、站点与时段（昼间还是夜间、超出对应功能区限值多少 dB）；只写证据包中的超标事实与线索，不作责任认定，不推断排放源。
3. **三、趋势分析**：近 6 个月逐月达标率与声级变化、与上月和去年同月的方向与幅度（下降为改善、上升为恶化）；跨季节变化须提示采暖/空调/施工淡旺季等季节因素，但不作为免责解释；趋势数据不足时如实说明覆盖范围，不外推。
4. **四、声源结构分析**：交通/工业/施工/生活/自然五类声源占比及与上月的占比变化；证据包缺失该数据时明确说明缺失，仅作定性提示。

`agent_text` 结构契约：

- `conclusion`：不超过 80 字的业务结论，必须包含全省昼间、夜间达标率与最突出问题。
- `chapters`：字典，键严格为「一、声环境质量概况」「二、重点问题分析」「三、趋势分析」「四、声源结构分析」四个，值是该章段落列表，每章 1—4 段，每段不超过 300 字且为单行、不含换行。
- 不在 `agent_text` 中写表格、图表、章节标题、口径说明或 Markdown 语法；这些由程序生成。

写作总则：先结论后论证、每章首段给结论、区分事实与推断、数字全部来自 `report_brief`，不编造任何数值。

## 证据包读取

- 事件 payload 的 `evidence_package_path` 是证据包 `manifest.json` 的项目相对路径。用 `read_file` 读取 manifest，再按其中 `report_brief_path` 读取精简事实（`report_brief.json`）；表格与图表所需的长列表已由程序从 `facts.json` 读取，Agent 无需展开。
- `report_brief` 主要字段：`period`、`scope`、`summary`（昼/夜/综合达标率与 Ld/Ln/Ldn/vdR）、`previous`、`year_on_year`、`comparison`、`city_ranking`、`function_areas`、`trend`、`exceedance_summary`、`exceedance_detail_top`、`exceedance_counts`、`sources`、`source_comparison`、`data_quality`、`warnings`。
- manifest 的 `charts` 列出已生成图表，`chart_skipped` 说明因数据不足未生成的图表；写分析时不得声称存在未生成的图。

## 成稿与交付

- 先读 `backend/app/tools/report/report_package/references/index.md`。
- 只调用一次 `execute_python`：`from uuid import uuid4`，用 `artifact_path(f'jiangxi_noise_monthly_{uuid4().hex}.qmd')` 取唯一路径，调用 `app.scenarios.jiangxi_noise_report.qmd_report.write_qmd_report_from_evidence('monthly', manifest_path, agent_text, output_path, execution_id)` 并打印返回 JSON。`manifest_path` 直接用事件路径，`execution_id` 用本次执行标识。
- 四章、表格、图表数量或口径说明校验失败时，按错误修正 `agent_text` 后重试；不得绕开校验、不得自行拼装 QMD。
- **路径陷阱**：`execute_python` stdout 的 `source_qmd_path` 是沙箱临时路径，执行后失效。必须按同次返回的 `data.files`/`file_paths` 中的 `source_qmd_name` 精确替换为发布后的永久路径。返回的 `assets` 指向已持久化证据包图表，原样传给 `create_report_package`，无需替换。找不到发布文件即报告失败。
- 只调用一次 `create_report_package`：传 `report_id`（程序返回，含 execution_id）、发布后的 `source_qmd_path`、`assets`、`title`（用程序返回的 `title`）、`report_type='government'`、`design_profile='formal'`、`output_formats=['html','docx','share_html']`。不要调用 `create_html_artifact`、手写 DOCX 或自行拼接附件路径。
- 交付验收：确认程序结构校验通过，HTML 预览、DOCX 与分享链接均渲染成功且图片无失效；不把仅生成 QMD 视为交付完成。失败时说明具体阶段与原因。
- 最终回复第一行给出业务结论，句式如「上月全省昼间达标率 {brief.summary.day_rate}%、夜间 {brief.summary.night_rate}%，{最差城市}夜间超标最突出」，数值必须取自 `report_brief`；随后简述报告期、主要问题与验收结果；不输出本地绝对路径或内部字段名。
