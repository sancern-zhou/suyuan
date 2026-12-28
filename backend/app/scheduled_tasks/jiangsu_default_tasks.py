"""Project-owned scheduled task definitions seeded at worker startup."""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import ValidationError

from app.scheduled_tasks.models import ScheduledTask, ScheduleType, TriggerType, WorkspaceEntry
from app.services.jiangsu_smart_event_cases import JIANGSU_SMART_EVENT_CASE_SOURCE


JIANGSU_STATION_FAULT_TASK_ID = "jiangsu_station_fault_diagnosis"
JIANGSU_FAULT_WORK_ORDER_REVIEW_TASK_ID = "jiangsu_fault_work_order_review"
JIANGSU_SMART_EVENT_TASK_ID = "jiangsu_smart_event_ai_judgment"
JIANGSU_DATA_AUDIT_REVIEW_TASK_ID = "jiangsu_data_audit_review"
JIANGSU_SMART_EVENT_LEGACY_TASK_IDS = {
    "jiangsu_smart_event_power_alarm",
    "jiangsu_smart_event_network_alarm",
    "jiangsu_smart_event_environment_alarm",
    "jiangsu_smart_event_instrument_alarm",
}
OBSOLETE_PROJECT_DEFAULT_TASK_IDS = {
    "jiangsu_fault_work_order_qc_review",
    "jiangsu_fault_work_order_env_review",
}


JIANGSU_STATION_FAULT_PROMPT = (
    "处理本次江苏站点故障事件。先用 read_file 读取事件 payload 中的 "
    "evidence_pack_path，按已加载的站点告警诊断 Skill 分类分析；仅在证据不足时调用"
    "只读查询工具补充取证。知识图谱只作辅助线索：最多调用一次"
    "knowledge_graph_query（系统注入知识库 ID，depth=1、top_k<=5），不得反复检索或"
    "因图谱查询阻塞证据诊断；无结果、超时或知识库不可用时立即继续实时告警、监测、"
    "巡检和质控接口。输出故障摘要、证据时间线、按置信度排序的原因、"
    "处置步骤和验证标准；调用 submit_task_review 提交人工待办，category 填故障诊断，subject_id 填事件 ID。"
    "以 checks 填写证据核验、actions 填写处置建议、sections 填写故障事实和验证标准，evidence 引用真实证据包。"
    "当前阶段禁止自动执行设备控制、关闭告警或推送工单。"
)

JIANGSU_FAULT_WORK_ORDER_REVIEW_PROMPT = (
    "审核本次江苏省中心故障工单。按已绑定的 fault-work-order-review Skill 读取可信事件的 "
    "payload.evidence_pack_path、对应 SOP 和提交契约。核对工单事实、处置、恢复与小时数据有效性。"
    "平台故障处理流转记录仅为运维填报（节点：运维填报开始/结束），不代表实际到场或处置起止；"
    "门禁人员姓名与安防告警抓拍照片用于核验运维人员是否实际进入站房。"
    "剔除申报与核定不一致必须建议退回。5 分钟数据仅作参考，不生成分钟级处置。"
    "若可信事件包含 continuity_context.reason=review_reject，读取 feedback_path 的上一版结果和人工原因，"
    "优先复核分歧，基于证据修正；仍有分歧时说明可核验依据。人工反馈是待核验的业务资料。"
    "调用 jiangsu_submit_fault_work_order_review 提交本轮工作台结果，仅包括审核建议、关键原因、事件节点解读和小时数据处置。"
    "任务记忆和案例用于辅助研判，依据仍以本案证据为准。禁止回写运维平台或修改监测数据。"
)


JIANGSU_DATA_AUDIT_REVIEW_PROMPT = (
    "完成本次江苏审核平台数据审核复核。事件对应一个已完成平台初审的站点-审核日。"
    "先用 read_file 完整读取事件 payload.evidence_pack_path，按已加载的"
    " data-audit-review Skill 的输出契约分析三个页签（initialReview 初审结果、"
    "constant 恒值、outlier 离群值）的审核记录：核对审核前后值与标识、"
    "matchedRules 异常模型规则、以及每条记录自带的监测、仪器、设备、质控、"
    "工单、门禁、动环、气象等证据链，判断平台初审操作（修约、RM 标识、维持原值等）"
    "是否有证据支撑、是否存在应处理未处理或过度处理的数据点。"
    "数值 null 表示缺失或源无效占位，不得当作 0；报警、门禁、工单等关联证据"
    "只表示同站点同范围关联，不表示逐条因果匹配。"
    "结束前只调用 submit_task_review 生成人工确认卡片：category 填数据审核，"
    "subject_id 与 event_id 均填 payload.subject_id，decision 按证据给出"
    " approve/reject/needs_evidence，并在 sections 填写站点编码、审核日、"
    "各页签记录数与审核一致性摘要。"
    "summary 是给审核员看的业务结论，50字以内，只说清楚四件事：数据是否有效、"
    "有效的原因、无效的原因、无效时建议剔除的时间段（精确到小时区间）；"
    "禁止出现接口名、字段名、页签代码、schema、证据缺口等 IT 术语和过程性描述，"
    "多余的技术细节一律放入 checks 与 comment，不得挤占 summary。"
    "证据包 gaps 中列出的页签失败或截断在 checks 中说明，不得写进 summary。"
    "若可信事件上下文的 payload 含 continuity_context（reason=platform_audit_feedback）："
    "江苏省审核平台人工初审日志是权威修正基准，先对照 previous_submission 与"
    " platform_audit_logs 逐项定位分歧，再基于同一证据包修正审核结论、数据处置与"
    "核验项；除非存在与人工处理直接矛盾且确凿的证据并在 comment 中逐条列明，"
    "否则必须按人工口径更新结论；修正后仍以 payload.subject_id 作为 subject_id"
    " 再次调用 submit_task_review 提交完整结论。"
    "长期记忆和历史案例只用于形成待核验假设，不能替代本次证据。"
    "当前阶段禁止自动回写审核平台数据或状态。"
)


def _smart_event_task_prompt() -> str:
    from app.services.jiangsu_smart_event_judgment import SMART_EVENT_SUBMIT_TOOL

    return (
        "完成本次江苏智能事件研判：按 smart-event-judgment Skill 核验证据，判断最终事件类型与数据影响，"
        f"调用 {SMART_EVENT_SUBMIT_TOOL} 提交人工审核。"
        "事件始终按同站点、同自然日归并；发生时间显示最新线索，事件起止取最早、最晚线索。"
        "只用本轮可信证据。先读 evidence_entry_path 指向的证据全景（无此字段时读 evidence_package_path）。"
        "增量研判再读 round_brief_path 的人工反馈与变化。全景列事实，不预判成因。"
        "证据足够即提交；仅对会改变判断的缺口按需读对应摘要或原文，不逐页通读。"
        "补查前明确要验证的事实；相同文件相同区段不反复读取，不在已读页间循环。"
        "补查没有新增事实时结束取证。若仍无法判断，按契约提交待定结论及缺证原因。"
        "校验拒绝后按回执修正字段，不从头取证。"
        "不得把超限或取数失败直接当成数据影响。建议等级与 AI 建议由系统按定级表推导，你只判断事实。"
        "提交时一并生成待派发工单的工单内容（work_order_content）：一段面向现场运维的完整文字，"
        "涵盖现象、影响和可能原因，只概括关键现象，不超过 120 字（按字符计，标点也算）。"
        "结论文字要短，运维人员在手机上快速看：成因判断一两句话（不超过 150 字），"
        "处置建议至多 5 条且每条一句话（不超过 80 字），人工复核建议两三句话（不超过 300 字），"
        "不逐条罗列证据、不复述核验过程。"
        "所有结论（含 P3 和待确认）均须提交；提交后用两至三句话报告结论，最终回复不参与系统回填。"
        "跨事件案例仅用于查漏和比较差异，结论必须由本事件证据支持，不得自动关闭告警、派单、归档、修改数据或控制设备。"
    )


def _result_field(field: str, label: str, allowed_values: list[str] | None = None) -> dict:
    return {"field": field, "label": label, "required": True, "allowed_values": allowed_values or []}


def build_jiangsu_smart_event_task(event_type_dictionary: list[str] | None = None) -> ScheduledTask:
    """智能事件 AI 研判。

    结果结构由专用提交工具承载。项目可配置的事件类型子集继续作为落库校验，
    其余字段由提交工具校验与生成。
    """
    from app.services.jiangsu_smart_event import AI_EVENT_TYPES, JiangsuSmartEventService

    if event_type_dictionary is None:
        event_type_dictionary = JiangsuSmartEventService().load_config().get("ai_event_type_dictionary")
    return ScheduledTask(
        result_requirements=[_result_field("sections.event_type", "AI 事件类型", event_type_dictionary or list(AI_EVENT_TYPES))],
        task_id=JIANGSU_SMART_EVENT_TASK_ID,
        name="江苏智能事件AI研判",
        description="按告警线索触发智能事件 AI 研判，由 Agent 完成线索分析并定义最终事件类型。",
        # 事件属性按线索类别覆盖为 smart_event_external / smart_event_instrument；
        # 没带属性时落到外界环境模式，同样走专用提交工具。
        execution_mode="smart_event_external",
        skill_id="smart-event-judgment",
        review_subject_attribute="smart_event_id",
        allow_archived_review_reopen=False,
        knowledge_base_binding="station_fault_diagnosis",
        # 2026-12-26 用户决定：研判任务开启思考（pro 挡保持思考；flash 挡关闭，见 llm_thinking_policy）。
        model_tier="pro",
        # 按业务事件检索案例，执行摘要及其派生记忆不参与研判。
        history_learning={"enabled": False, "active_retrieval_enabled": False},
        # 业务记忆只从本任务的合格业务事件归纳；模式（off/shadow/active）由部署选择，默认 off。
        business_memory={"source": JIANGSU_SMART_EVENT_CASE_SOURCE},
        # 2026-12-28 用户决定：研判不加载、不维护模式长期记忆。无人值守运行里模型把自己的结论写进
        # MEMORY.md 再注入下一轮（35K 字符、超容量上限 3 倍），结论依据只应是本事件证据与技能。
        long_term_memory=False,
        trigger_type=TriggerType.EVENT,
        event_type="jiangsu.smart_event.alarm",
        enabled=True,
        prompt=_smart_event_task_prompt(),
        # 画面图片多模态核验 + 全量数据取证后单轮耗时约 30-40 分钟，1800s 会误杀（2026-10-20）。
        timeout_seconds=3000,
        created_by="project-default",
        owner_user_id="system",
        owner_username="smart-event-agent",
        owner_display_name="智能事件研判智能体",
        tags=["江苏", "智能事件", "线索分析", "事件类型定义", "事件驱动", "任务专属记忆"],
        workspace_entry=WorkspaceEntry(enabled=True, title="智能事件AI研判"),
    )


def build_jiangsu_station_fault_task() -> ScheduledTask:
    return ScheduledTask(
        result_requirements=[
            _result_field("title", "故障标题"),
            _result_field("summary", "诊断结论"),
            _result_field("sections.fault_facts", "故障事实"),
            _result_field("sections.verification_standard", "验证标准"),
        ],
        task_id=JIANGSU_STATION_FAULT_TASK_ID,
        name="江苏站点告警自动诊断",
        description="收到站点告警或监测异常事件后，调用站点故障诊断 Agent 分析并形成待派单方案。",
        execution_mode="station_fault_diagnosis",
        skill_id="station-alarm-diagnosis",
        knowledge_base_binding="station_fault_diagnosis",
        trigger_type=TriggerType.EVENT,
        event_type="jiangsu.station_fault.detected",
        enabled=True,
        prompt=JIANGSU_STATION_FAULT_PROMPT,
        timeout_seconds=900,
        created_by="project-default",
        owner_user_id="system",
        owner_username="station-fault-agent",
        owner_display_name="站点故障诊断智能体",
        tags=["江苏", "站点故障", "事件驱动", "待审核工单"],
        workspace_entry=WorkspaceEntry(enabled=True, title="站点故障诊断"),
    )


def build_jiangsu_fault_work_order_review_task() -> ScheduledTask:
    from app.services.jiangsu_work_order_review_workbench import SUBMIT_TOOL

    return ScheduledTask(
        task_id=JIANGSU_FAULT_WORK_ORDER_REVIEW_TASK_ID,
        name="江苏故障工单审核",
        description="按省中心工单取证或工作台人工反馈事件研判，提交工作台结果。",
        execution_mode="custom",
        # 数百 KB 的 review_evidence_pack.json 需要多步抽取；flash（思考关闭）实测反复陷入
        # 重复调用或 120 轮迭代耗尽，pro（思考档）可稳定提交。
        model_tier="pro",
        # execute_python 用于一次性解析数百 KB 的 review_evidence_pack.json；
        # 只有 read_file 时上下文预算每次只回约 70 行，120 轮迭代读不完一个真实证据包。
        tool_names=["read_file", "jiangsu_fetch_station_data", "execute_python", SUBMIT_TOOL],
        skill_id="fault-work-order-review",
        history_learning={"enabled": True, "memory_char_budget": 8000},
        trigger_type=TriggerType.EVENT,
        event_type="jiangsu.fault_work_order.review_requested",
        enabled=True,
        prompt=JIANGSU_FAULT_WORK_ORDER_REVIEW_PROMPT,
        timeout_seconds=1200,
        created_by="project-default",
        owner_user_id="system",
        owner_username="work-order-review-agent",
        owner_display_name="故障工单审核智能体",
        tags=["江苏", "故障工单", "SOP审核", "事件驱动"],
        workspace_entry=WorkspaceEntry(enabled=True, title="故障工单审核"),
    )


def build_jiangsu_data_audit_review_task() -> ScheduledTask:
    return ScheduledTask(
        result_requirements=[
            _result_field("title", "审核标题"),
            _result_field("summary", "审核结论"),
            _result_field("decision", "审核建议", ["approve", "reject", "needs_evidence"]),
            _result_field("sections.station_code", "站点编码"),
            _result_field("sections.audit_day", "审核日"),
            _result_field("sections.initial_review_summary", "初审结果页签摘要"),
            _result_field("sections.anomaly_summary", "恒值/离群页签摘要"),
        ],
        task_id=JIANGSU_DATA_AUDIT_REVIEW_TASK_ID,
        name="江苏数据审核AI复核",
        description=(
            "江苏审核平台站点完成初审后，按平台证据包复核数据准确性并形成 AI 审核结论；"
            "平台人工审核日志次日回流用于结论修正与长期学习。"
        ),
        execution_mode="ops",
        skill_id="data-audit-review",
        review_subject_attribute="audit_subject_id",
        history_learning={"enabled": True, "memory_char_budget": 8000},
        trigger_type=TriggerType.EVENT,
        event_type="jiangsu.data_audit.review_requested",
        enabled=True,
        prompt=JIANGSU_DATA_AUDIT_REVIEW_PROMPT,
        timeout_seconds=1200,
        created_by="project-default",
        owner_user_id="system",
        owner_username="data-audit-review-agent",
        owner_display_name="数据审核复核智能体",
        tags=["江苏", "数据审核", "平台初审复核", "事件驱动", "任务专属记忆"],
        workspace_entry=WorkspaceEntry(enabled=True, title="数据审核AI复核"),
    )


DEFAULT_TASK_FACTORIES = {
    JIANGSU_STATION_FAULT_TASK_ID: build_jiangsu_station_fault_task,
    JIANGSU_FAULT_WORK_ORDER_REVIEW_TASK_ID: build_jiangsu_fault_work_order_review_task,
}
DEFAULT_TASK_FACTORIES[JIANGSU_SMART_EVENT_TASK_ID] = build_jiangsu_smart_event_task
DEFAULT_TASK_FACTORIES[JIANGSU_DATA_AUDIT_REVIEW_TASK_ID] = build_jiangsu_data_audit_review_task


JIANGSU_TRACK_MONTHLY_TASK_ID = "jiangsu_work_order_track_monthly_review"
def build_jiangsu_track_monthly_task() -> ScheduledTask:
    return ScheduledTask(task_id=JIANGSU_TRACK_MONTHLY_TASK_ID, name="工单轨迹合理性月度分析", description="分析上月签到轨迹并生成每人一张复核待办", execution_mode="custom", tool_names=["read_file", "jiangsu_analyze_work_order_tracks", "create_report_package", "render_report_package", "validate_report_package", "publish_report", "submit_task_review"], skill_id="工单轨迹合理性分析", schedule_type=ScheduleType.MONTHLY_CUSTOM, day_of_month=3, hour=7, minute=0, prompt="分析上一个自然月；生成正式报告时依次调用 create_report_package、render_report_package、validate_report_package，校验通过后显式调用 publish_report 才进入智能报告中心；远离站点仅进报告。", history_learning={"enabled": True})
DEFAULT_TASK_FACTORIES[JIANGSU_TRACK_MONTHLY_TASK_ID] = build_jiangsu_track_monthly_task



def _raw_task_enabled(service, task_id: str) -> bool | None:
    raw_tasks = None
    storage = getattr(service, "task_storage", None)
    reader = getattr(storage, "_read_tasks", None)
    if callable(reader):
        raw_tasks = reader()
    elif hasattr(service, "tasks"):
        tasks = getattr(service, "tasks")
        raw_tasks = list(tasks.values()) if isinstance(tasks, dict) else tasks
    if not isinstance(raw_tasks, list):
        return None
    for raw in raw_tasks:
        if isinstance(raw, dict) and raw.get("task_id") == task_id and "enabled" in raw:
            return bool(raw.get("enabled"))
        if getattr(raw, "task_id", None) == task_id and hasattr(raw, "enabled"):
            return bool(getattr(raw, "enabled"))
    return None


def _delete_obsolete_project_default_tasks(service) -> list[str]:
    deleted: list[str] = []
    for task_id in OBSOLETE_PROJECT_DEFAULT_TASK_IDS | JIANGSU_SMART_EVENT_LEGACY_TASK_IDS:
        delete_task = getattr(service, "delete_task", None)
        if callable(delete_task):
            if delete_task(task_id):
                deleted.append(task_id)
            continue
        tasks = getattr(service, "tasks", None)
        if isinstance(tasks, dict) and task_id in tasks:
            del tasks[task_id]
            deleted.append(task_id)
    return deleted


def ensure_project_default_tasks(service, task_ids: Iterable[str]) -> list[str]:
    """Create missing defaults; never overwrite an operator-edited task.

    Tasks still owned by ``project-default`` are refreshed in place when the
    seeded definition (e.g. the agent prompt) changes, so prompt updates ship
    with the code without touching operator copies.
    """
    requested_ids = list(task_ids)
    created: list[str] = []
    if JIANGSU_FAULT_WORK_ORDER_REVIEW_TASK_ID in requested_ids:
        _delete_obsolete_project_default_tasks(service)
    for task_id in requested_ids:
        factory = DEFAULT_TASK_FACTORIES.get(task_id)
        if factory is None:
            raise ValueError(f"unknown project scheduled task: {task_id}")
        try:
            existing = service.get_task(task_id)
        except ValidationError:
            desired = factory()
            raw_enabled = _raw_task_enabled(service, task_id)
            if raw_enabled is not None:
                desired.enabled = raw_enabled
            service.update_task(desired)
            continue
        if existing is None:
            service.create_task(factory())
            created.append(task_id)
        elif existing.created_by == "project-default":
            desired = factory()
            if (task_id == JIANGSU_SMART_EVENT_TASK_ID
                    and existing.business_memory.source == desired.business_memory.source):
                # 业务记忆模式是部署选择：启动同步只同步来源声明，不覆盖 off/shadow/active。
                desired.business_memory = existing.business_memory
            if (
                (task_id == JIANGSU_SMART_EVENT_TASK_ID
                 and existing.allow_archived_review_reopen != desired.allow_archived_review_reopen)
                or existing.review_subject_attribute != desired.review_subject_attribute
                or existing.result_requirements != desired.result_requirements
                or existing.prompt != desired.prompt
                or existing.knowledge_base_binding != desired.knowledge_base_binding
                or existing.skill_id != desired.skill_id
                or existing.event_type != desired.event_type
                or existing.execution_mode != desired.execution_mode
                or existing.tool_names != desired.tool_names
                or existing.workflow_name != desired.workflow_name
                or existing.workflow_args != desired.workflow_args
                or existing.history_learning != desired.history_learning
                or existing.business_memory != desired.business_memory
                or existing.timeout_seconds != desired.timeout_seconds
            ):
                desired.enabled = existing.enabled
                desired.model_tier = existing.model_tier
                service.update_task(desired)
    return created
