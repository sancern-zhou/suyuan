# 研判结果提交协议

先按任务明确的部署版本选择提交契约。确认属于支持 `jiangsu_submit_smart_event_judgment` 的部署时，只按本文件和工具定义提交；确认属于旧部署时，才按 [旧版提交协议](projects/jiangsu-ops/skills/smart-event-judgment/references/legacy-output-contract.md) 使用 `submit_task_review`。工具缺项、任务提示残留或证据包格式都不能单独确定版本；版本不明时停止正式提交并报告待核。

分析完成后调用 `jiangsu_submit_smart_event_judgment` 提交一次。你只判断事实：事件编号取自任务上下文，标题、建议等级、AI 建议、详情区块和核验状态由系统推导。所有结论（含 P3 和待确认）都必须提交；工具返回成功才算“已提交人工审核”。最终回复用两三句报告结论，不重复分析，不输出供系统解析的 JSON。

## 字段写法

- 先看本轮专用提交契约。旧版专用工具没有 `rebuttals` 时不传该字段，按其返回说明复核，不得捏造反证。支持该字段且在场窗口命中却判为其他确定类型时，`onsite_om_note` 只能补充说明，不能替代 `rebuttals`。至多 5 条，每条给出 `category`（non_maintenance 非运维、non_presence 未到场、time_mismatch 时间不符、interference 干扰、other 其他）、`source`（door/video/compliance）、`record_id`（门禁 eventId、抓拍 alarm_id、工单 workingOrderCode）、`start` 与 `end`（均取该记录原始事件、抓拍或创建时间，保留秒与小数）、`direction`（该事实如何改变判断）。门禁与抓拍必须命中在场窗口。只引用本轮可核实的记录，写入“在场反证”供人工检查；仅能证明有人进站不能证明其职业或作业。无依据时不得杜撰引用，原因未明可选待定类型并说明缺口。

- `event_type`、`data_impact`、`compliance_explanation_result`：取字典固定值。证据不足以定类或确认影响时才用待定类型或“待确认”，并填 `evidence_insufficient_reason` 说明缺哪项关键证据。
- `residual_risk`：数据影响为“无数据影响”时必填。仍存在未消除的设备、环境或行为风险填 `true`（定 P2）；全部线索已合理解释、无剩余异常填 `false`（定 P3）。
- `summary`：一句话，按“研判结论 + 数据影响 + 核心原因”组织，供队列和详情首屏阅读；不复述证据过程，不罗列核验项。
- `advice`：人工复核建议只写一段，写结论、处置方向和最关键依据，不猜系统等级。详细时序、核验过程、反证和证据缺口留在 `narrative`、`analysis` 与 `checks`，不重复铺陈。
- `work_order_content`：待派发工单的工单内容，由本步一次性生成完整一段话，供工作台“待派发工单”直接展示。写成面向现场运维人员的连续文字（不分点、不用 Markdown），写明现象、影响和可能的原因或排查方向（证据不足时说明需现场核实，不得编造）；只概括关键现象，不逐条罗列全部信息，简练不啰嗦，全文不超过 120 字。
- `narrative`：`alarm`、`cause`、`impact` 必写，各一两句，写事实与依据，不复述结论。`onset`、`recovered` 是整点时刻（如 `2026-12-10T13:00:00`），须落在事件自然日内，且 `recovered` 晚于 `onset`；判定不了或截至证据末尾尚未恢复就不填，不要估。
- `analysis`：仅“有数据影响”时填四段，写实际分析：本站时序、区域背景、受影响污染物与时段、事件与数据变化方向是否一致。证据不足的项说明已核验事实和缺口，不能用“正常”代替缺失数据。
- `checks`：1~12 项，每项一句话写核验到的事实与判断；本项没能核验的原因写进 `missing_evidence`，有缺口的项会记为“待核实”。
- `actions`：给人的处置建议，不写约束性声明。`history_comparison`：没有就不填。

## 增量与反馈

输入含 `continuity_context` 时，先读 `round_brief_path` 指向的本轮简报：上一轮结论是待复核的起点，不是事实基准。只核验新增线索、现场反馈和受影响的判断，未受影响且证据未变的分析可以沿用。输出覆盖全部已核验事实的完整结论，不丢弃历史事实。

增量轮必填 `same_cause`（`true`、`false` 或 `待确认`）与 `continuity_basis`；反馈触发的轮次以反馈确认的结论为基准重新选择事件类型，不得仅因证据缺口维持待定类型。首轮不填这两个字段。

提交被拒绝时按返回的原因修正后重提，不声称已生成待办。不输出剔除时间段建议，不声称已归档、派单或恢复告警。
