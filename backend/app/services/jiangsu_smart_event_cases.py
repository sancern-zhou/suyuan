"""从江苏事件权威记录按需生成案例，不复制证据包或沿用执行摘要。

同时是定时任务 jiangsu_smart_event_ai_judgment 的业务案例来源。任务归属只认事件上
持久化的研判结果，不凭站点、相同事件类型或工作卡上的任务标识推定；现场结论现在
是否仍有效，由平台工单的操作记录重放得出（作废、更正、撤回、退回重做都会让旧结论
失效）。案例查询与业务记忆共用同一套资格、版本与归属校验，关闭业务记忆不影响案例查询。
"""
from __future__ import annotations

from collections import Counter
from functools import cached_property

from app.scheduled_tasks.business_memory import (
    EXPERIENCE_CHECK_HINT,
    REFERENCE_CHANGED,
    REFERENCE_MISSING,
    REFERENCE_VALID,
    BusinessCase,
    BusinessCaseSource,
    SourceSnapshot,
    build_case,
    register_business_case_source,
)
from app.scheduled_tasks.business_memory.eligibility import REASON_NO_OWNERSHIP, REASON_NOT_QUALIFIED
from app.services.jiangsu_smart_event_app_orders import FORM_SOURCE

JIANGSU_SMART_EVENT_CASE_SOURCE = "jiangsu_smart_event"
JIANGSU_SMART_EVENT_TASK_ID = "jiangsu_smart_event_ai_judgment"
# 记录了现场结论的反馈来源：平台告警工单完结回流、关联故障单的现场处理表单。
# 审核退回也写 event_feedback，但它是人工对研判的意见，不是现场的处置结论。
FIELD_FEEDBACK_SOURCES = frozenset({"platform_sync", FORM_SOURCE})
# 工作卡声称属于本任务、但没有研判结果佐证：旧库加载时曾统一补写过卡上的任务标识。
REASON_OWNERSHIP_UNVERIFIED = "ownership_unverified"


def _scope(event):
    return {str(t["tag_object"]) for t in event.get("clue_tags") or []
            if isinstance(t, dict) and t.get("tag_object")}


def _archived(event):
    return event.get("archived") is True or event.get("event_status") == "已归档"


def _records(event):
    for record in event.get("operation_records") or []:
        if isinstance(record, dict):
            yield record, record.get("details") if isinstance(record.get("details"), dict) else {}


def platform_order_states(event) -> dict[str, dict]:
    """按操作记录先后重放每张平台工单的当前状态。

    ``finished``：已完结（平台告警工单完结回流，或关联故障单提交了现场处理表单），
    ``conclusion`` 是当时记录里的现场结论（没有结构化结论时为空）；``voided``：平台作废；
    ``open``：完结后又回到流转中（如退回重做）。
    操作记录只追加不改写，所以某条结论现在是否还有效只能由全部记录重放得出。
    """
    orders: dict[str, dict] = {}
    for position, (record, details) in enumerate(_records(event)):
        code = str(details.get("work_order_code") or "").strip()
        if not code:
            continue
        state = {"code": code, "at": record.get("created_at"),
                 "operation_id": record.get("operation_id"), "position": position}
        key = code.casefold()
        old = orders.get(key, {})
        action = record.get("action")
        if action == "event_feedback" and details.get("source") in FIELD_FEEDBACK_SOURCES:
            status = "Finish"
        elif action in {"platform_order_sync", "case_order_recheck"}:
            status = details.get("order_status")
            if not status or (status == "Finish" and action == "platform_order_sync"):
                continue
        else:
            continue
        if status == "Finish":
            conclusion = str(details.get("field_conclusion") or "").strip() or None
            if old.get("state") == "finished" and old["conclusion"] == conclusion:
                continue
            orders[key] = {**state, "state": "finished", "conclusion": conclusion,
                           "phase": old.get("phase", 0) + 1}
        elif status == "Invalid" or old.get("state") == "finished":
            orders[key] = {**state, "state": "voided" if status == "Invalid" else "open",
                           "conclusion": None, "phase": old.get("phase", 0)}
    return orders


def effective_field_conclusion(event) -> tuple[str | None, dict | None]:
    """事件当前有效的现场结论及其生效记录；没有时为 ``(None, None)``。

    多张工单都有有效完结时取最近完结的一张。作废的工单、再次完结时结论被清空的
    工单（撤回）和退回重做中的工单，其结论都不再有效。
    """
    from app.services.jiangsu_smart_event_closure import APPROVED, MATCHED

    links = {code.casefold(): link for code, link in (event.get("app_fault_orders") or {}).items()}
    finished = []
    for key, state in platform_order_states(event).items():
        if state["state"] != "finished":
            continue
        link = links.get(key)
        if link is not None and not (
            link.get("match") == MATCHED and link.get("orderStatus") == "Finish"
            and link.get("approval") == APPROVED and link.get("fault_relation") == "同一故障"
            and not link.get("error")
        ):
            continue
        finished.append(state)
    if not finished:
        return None, None
    latest = max(finished, key=lambda state: state["position"])
    return latest["conclusion"], latest


def business_case(event):
    """事件当前的案例视图：有效现场结论（可能为空）与归档状态；两者皆无时不是案例。"""
    if event.get("tracking_result") in {"自动归档·未建单", "未闭环·跟踪超期"}:
        return None
    result, record = effective_field_conclusion(event)
    if not _archived(event) and not result:
        return None
    return {
        "event_id": event["event_id"], "review_id": event.get("review_id"),
        "operation_id": (record or {}).get("operation_id"),
        "phase": (record or {}).get("phase"), "effective_at": (record or {}).get("at"),
        "order": (record or {}).get("code"), "result": result,
        "archived": _archived(event), "scope": sorted(_scope(event)),
        "symptom": event.get("primary_clue_tag"), "site_id": event.get("site_id"),
        "start": event.get("event_start_time"),
        "closure_summary": (event.get("closure_case") or {}).get("summary"),
        "model_hypothesis": event.get("ai_event_type"),
        "manual_decision": event.get("manual_final_event_type"),
    }


def case_from_event(event, *, allowed_types=frozenset({EXPERIENCE_CHECK_HINT})) -> BusinessCase | None:
    """按有效业务状态投影一例；归档与有效现场结论均无时返回 None。

    归纳输入包含症状、影响对象、站点、现场结论及单独标注的闭环摘要；原始审核意见、操作人与
    附件不进入案例。版本只随这些业务内容变化：叙事文字、附件、反馈轮次和事件上的
    其他更新都不改变版本；结论被更正、撤回或作废则一定改变。江苏首版没有核实根因
    或处置效果的可靠字段，不放开对应经验类型。
    """
    view = business_case(event)
    if view is None:
        return None
    text = view["result"]
    summary = view.get("closure_summary")
    refs = [ref for ref in (
        {"kind": "review", "id": view["review_id"]} if view["review_id"] else None,
        {"kind": "operation", "id": view["operation_id"]} if view["operation_id"] else None,
        {"kind": "work_order", "id": view["order"]} if view["order"] else None,
    ) if ref]
    return build_case(
        case_id=view["event_id"],
        archived=view["archived"],
        field_conclusion=bool(text),
        context={
            "症状": view["symptom"] or "未知", "影响对象": view["scope"],
            "站点": event.get("site_name") or view["site_id"] or "未知",
            **({"闭环研判（模型总结，非核实事实）": summary} if summary else {}),
        },
        verified_facts={},
        handling={"现场反馈": text} if text else {},
        evidence_refs=refs,
        occurred_at=view["start"],
        archive_effective_at=event.get("archived_at"),
        field_effective_at=view["effective_at"] if text else None,
        source_version=f"{view['order'].casefold()}:{view['phase']}" if text else None,
        allowed_types=allowed_types,
    )


def claimed_event_ids(store, task_id) -> set[str]:
    """工作卡声称属于本任务的事件。卡片上的任务标识可能来自旧库补写，只作初筛。"""
    return {
        str(card.get("event_id")) for card in store.get("tasks") or []
        if isinstance(card, dict) and card.get("task_type") == "ai_judgment" and card.get("event_id")
        and card.get("scheduled_task_id") == task_id
    }


def ownership_reason(store, event, task_id) -> str | None:
    """任务归属只在来源端核对；返回排除原因，None 表示归属成立。

    归属的证据是事件上持久化的研判结果：``ai_judgment`` 或任一轮 ``judgment_history``
    写明出自本任务。工作卡上的 ``scheduled_task_id`` 只用来区分"从未进入本任务"与
    "卡片声称属于本任务但没有研判结果佐证"，不单独作为归属依据。
    """
    judgments = [event.get("ai_judgment"), *(event.get("judgment_history") or [])]
    if any(isinstance(item, dict) and item.get("task_id") == task_id for item in judgments):
        return None
    return REASON_OWNERSHIP_UNVERIFIED if str(event.get("event_id")) in claimed_event_ids(store, task_id) \
        else REASON_NO_OWNERSHIP


def owned_event_ids(store, task_id) -> set[str]:
    """归属成立的全部事件：研判结果证实出自本任务。需要完整事件记录。"""
    return {
        str(event.get("event_id")) for event in store.get("events") or []
        if isinstance(event, dict) and event.get("event_id") and ownership_reason(store, event, task_id) is None
    }


def related_cases(current, index, load, *, limit=8):
    """按告警特征召回，独立事件去重，优先展示现场处置及范围差异。"""
    symptom = current.get("primary_clue_tag")
    if not symptom:
        return {}
    scope = _scope(current)
    excluded = {current["event_id"], *(current.get("merged_alarm_ids") or [])}
    candidates = {}
    for row in index:
        key = row["event_id"]
        if (key in excluded or excluded.intersection(row.get("merged_alarm_ids") or [])
                or row.get("primary_clue_tag") != symptom
                or not (_archived(row) or row.get("has_field_result"))):
            continue
        same_site = bool(current.get("site_id") and current["site_id"] == row.get("site_id"))
        candidates[key] = (bool(row.get("has_field_result")), bool(scope and scope == _scope(row)),
                           same_site, row.get("event_start_time") or "", key)
    ids = sorted(candidates, key=candidates.get, reverse=True)[:limit]
    if not ids:
        return {}
    rows = load(event_ids=set(ids))["events"]
    cases = {row["event_id"]: case for row in rows if row.get("event_id") in ids
             and row.get("primary_clue_tag") == symptom and (case := business_case(row))}
    ordered = [cases[key] for key in ids if key in cases]
    if not ordered:
        return {}
    first = ordered[0]
    other = next((c for c in ordered[1:] if c["result"] and c["result"] != first["result"]),
                 ordered[1] if len(ordered) > 1 else None)
    return {c["event_id"]: {
        "站点关系": "同站" if c["site_id"] and c["site_id"] == current.get("site_id") else "其他或未知",
        "告警": symptom, "范围": "、".join(c["scope"]) or "未知", "发生时间": c["start"],
        **({"闭环研判（模型总结）": _excerpt(c["closure_summary"])} if c.get("closure_summary") else {}),
        "归档": c["archived"], "现场反馈": _excerpt(c["result"]),
    } for c in (first, other) if c}


def _excerpt(result):
    if not result:
        return "无结构化现场结论，根因未核实"
    return result if len(result) <= 180 else result[:170] + "…（已截断）"


class JiangsuSmartEventCaseSource(BusinessCaseSource):
    """智能事件业务案例来源：只服务 jiangsu_smart_event_ai_judgment，只支持核查提示。"""

    key = JIANGSU_SMART_EVENT_CASE_SOURCE
    task_ids = frozenset({JIANGSU_SMART_EVENT_TASK_ID})
    experience_types = frozenset({EXPERIENCE_CHECK_HINT})

    def __init__(self, service=None):
        self._service = service

    @cached_property
    def service(self):
        if self._service is None:
            from app.services.jiangsu_smart_event import JiangsuSmartEventService

            self._service = JiangsuSmartEventService()
        return self._service

    def list_cases(self, task) -> SourceSnapshot:
        # _load_store 已套用审核记录的有效状态：归档、退回、待反馈。
        store = self.service._load_store()
        cases, excluded = [], Counter()
        for event in store.get("events") or []:
            if not isinstance(event, dict) or not event.get("event_id"):
                continue
            view = case_from_event(event, allowed_types=self.experience_types)
            if view is None:
                excluded[REASON_NOT_QUALIFIED] += 1
                continue
            reason = ownership_reason(store, event, task.task_id)
            if reason is not None:
                excluded[reason] += 1
                continue
            cases.append(view)
        return SourceSnapshot.ok(cases, excluded)

    def verify_references(self, task, references) -> dict[str, str]:
        wanted = {str(ref["case_id"]): str(ref["version"]) for ref in references}
        if not wanted:
            return {}
        store = self.service._load_store(event_ids=set(wanted))
        # 按需加载时未选中的事件只剩元数据引用（dict 子类），不能当作完整记录核验。
        events = {str(item.get("event_id")): item for item in store.get("events") or []
                  if type(item) is dict and item.get("event_id")}
        outcome: dict[str, str] = {}
        for case_id, version in wanted.items():
            event = events.get(case_id)
            view = case_from_event(event, allowed_types=self.experience_types) if event else None
            if event is None or view is None or ownership_reason(store, event, task.task_id) is not None:
                outcome[case_id] = REFERENCE_MISSING
            elif view.version == version:
                outcome[case_id] = REFERENCE_VALID
            else:
                outcome[case_id] = REFERENCE_CHANGED
        return outcome

    def current_case_ids(self, task, event) -> frozenset[str]:
        if event is None:
            return frozenset()
        return frozenset({str((getattr(event, "attributes", None) or {}).get("smart_event_id") or event.event_id)})

    def claimed_event_ids(self, task_id: str | None = None) -> set[str]:
        """工作卡声称属于本任务的事件，只作初筛：文件模式读列表索引，数据库模式按列查询。"""
        task_id = task_id or JIANGSU_SMART_EVENT_TASK_ID
        service = self.service
        if service._db_mode():
            from app.db.sync_bridge import run_db
            from app.services.jiangsu_smart_event_db import claimed_event_ids_async

            return run_db(claimed_event_ids_async(task_id))
        return claimed_event_ids(service._load_list_store(), task_id)

    def related(self, event, index_rows, *, task_id: str | None = None, limit=8) -> dict:
        """独立案例检索：先按归属初筛，再按症状、范围与站点比较，排除当前及已合并事件。

        列表索引里没有研判结果，初筛只能看工作卡声称的任务；命中后加载完整记录，
        逐个用研判结果证实归属，未证实的剔除。
        """
        task_id = task_id or JIANGSU_SMART_EVENT_TASK_ID
        claimed = self.claimed_event_ids(task_id)
        rows = [row for row in index_rows or []
                if isinstance(row, dict) and str(row.get("event_id")) in claimed]

        def verified_load(event_ids):
            store = self.service._load_store(event_ids=event_ids)
            return {"events": [item for item in store.get("events") or []
                               if type(item) is dict and ownership_reason(store, item, task_id) is None]}

        return related_cases(event, rows, verified_load, limit=limit)


def register_case_source() -> JiangsuSmartEventCaseSource:
    """幂等注册；由项目默认任务同步在进程启动时调用。"""
    return register_business_case_source(JiangsuSmartEventCaseSource())
