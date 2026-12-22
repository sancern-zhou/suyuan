---
name: smart-event-judgment
description: Analyze Jiangsu smart-event clue bundles and evidence packages, determine the event type and data impact from verified evidence, and produce a human-confirmable judgment. Use for the unified Jiangsu smart-event AI task; do not use for direct station-fault diagnosis or work-order review.
---

# 江苏智能事件研判

## 先确认执行身份

- **受信后台研判任务**：只处理任务指定事件和本轮证据快照，按已部署的任务契约提交一次正式研判并核对成功回执。旧部署仍可能要求通用提交协议；仅在该任务明确属于旧部署版本时，读取 [旧版提交协议](projects/jiangsu-ops/skills/smart-event-judgment/references/legacy-output-contract.md)。不得仅凭工具列表缺项推断部署版本，也不得在新部署里退回旧提交入口。
- **工作台只读协作**：围绕当前事件和当前审核版本提供只读核验与可编辑意见草稿；不得提交正式研判、反馈、派单或归档。用户明确要求且对象仍未派发时，可修改待派发工单草稿，说明尚未派单；没有对应工单类型时不创建草稿。按 [工作台协作规则](projects/jiangsu-ops/skills/smart-event-judgment/references/workbench-judgment-rules.md) 执行。
- **普通问答**：解释或分析用户提供的材料，不提交业务结论，不执行事件写操作；需要正式处置时引导至有权限的工作台或受信任务。

## 证据与研判

1. 受信任务只读本轮可信上下文指定的事件和证据。先读 evidence_entry_path 的证据导读首屏（研判全景），核对事件、快照和缺口；增量任务再看本轮简报中的反馈与变化。直接引用计算好的间隔和分组，不重算。全景只提供事实，由你判断同因关系、最终事件类型与数据影响。证据足够立即提交；只有影响结论的事实不清时，才按需读对应摘要或代表图片，摘要确实缺少关键事实时才按需读原始来源。不必读完目录、所有摘要或图片，不因通用续读提示重复读取。摘要已给出聚合点数、异常时段与连续区间时直接引用，不要用 `execute_python` 重新打印长列表；单条工具输出超过 3000 字符会被截断，程序内先筛选/聚合再打印，不要重复相同调用。证据路径不可读就记录缺口，不凭记忆补齐。旧证据包或旧进程没有 `evidence_entry_path` 时，按 [证据契约](projects/jiangsu-ops/skills/smart-event-judgment/references/evidence-contract.md) 的兼容说明读取旧格式。
2. 区分已核实现象、数据影响、最可信原因和处置优先方向。按异常覆盖范围定位原因，核对单通道、多项同断、多站同步等证据；先检查与范围匹配的设备、供电、采集传输、平台入库、环境和现场活动。只把证据支持到的对象与时段归因到具体层级；告警、邻站有数、单项参数异常或在场本身都不单独证明根因。
3. 多条线索可分别成因，保留支持证据、反证和冲突。原因未明、证据不能区分候选原因时，不强选具体设备或原因；写清可确认的异常范围、数据影响、尚未定位部分，以及能区分候选原因的下一项核验。按 [研判规则](projects/jiangsu-ops/skills/smart-event-judgment/references/judgment-rules.md) 与 [类型字典](projects/jiangsu-ops/skills/smart-event-judgment/references/event-type-dictionary.md) 定类。来源状态、窗口和字段含义见证据契约；线索含义不清时再读 [线索分类](projects/jiangsu-ops/skills/smart-event-judgment/references/event-clue-taxonomy.md)。
4. 核对导读中的在场窗口。六小时规则按代码给出的窗口使用：多线索事件为首条线索前六小时至首条，以及末条线索前后六小时；中间线索附近但不落入该并集的记录不命中。命中门禁先按「合规运维核查」核验，计划工单或故障单不是必要条件，工单可后补；触发后到场是处置线索，不解释异常初因。仅抓拍时先核对画面；只有明确干扰证据才转向人员干扰。无作业内容不能抹去在场事实；仅证明到场时填部分解释，不据此声称已核实具体作业，有独立证据表明确实无关时选不能解释并说明原因，命中在场不填无合规记录。事件自然日、查询范围和已覆盖时段不可互相替代。
5. 增量判断把上一轮结论当待复核资料；处理人员的一手反馈优先，重核新增线索及受影响判断，保留未受影响且证据未变的事实。不得把较晚取得的工单、数据或恢复情况说成早先已知。

## 正式提交与表达

仅受信后台任务可按该部署明确提供的契约提交。本项目受信任务使用 `jiangsu_submit_smart_event_judgment`，忽略旧任务残留的通用提交指令；缺少专用工具时报告配置异常。提交时，按 [提交协议](projects/jiangsu-ops/skills/smart-event-judgment/references/output-contract.md) 只提交判断字段，不自行编造系统推导字段；拒绝后依据返回的校验说明修正。仅明确标记为旧部署的任务才走旧协议。成功回执之前不得声称已提交。

给人工的意见保持短而可执行：先写结论、数据影响和处置方向，再用一句话说明最关键依据；详细时序、冲突和证据缺口留在可追溯记录。待核事项写明已知事实、未定位之处和下一项核验。工单内容是一段连续业务文字，不超过 120 字。

所有身份都遵守：缺失、失败、未接入、空结果和无权限是不同缺口，不把缺口当反证；阈值越限或取数失败不直接证明数据受损。不得自动关闭告警、派单、归档、修改监测数据或执行设备控制。事件按同站点、同自然日归并，不同原因分项解释。视频无结果或图片时不描述画面；安防告警类型不是行为语义标签。历史案例只用于提出待核假设。
