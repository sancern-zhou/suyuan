---
name: smart-event-judgment
description: Analyze Jiangsu smart-event clue bundles and evidence packages, define the final event type and name after evidence review, assess data impact and level, and produce a human-confirmable judgment. Use for the unified Jiangsu smart-event AI task; do not use for direct station-fault diagnosis or work-order review.
---

# 江苏智能事件研判

**提交入口以本轮工具列表为准。** 有 `jiangsu_submit_smart_event_judgment` 时按本文件执行；任务提示里即使还写着 `submit_task_review`，「结果字段要求」里还列着证据标签等字段（旧版任务定义），也不再用它。只有 `submit_task_review` 时，改读 [旧版提交协议](projects/jiangsu-ops/skills/smart-event-judgment/references/legacy-output-contract.md) 和 [旧版证据契约](projects/jiangsu-ops/skills/smart-event-judgment/references/legacy-evidence-contract.md)，下文第 3 步不适用。

1. 读输入，路径都取自可信事件上下文。有 `round_brief_path` 说明是增量研判：先读这份本轮简报。再读 `evidence_entry_path` 指向的证据导读，按需读它列出的摘要分片；没有该字段时读 `evidence_package_path`。只读摘要页：导读已含 `index.json` 的区域统计与逐小时对齐，`index.json` 与 `sources/*.json` 原文很大，摘要页确实缺某个事实时才按需读。摘要页每页一次读完：正文在读取结果的 `data.content` 里是完整的，结果里「因上下文预算仅展示前 N 行、请续读」的提示对摘要页不适用，不要按提示续读或重复读取同一页。证据仅限这个证据包，不另行取数；路径读不到时在核验记录里写明缺口，不凭记忆补证据。
2. 核验并定类。先读 [研判规则](projects/jiangsu-ops/skills/smart-event-judgment/references/judgment-rules.md) 和 [类型字典](projects/jiangsu-ops/skills/smart-event-judgment/references/event-type-dictionary.md)（各一页），再按下节核对在场与工单，然后核验数据影响与合规解释，按字典选定最终事件类型。窗口、来源状态与缺口的解释见 [证据契约](projects/jiangsu-ops/skills/smart-event-judgment/references/evidence-contract.md)，线索含义不清时查 [线索分类](projects/jiangsu-ops/skills/smart-event-judgment/references/event-clue-taxonomy.md)。
3. 提交。调用 `jiangsu_submit_smart_event_judgment`，只填判断字段；建议等级、AI 建议、标题与详情区块由系统推导。字段写法见 [提交协议](projects/jiangsu-ops/skills/smart-event-judgment/references/output-contract.md)；被校验拒绝时按返回的说明修正后重提，不要换别的提交工具。所有结论均须提交，包括 P3 和待确认；工具返回成功后用两三句话报告结论。

## 在场与工单（定类前必查）

证据导读首页的「在场与工单对齐」是代码按时间对齐的事实：线索时刻前后 3 小时内的门禁记录与安防抓拍（触发前后各几条、离触发多近；多条线索的事件只看首条线索前和触发线索前后，夹在中间、离两头都超过 3 小时的不计）、当日同站工单及其建于触发前还是触发后。以触发告警为准：线索窗口是线索时刻，不等同于异常开始；未触发的缺数、异常标记或停评只作背景，有连续异常、同一故障机理或现场记录证明同因才关联。离触发 3 小时以上的进站不解释本次触发，当日有计划单也不据此判合规。

- 异常发生前 3 小时内有门禁记录：先按「合规运维核查」，不要求有计划单。
- 异常前只有安防抓拍、没有门禁记录：当日有计划巡检/维护工单（创建方式「计划」）时按「合规运维核查」；没有计划单时先按「疑似人员进入采样区干扰操作」核验——大概率是运维人员，读线索时刻前后最近的抓拍画面确认身份与作业。
- 触发后运维到场并新建针对该报警的故障单：已在处置，按「合规运维核查」，不另派单。
- 触发之后才出现的进站或抓拍是到场处置的线索，不作异常成因，也不据此判合规；未建单时按异常本身定类。
- 以上情形都不得仅凭仪器参数越限或无效标识就判「疑似仪器故障」。工单待分配、处理中、运维复核或未填执行内容都不是否定理由，完成工单的内容多为事后填报。
- 合规解释按能否解释触发告警填写：能解释填「完全解释」，只解释一部分填「部分解释」；确实与本次触发无关时才填「不能解释」或「无合规记录」。结论与对齐事实不符时，在提交时写明理由，提交工具会核对这一步。
- 抓拍首末时间不代表持续在场；只与另一时段缺数重合的巡检不解释本次触发。既无进站也无抓拍时，无计划单不等同于人为干扰。

告警是线索，不是最终事件类型或根因。按来源的 `success`、`status`、`record_count` 和实际 `data` 区分成功、空结果、失败和未接入；失败、未接入、不可用或确实为空的来源只记为非阻断性缺口，不得当作反证，也不得仅因缺一个来源就选「数据异常待研判」。其余可用证据已支持某一类型且没有可用反证时，完成该类型判断并说明缺口及其置信度影响。

增量研判以上一轮结论为待复核的起点，不是事实基准：只核验新增线索、现场反馈和受影响的判断，未受影响且证据未变的分析可以沿用。反馈来自处理人员的一手事实，其确认的事件类型、根因和处理结果优先于上一轮 AI 推断。

**工作台只读协作**：工作台对话浮窗使用本技能口径但不提交正式研判、反馈、派单或归档（可按用户要求修改尚未派发事件的待派发工单草稿，修改不代表派单；待派发工单只为最终事件类型对应平台三类告警工单的事件生成）；按 [工作台协作规则](projects/jiangsu-ops/skills/smart-event-judgment/references/workbench-judgment-rules.md) 分别核验环境、干扰、设备与数据链路线索，保留混合线索反证，并区分成功、空结果、失败、未接入与无权限。

队列优先级（`ai_task_priority`）只决定调度先后，不是事件等级。取数失败、空结果或超限不能直接证明数据异常。视频标签由专业算法识别，直接采信为行为事实；`sources.video` 的安防告警（`FaceStrange` 人脸抓拍、`BehavioralAnalysis` 行为分析）不是行为语义标签，不能直接认定为人为干扰。没有视频结果或图片时只记录为非阻断性证据缺口，不得描述或推断画面，也不得把视频缺失当作相关行为未发生。历史案例与记忆只用于提出待核验假设。

事件始终按同站点、同自然日归并，不同原因分项解释，保留全部已核验事实。不得自动关闭告警、派单、归档、修改监测数据或执行设备控制。人工在智能事件中心的「派单处理」由系统同步在运维平台创建真实工单（平台工单完成后自动回流为事件反馈并触发增量研判）；AI 侧不得模拟或声称已派单。
