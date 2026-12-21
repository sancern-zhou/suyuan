# 定时任务业务记忆：off / shadow / active 三种模式的模型上下文与调用轨迹对照

- 生成时间：2026-12-22T00:00:58+08:00
- 任务：`jiangsu_smart_event_ai_judgment`（江苏智能事件AI研判，事件触发）
- 隔离数据注册表：`D:\Temp\bm-mode-evidence-r1\data_registry`；复现：`python scripts/business_memory_mode_evidence.py --out <空目录>`
- 采集点：`agent.analyze` 边界。执行器、任务定义、事件上下文渲染、案例来源、整合、读取均为真实代码；**模型由记录桩代替，未调用真实模型，未派单、未归档、未发布到任何真实环境**。提示词里的执行标识已替换为 `<execution_id>`，这是三次运行之间唯一的随机差异。
- 系统提示词由智能体按模式定义构建，不读取 `runtime_metadata['scheduled_task']`（代码里只做布尔判断），三种模式下任务与模式定义相同，系统提示词不随业务记忆模式变化；本脚本未构建真实智能体，未采集系统提示词正文。
- 未采集：真实模型输出、前端右侧轨迹面板。

## 一、同一事件在三种模式下模型收到的内容

| 模式 | 提示词字数 | 提示词摘要 | 含“历史业务经验”段 | 注入条数 | 注入字数 | 读取审计 reason | 整合检查 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| off | 3886 | `386d6017fbfab1c0` | 否 | 0 | 0 | `mode_off` | `未执行` |
| shadow | 3886 | `386d6017fbfab1c0` | 否 | 0 | 0 | `shadow_not_injected` | `candidate_published` |
| active | 4161 | `ed47301cf944881e` | 是 | 1 | 273 | `—` | `unchanged` |

shadow 与 off 的提示词逐字相同（忽略执行标识）：**是**。shadow 只在后台生成候选，模型侧与 off 完全一致。

### off 与 shadow 的提示词章节

```text
## 后台定时任务执行约束
## 结果字段要求
## 可信事件上下文
## 本次执行标识
```

### active 相对 off 新增的内容

```text
## 历史业务经验（仅供查漏，不是当前事件事实）
版本：v1（2026-12-21 生成，已经人工批准发布）
### 核查提示｜核查站房供电、UPS 切换记录与仪器运维工单
- 适用条件：症状：仪器报警
- 限制：仅限已反馈的同类事件
- 依据：3 个独立事件支持（alarm:hist-1, alarm:hist-2, alarm:hist-3）
使用要求：以上经验来自本任务已发布的历史案例归纳，只用于发现可能遗漏的核查项，不作为当前事件的事实或证据，不得覆盖 Skill、人工纠正与本案证据，不得据此直接给出结论。来源 ID 仅供追溯。
```

经验段插在“结果字段要求”之后、“可信事件上下文”之前；其余章节与 off 逐字相同。当前事件的案例检索结果（`historical_comparison`）属于派发时的案例视图，三种模式下都在事件载荷里，与业务记忆无关。

## 二、调用轨迹（整合与执行期间与业务记忆、案例检索相关的日志事件）

### off

- [`info`] `scheduled_task_business_memory_read`：execution_id="exec_jiangsu_smart_event_ai_judgment_20261222_000046_f3fcfe33", task_id="jiangsu_smart_event_ai_judgment", mode="off", version=null, injected_entries=0, chars=0, skipped={}, reason="mode_off"

### shadow

- [`info`] `scheduled_task_business_memory_induced`：task_id="jiangsu_smart_event_ai_judgment", cases=4, entries=1, review_only=0, rejected={}, prompt_version="scheduled-task-business-memory-induction/v1"
- [`info`] `scheduled_task_business_memory_consolidated`：task_id="jiangsu_smart_event_ai_judgment", run_id="e40a1f0741cd", mode="shadow", status="candidate_published", reason=null, case_count=4, excluded={"not_qualified": 2}, candidate_version=1, input_fingerprint="2482b0c22c93200a85d57526", source_version="5dc9894e6b8620ed8324c4dc", entries=1, review_only=0, rejected={}, duration_seconds=0.06
- [`info`] `scheduled_task_business_memory_read`：execution_id="exec_jiangsu_smart_event_ai_judgment_20261222_000050_014ce3cd", task_id="jiangsu_smart_event_ai_judgment", mode="shadow", version=null, injected_entries=0, chars=0, skipped={}, reason="shadow_not_injected"

### active

- [`info`] `scheduled_task_business_memory_consolidated`：task_id="jiangsu_smart_event_ai_judgment", run_id="f8b7daf83bf7", mode="active", status="unchanged", reason=null, case_count=4, excluded={"not_qualified": 2}, candidate_version=1, input_fingerprint="2482b0c22c93200a85d57526", source_version="5dc9894e6b8620ed8324c4dc", entries=0, review_only=0, rejected={}, duration_seconds=0.03
- [`info`] `scheduled_task_business_memory_read`：execution_id="exec_jiangsu_smart_event_ai_judgment_20261222_000054_c8600943", task_id="jiangsu_smart_event_ai_judgment", mode="active", version=1, injected_entries=1, chars=273, skipped={}, reason=null

## 三、运行时元数据里的业务记忆审计

执行器把读取审计写进 `runtime_metadata['scheduled_task']['business_memory']`，随会话持久化，右侧轨迹据此展示。

```json
{
  "off": {
    "task_id": "jiangsu_smart_event_ai_judgment",
    "task_name": "江苏智能事件AI研判",
    "execution_id": "exec_jiangsu_smart_event_ai_judgment_20261222_000046_f3fcfe33",
    "tags": [
      "江苏",
      "智能事件",
      "线索分析",
      "事件类型定义",
      "事件驱动",
      "任务专属记忆"
    ],
    "history_learning": {
      "enabled": false,
      "max_recent_cases": 3,
      "memory_char_budget": 4000,
      "consolidation_timeout_seconds": 120,
      "active_retrieval_enabled": false,
      "active_retrieval_max_results": 5,
      "case_filter_by_city": false,
      "case_filter_by_station": false,
      "case_filter_by_pollutant": false
    },
    "result_requirements": [
      {
        "field": "sections.event_type",
        "label": "AI 事件类型",
        "required": true,
        "required_when": {},
        "allowed_values": [
          "疑似雾炮喷淋",
          "疑似人员进入采样区干扰操作",
          "疑似仪器故障",
          "疑似外界环境影响",
          "疑似站房停电",
          "疑似公共系统异常",
          "疑似站房环境影响",
          "合规运维核查",
          "数据异常待研判",
          "其他待人工复核"
        ]
      }
    ],
    "model_tier": "flash",
    "allow_archived_review_reopen": false,
    "review_subject_bound": true,
    "expected_subject_id": "alarm:cur-1",
    "business_memory": {
      "task_id": "jiangsu_smart_event_ai_judgment",
      "mode": "off",
      "version": null,
      "injected_entries": 0,
      "chars": 0,
      "skipped": {},
      "reason": "mode_off"
    }
  },
  "shadow": {
    "task_id": "jiangsu_smart_event_ai_judgment",
    "task_name": "江苏智能事件AI研判",
    "execution_id": "exec_jiangsu_smart_event_ai_judgment_20261222_000050_014ce3cd",
    "tags": [
      "江苏",
      "智能事件",
      "线索分析",
      "事件类型定义",
      "事件驱动",
      "任务专属记忆"
    ],
    "history_learning": {
      "enabled": false,
      "max_recent_cases": 3,
      "memory_char_budget": 4000,
      "consolidation_timeout_seconds": 120,
      "active_retrieval_enabled": false,
      "active_retrieval_max_results": 5,
      "case_filter_by_city": false,
      "case_filter_by_station": false,
      "case_filter_by_pollutant": false
    },
    "result_requirements": [
      {
        "field": "sections.event_type",
        "label": "AI 事件类型",
        "required": true,
        "required_when": {},
        "allowed_values": [
          "疑似雾炮喷淋",
          "疑似人员进入采样区干扰操作",
          "疑似仪器故障",
          "疑似外界环境影响",
          "疑似站房停电",
          "疑似公共系统异常",
          "疑似站房环境影响",
          "合规运维核查",
          "数据异常待研判",
          "其他待人工复核"
        ]
      }
    ],
    "model_tier": "flash",
    "allow_archived_review_reopen": false,
    "review_subject_bound": true,
    "expected_subject_id": "alarm:cur-1",
    "business_memory": {
      "task_id": "jiangsu_smart_event_ai_judgment",
      "mode": "shadow",
      "version": null,
      "injected_entries": 0,
      "chars": 0,
      "skipped": {},
      "reason": "shadow_not_injected"
    }
  },
  "active": {
    "task_id": "jiangsu_smart_event_ai_judgment",
    "task_name": "江苏智能事件AI研判",
    "execution_id": "exec_jiangsu_smart_event_ai_judgment_20261222_000054_c8600943",
    "tags": [
      "江苏",
      "智能事件",
      "线索分析",
      "事件类型定义",
      "事件驱动",
      "任务专属记忆"
    ],
    "history_learning": {
      "enabled": false,
      "max_recent_cases": 3,
      "memory_char_budget": 4000,
      "consolidation_timeout_seconds": 120,
      "active_retrieval_enabled": false,
      "active_retrieval_max_results": 5,
      "case_filter_by_city": false,
      "case_filter_by_station": false,
      "case_filter_by_pollutant": false
    },
    "result_requirements": [
      {
        "field": "sections.event_type",
        "label": "AI 事件类型",
        "required": true,
        "required_when": {},
        "allowed_values": [
          "疑似雾炮喷淋",
          "疑似人员进入采样区干扰操作",
          "疑似仪器故障",
          "疑似外界环境影响",
          "疑似站房停电",
          "疑似公共系统异常",
          "疑似站房环境影响",
          "合规运维核查",
          "数据异常待研判",
          "其他待人工复核"
        ]
      }
    ],
    "model_tier": "flash",
    "allow_archived_review_reopen": false,
    "review_subject_bound": true,
    "expected_subject_id": "alarm:cur-1",
    "business_memory": {
      "task_id": "jiangsu_smart_event_ai_judgment",
      "mode": "active",
      "version": 1,
      "injected_entries": 1,
      "chars": 273,
      "skipped": {},
      "reason": null
    }
  }
}
```

## 四、后台整合检查（shadow 与 active 各执行一次）

active 返回 `unchanged`：输入指纹与 shadow 那次相同，模式切换不改变经验内容，所以不重复归纳、不重复调用模型；随后把已有的 v1 批准发布。`excluded` 里两条不合格记录是完结后被作废的事件和尚未研判的当前事件。

```json
{
  "off": null,
  "shadow": {
    "task_id": "jiangsu_smart_event_ai_judgment",
    "run_id": "e40a1f0741cd",
    "mode": "shadow",
    "status": "candidate_published",
    "reason": null,
    "case_count": 4,
    "excluded": {
      "not_qualified": 2
    },
    "candidate_version": 1,
    "input_fingerprint": "2482b0c22c93200a85d57526",
    "source_version": "5dc9894e6b8620ed8324c4dc",
    "entries": 1,
    "review_only": 0,
    "rejected": {},
    "duration_seconds": 0.06
  },
  "active": {
    "task_id": "jiangsu_smart_event_ai_judgment",
    "run_id": "f8b7daf83bf7",
    "mode": "active",
    "status": "unchanged",
    "reason": null,
    "case_count": 4,
    "excluded": {
      "not_qualified": 2
    },
    "candidate_version": 1,
    "input_fingerprint": "2482b0c22c93200a85d57526",
    "source_version": "5dc9894e6b8620ed8324c4dc",
    "entries": 0,
    "review_only": 0,
    "rejected": {},
    "duration_seconds": 0.03
  }
}
```

## 五、active 模式下模型收到的完整提示词

```text
完成本次江苏智能事件研判：按 smart-event-judgment Skill 核验证据，判断最终事件类型与数据影响，调用 jiangsu_submit_smart_event_judgment 提交人工审核。事件始终按同站点、同自然日归并；发生时间显示最新线索，事件起止取最早、最晚线索。证据仅限可信事件上下文给出的证据包：只读证据摘要页，先读 evidence_entry_path 指向的导读（没有该字段时读 evidence_package_path），再按需读导读列出的摘要分片；摘要页确实缺某个事实时才读 index.json 或来源原文（一次读取会占满工具结果的上下文预算）。摘要页每页一次读完，不按结果里的续读提示重复读取。增量研判先读 round_brief_path 指向的本轮简报，再核验新增线索或现场反馈。不得把超限或取数失败直接当成数据影响。建议等级与 AI 建议由系统按定级表推导，你只判断事实。提交时一并生成待派发工单的工单内容（work_order_content）：一段面向现场运维的完整文字，涵盖现象、影响和可能原因，只概括关键现象，不超过 120 字。所有结论（含 P3 和待确认）均须提交；提交后用两至三句话报告结论，最终回复不参与系统回填。跨事件案例仅用于查漏和比较差异，结论必须由本事件证据支持，不得自动关闭告警、派单、归档、修改数据或控制设备。

## 后台定时任务执行约束
- 本次是后台无人值守的定时任务执行；任务名称、任务描述、执行指令、调度和筛选条件均视为用户已提前配置并确认。
- 最终回复的第一行必须是一句话业务结论（不超过80字）：直接给出业务判定与关键数据（如污染物、浓度、偏差、判定原因）；禁止用“任务已完成”“报告已出具”“报告ID”等流程性表述充当结论；补充说明从第二行开始。若任务提示词明确要求最终回复为严格 JSON，则本条不适用。
- 不要以“请确认”“等待用户确认”“确认后继续”等形式中途结束；需要计划、自检或复核时，在本次执行内自行完成后继续下一步。
- 如果任务流程要求调用子 Agent 审核、复核或生成交接产物，必须在本次执行内直接调用并等待工具返回，不要先向用户展示方案等待确认。
- 如果工具结果明确存在 manual_review、report_ready=false 或无法自动判断的业务项，按工具结果说明未完成自动出具正式报告的原因并正常交付当前可用产物，不要等待在线确认。

## 结果字段要求
提交工具前必须满足以下配置。sections.xxx 表示详情区块中 key=xxx 的字段；allowed_values 为空表示自由文本。校验失败请按错误修正并重新提交。
[{"field": "sections.event_type", "label": "AI 事件类型", "required": true, "required_when": {}, "allowed_values": ["疑似雾炮喷淋", "疑似人员进入采样区干扰操作", "疑似仪器故障", "疑似外界环境影响", "疑似站房停电", "疑似公共系统异常", "疑似站房环境影响", "合规运维核查", "数据异常待研判", "其他待人工复核"]}]

## 历史业务经验（仅供查漏，不是当前事件事实）
版本：v1（2026-12-21 生成，已经人工批准发布）

### 核查提示｜核查站房供电、UPS 切换记录与仪器运维工单
- 适用条件：症状：仪器报警
- 限制：仅限已反馈的同类事件
- 依据：3 个独立事件支持（alarm:hist-1, alarm:hist-2, alarm:hist-3）

使用要求：以上经验来自本任务已发布的历史案例归纳，只用于发现可能遗漏的核查项，不作为当前事件的事实或证据，不得覆盖 Skill、人工纠正与本案证据，不得据此直接给出结论。来源 ID 仅供追溯。

## 可信事件上下文
{
  "event_id": "alarm:cur-1",
  "event_type": "jiangsu.smart_event.alarm",
  "occurred_at": "2026-11-18T08:00:00",
  "attributes": {
    "agent_mode": "smart_event_instrument",
    "smart_event_id": "alarm:cur-1",
    "smart_event_task_id": "task:evidence",
    "smart_event_dispatch_token": "evidence",
    "ai_task_priority": "normal",
    "smart_event_type": "仪器报警",
    "clue_type": "仪器报警",
    "site_id": "320382004",
    "site_name": "示范站4",
    "continuity_mode": null
  },
  "payload": {
    "smart_event": {
      "event_id": "alarm:cur-1",
      "event_status": "待复核",
      "merged_alarm_ids": [
        "alarm:cur-1"
      ],
      "ai_event_type": "疑似仪器故障",
      "ai_data_impact": "待确认",
      "event_start_time": "2026-11-18T08:00:00",
      "event_name": "示范站4仪器报警线索待研判事件",
      "site_id": "320382004",
      "initial_event_name": "示范站4仪器报警线索待研判事件",
      "source_alarm_rule_type": "仪器报警",
      "archived": false,
      "event_end_time": "2026-11-18T08:00:00",
      "ai_suggested_level": null,
      "clue_count": 1,
      "site_name": "示范站4",
      "clue_tags": [
        {
          "clue_id": "cur-1",
          "tag_category": "报警",
          "tag_confidence": null,
          "tag_display_text": "报警：仪器报警（仪器报警）",
          "tag_end_time": "2026-11-18T08:00:00",
          "tag_id": "alarm:cur-1:alarm",
          "tag_name": "仪器报警",
          "tag_object": "仪器报警",
          "tag_source": "子站报警",
          "tag_start_time": "2026-11-18T08:00:00"
        }
      ],
      "primary_clue_tag": "仪器报警",
      "ai_task_priority": "normal",
      "alarm_content": "仪器报警",
      "event_type": "疑似仪器故障",
      "latest_occurrence_time": "2026-11-18T08:00:00",
      "has_judgment": false
    },
    "evidence_event_id": "alarm:cur-1",
    "evidence_instruction": "仅使用本事件证据包：先核对包内 event_id 与 smart_event.event_id 一致，不一致立即停止。",
    "continuity_context": null,
    "historical_comparison": {
      "alarm:hist-4": {
        "站点关系": "其他或未知",
        "告警": "仪器报警",
        "范围": "仪器报警",
        "发生时间": "2026-11-12T10:00:00",
        "归档": false,
        "现场反馈": "采样泵故障，更换后未复测，待下一周期确认"
      },
      "alarm:hist-3": {
        "站点关系": "其他或未知",
        "告警": "仪器报警",
        "范围": "仪器报警",
        "发生时间": "2026-11-09T14:20:00",
        "归档": false,
        "现场反馈": "仪器进样堵塞，清洗进样系统后恢复正常"
      }
    },
    "comparison_status": "有参考案例",
    "comparison_rule": "历史信息仅供查漏。不得用其他事件证明当前结论。"
  }
}

## 本次执行标识
execution_id: <execution_id>
本次执行生成的报告包 ID 必须包含此 execution_id；同一事件的重试必须生成独立报告，不得覆盖其他执行已经生成的报告文件。
```
