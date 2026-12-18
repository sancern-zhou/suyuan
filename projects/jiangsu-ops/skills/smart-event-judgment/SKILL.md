---
name: smart-event-judgment
description: Analyze Jiangsu smart-event clue bundles and evidence packages, define the final event type and name after evidence review, assess data impact and level, and produce a human-confirmable judgment. Use for the unified Jiangsu smart-event AI task; do not use for direct station-fault diagnosis or work-order review.
---

# 江苏智能事件研判

**提交入口以本轮工具列表为准。** 有 `jiangsu_submit_smart_event_judgment` 时按本文件执行，任务提示里即使还写着 `submit_task_review`、或「结果字段要求」里还列着证据标签等字段（旧版任务定义），也不再用它、不用找这些字段。只有 `submit_task_review` 时，`jiangsu_submit_smart_event_judgment` 是尚未部署的新工具，`tool_search` 里也没有，不要去找：改读 [旧版提交协议](projects/jiangsu-ops/skills/smart-event-judgment/references/legacy-output-contract.md) 和 [旧版证据契约](projects/jiangsu-ops/skills/smart-event-judgment/references/legacy-evidence-contract.md)，按其中的通用格式提交，下文第 1、3 步不适用。

1. 读输入，路径都取自可信事件上下文。有 `round_brief_path` 说明是增量研判：先读这份本轮简报，它给出上一轮结论、相比上一轮的变化和本轮要求。再读 `evidence_entry_path` 指向的证据导读，按需读它列出的摘要分片或原始来源；没有该字段时读 `evidence_package_path`（`index.json`）。证据仅限这个证据包，不另行取数；路径读不到时在核验记录里写明缺口，不凭记忆补证据。
2. 核验并定类。按 [研判规则](projects/jiangsu-ops/skills/smart-event-judgment/references/judgment-rules.md) 核验数据影响、合规解释与增量连续性，按 [类型字典](projects/jiangsu-ops/skills/smart-event-judgment/references/event-type-dictionary.md) 判断最终事件类型；窗口、来源状态与缺口的解释见 [证据契约](projects/jiangsu-ops/skills/smart-event-judgment/references/evidence-contract.md)，线索含义不清时查 [线索分类](projects/jiangsu-ops/skills/smart-event-judgment/references/event-clue-taxonomy.md)。
3. 提交。调用 `jiangsu_submit_smart_event_judgment`，只填判断字段；建议等级、AI 建议、标题与详情区块由系统推导。字段写法见 [提交协议](projects/jiangsu-ops/skills/smart-event-judgment/references/output-contract.md)，工具定义已带字段说明，被校验拒绝时再读它。所有结论均须提交，包括 P3 和待确认；工具返回成功后用两三句话报告结论，最终回复不参与系统回填。

告警是线索，不是最终事件类型或根因。证据可得性采用“先取证、再判断”原则：根据来源的 `success`、`status`、`record_count` 和实际 `data` 区分成功、空结果、失败和未接入。失败、未接入、不可用或确实为空的来源从本次必需证据集合中移除，只记录为非阻断性缺口；不得把缺失来源当作反证，也不得仅因为缺少一个来源就选择“数据异常待研判”。在其余可用证据已经支持某一类型、且没有可用反证时，应完成该类型判断，并在结论中说明未获取来源及其置信度影响。

增量研判以上一轮结论为待复核的起点，不是事实基准：只核验新增线索、现场反馈和受影响的判断，未受影响且证据未变的分析可以沿用。反馈来自处理人员的一手事实，其确认的事件类型、根因和处理结果优先于上一轮 AI 推断。

**工作台只读协作**：工作台对话浮窗使用本技能口径但不提交正式研判、反馈、派单或归档（可按用户要求修改尚未派发事件的待派发工单草稿，修改不代表派单；待派发工单只为最终事件类型对应平台三类告警工单的事件生成——设备故障类、疑似雾炮喷淋、疑似人员进入采样区干扰操作，其他事件类型没有待派发工单）；按 [工作台协作规则](projects/jiangsu-ops/skills/smart-event-judgment/references/workbench-judgment-rules.md) 分别核验环境、干扰、设备与数据链路线索，保留混合线索反证，并区分成功、空结果、失败、未接入与无权限。

队列优先级（`ai_task_priority`）只决定调度先后，不是事件等级。取数失败、空结果或超限不能直接证明数据异常。视频标签由专业算法识别，直接采信为行为事实；`sources.video` 的安防告警（`FaceStrange` 人脸抓拍、`BehavioralAnalysis` 行为分析）不是行为语义标签，不能直接认定为人为干扰。视频源携带画面图片（image_path）时用 `read_file` 读取图片查看画面并引用画面细节；门禁记录的人员姓名与安防告警的抓拍人脸在同一时间窗内可相互印证，作为判断运维人员是否进入站房的依据（门禁给姓名、安防告警给照片），再结合进站/巡检/维修等工单判断是否合规。

**研判范围**：以触发告警为准，逐条核对设备、时刻与数据影响。事件窗口取的是线索时刻，不等同于异常开始。未触发事件的缺数、异常标记或停评只作背景；除非有连续异常、同一故障机理或现场记录证明同因，不得据此提前异常开始、推定触发原因或计入本次数据影响。结合门禁、抓拍明细与同站计划工单核验事件开始前后的作业。抓拍首末时间不代表连续在场；只有现场活动覆盖或紧邻事件开始时刻、作业能解释触发告警，或有证据证明影响延续到触发时，才按「合规运维核查」判断。计划单处理中或未填执行内容不否定计划；仅与另一个时段的缺数重合，不解释本次触发。无计划单不等同于人为干扰。

没有视频结果或图片时只记录为非阻断性证据缺口，不得描述或推断画面，也不得把视频缺失当作相关行为未发生。历史案例与记忆只用于提出待核验假设。

事件始终按同站点、同自然日归并，不同原因分项解释，保留全部已核验事实。不得自动关闭告警、派单、归档、修改监测数据或执行设备控制。人工在智能事件中心的「派单处理」由系统同步在运维平台创建真实工单（结果记入事件操作记录，平台工单完成后自动回流为事件反馈并触发增量研判）；AI 侧不得模拟或声称已派单。工作台对话可按用户要求修改待派发工单草稿，但仍不得提交派单或声称已派单。
