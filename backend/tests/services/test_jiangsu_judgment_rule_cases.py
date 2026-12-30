"""P0-03：同一组固定证据分别走正式规则与工作台协作规则的四组判例。

每组判例包含两侧证据：
- formal：正式任务链路中可机器执行的规则（提交校验、状态机、SOP 路由约束）；
- collaboration：工作台只读协作规则文档（skills/*/references/workbench-judgment-rules.md）
  与两个模式提示词中的路由条款。

真实模型在同一证据下两条链路的最终文字一致性属 P0-08 现场验收，不在本文件模拟。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services import jiangsu_work_order_review as orders
from app.services import jiangsu_work_order_review_workbench as workbench
from app.services import task_review

REPO_ROOT = Path(__file__).resolve().parents[3]
SKILLS = REPO_ROOT / "projects" / "jiangsu-ops" / "skills"

ORDER_RULES = (SKILLS / "fault-work-order-review" / "references" / "workbench-judgment-rules.md"
               ).read_text(encoding="utf-8")
EVENT_RULES = (SKILLS / "smart-event-judgment" / "references" / "workbench-judgment-rules.md"
               ).read_text(encoding="utf-8")
ORDER_SKILL = (SKILLS / "fault-work-order-review" / "SKILL.md").read_text(encoding="utf-8")
EVENT_SKILL = (SKILLS / "smart-event-judgment" / "SKILL.md").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def isolated_registry(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "data_registry_dir", str(tmp_path))
    monkeypatch.setenv("TASK_REVIEW_STORAGE", "file")
    return tmp_path


def _package(code="FA260914000000000000001"):
    return {
        "working_order_code": code,
        "title": "PM10 数据异常",
        "site_name": "阜宁滨湖高级中学",
        "site_id": "3077A",
        "pollutant": "PM10",
        "window": {"start_time": "2026-09-14 00:00:00", "end_time": "2026-09-15 00:00:00"},
        "sources": {"station_hour": {"status": "success", "record_count": 1,
                                     "data": {"points": [{"time": "2026-09-14 10:00:00", "value": 120}]}}},
    }


CASE_REJECT_ACCEPT = {
    "evidence": {"decision": "reject", "comment": "建议退回：申报剔除区间与核定不一致。",
                 "human_verdict": "pass", "human_reason": ""},
    "formal_rule": "人工认可 AI 的退回建议可以通过本轮 AI 审核",
    "collab_rule": "审核人认可 AI 的退回建议时，可以在本轮 AI 审核上选择",
}
CASE_NEEDS_EVIDENCE = {
    "evidence": {"decision": "needs_evidence", "comment": "核心剔除边界来源缺失。"},
    "formal_rule": "needs_evidence → 待补证",
    "collab_rule": "核心证据缺失或冲突……说明需要补证",
}
CASE_REBACKFILL = {
    "evidence": {"note": "维修完成 10:00，监测恢复 12:00，补传 15:00 可见。"},
    "formal_rule": "补传要区分原始观测时刻与数据恢复可见时刻",
    "collab_rule": "补传要区分原始观测时刻与数据恢复可见时刻",
}
CASE_MIXED_CLUES = {
    "evidence": {"clues": ["颗粒物突降（人为干扰方向）", "区域同步升高（环境方向）"]},
    "formal_rule": "不同原因分项解释，保留全部已核验事实",
    "collab_rule": "同一事件含多类线索时分开说明，保留混合线索的反证",
}


def test_case_1_accepting_ai_reject_suggestion_passes_this_review(isolated_registry):
    """判例一：AI 建议退回 ≠ 人工不认可；认可退回建议时本轮可通过。"""
    code = "FA260914000000000000001"
    orders.save_evidence(_package(code))
    record = {
        "review_id": workbench.review_id_for(code),
        "subject_id": code, "category": "工单审核",
        "task_id": "jiangsu_fault_work_order_review", "execution_id": "exec-case1",
        "title": "故障工单审核", "summary": "", "decision": "reject",
        "comment": CASE_REJECT_ACCEPT["evidence"]["comment"],
        "status": "pending_review", "version": 1,
        "updated_at": "2026-09-14T12:00:00+08:00",
        "review_basis": ["SOP-02"], "checks": [], "data_impact": [],
        "sections": [], "human_decision": None, "history": [],
    }
    task_review.save_review(record)
    orders.link_review(code, {"review_id": record["review_id"], "decision": "reject"})

    projected = workbench.submit_feedback(
        code, review_id=record["review_id"], version=1, verdict="pass",
        reason=CASE_REJECT_ACCEPT["evidence"]["human_reason"],
        actor={"user_id": "u1", "username": "reviewer"},
    )

    # formal：认可 AI 退回建议 → 本轮 AI 审核通过归档，而不是进入不通过表单。
    assert projected["status"] == workbench.STATUS_TEXT["passed"]
    assert projected["feedback_verdict"] == "pass"
    updated = task_review.load_review(record["review_id"])
    assert updated["status"] == "archived"
    assert updated["decision"] == "reject"  # AI 意见保持原样，不被改写
    # collaboration：同一语义在工作台规则中成文。
    assert CASE_REJECT_ACCEPT["collab_rule"] in ORDER_RULES
    assert "自动带入不通过表单" in ORDER_RULES


def test_case_2_insufficient_core_evidence_maps_to_pending_supplement(isolated_registry):
    """判例二：核心证据缺失 → needs_evidence（待补证）；辅助缺失不单独退回。"""
    code = "FA260914000000000000002"
    orders.save_evidence(_package(code))
    entry = orders.attach_judgment(code, {
        "review_id": "review_case2", "version": 1, "subject_id": code,
        "updated_at": "2026-09-15T10:00:00+08:00",
        "submission": {
            "decision": CASE_NEEDS_EVIDENCE["evidence"]["decision"],
            "comment": CASE_NEEDS_EVIDENCE["evidence"]["comment"],
            "data_impact": [], "checks": [], "sections": [], "review_basis": ["SOP-02"],
        },
    })

    # formal：needs_evidence 的状态机落点是「待补证」，不是退回。
    assert entry["status"] == orders._DECISION_STATUS["needs_evidence"] == "待补证"
    # collaboration：同一判定的两面——核心缺失要补证，辅助缺失不单独退回。
    assert "说明需要补证" in ORDER_RULES
    assert "不单独构成退回理由" in ORDER_RULES


def test_case_3_backfill_distinguishes_observation_from_visibility():
    """判例三：补传场景区分原始观测时刻与恢复可见时刻。"""
    # formal（正式技能正文约束，模型提交契约围绕它执行）：
    assert "补传" in ORDER_SKILL
    # collaboration（工作台规则，同一口径成文）：
    assert "补传要区分原始观测时刻与数据恢复可见时刻" in ORDER_RULES == CASE_REBACKFILL["collab_rule"] or \
        "补传要区分原始观测时刻与数据恢复可见时刻" in ORDER_RULES
    # 两侧行号无关，但条款语义必须成对出现，避免单侧漂移。
    assert ORDER_SKILL.count("补传") >= 1 and ORDER_RULES.count("补传") >= 1


def test_case_4_mixed_clues_keep_counter_evidence():
    """判例四：混合线索分项核验并保留反证，不混成一句结论。"""
    assert "不同原因分项解释" in EVENT_SKILL
    assert CASE_MIXED_CLUES["collab_rule"] in EVENT_RULES
    # 两类线索方向在协作规则中分别成文（环境 vs 干扰），与正式技能的类型字典对齐。
    assert "真实污染过程" in EVENT_RULES and "人为干扰" in EVENT_RULES
    assert "event-type-dictionary" in EVENT_SKILL


def test_negative_reading_needs_independent_evidence():
    refs = SKILLS / "smart-event-judgment" / "references"
    for name in ("judgment-rules.md", "event-type-dictionary.md"):
        text = (refs / name).read_text(encoding="utf-8")
        assert "单点负值" in text and "独立证据" in text
    assert "不能用维修完成时间代替" in (refs / "output-contract.md").read_text(encoding="utf-8")


def test_compliance_plan_order_rule_is_documented():
    """计划工单是事前合规依据，完成工单内容多为事后填报；计划工单非必须，工单常为事后补录。"""
    rules = (SKILLS / "smart-event-judgment" / "references" / "judgment-rules.md").read_text(encoding="utf-8")
    dictionary = (SKILLS / "smart-event-judgment" / "references" / "event-type-dictionary.md").read_text(encoding="utf-8")
    assert "orderCreateType=Plan" in rules
    assert "事后填报" in rules
    assert "异常范围" in rules and "下一项核验" in rules
    assert "事件窗口取的是线索时刻" in rules and "异常标记" in rules
    assert "合规运维核查" in dictionary and "计划工单" in dictionary
    assert "不是必要条件" in dictionary
    assert "疑似人员进入采样区干扰操作" in dictionary and "明确证据支持" in dictionary


def test_smart_event_skill_identity_attribution_and_onsite_anchor():
    """入口职责清晰，正式技能在压缩锚点内保留关键硬边界。"""
    skill = (SKILLS / "smart-event-judgment" / "SKILL.md").read_text(encoding="utf-8")
    assert "## 先确认执行身份" in skill
    assert "受信后台研判任务" in skill and "工作台只读协作" in skill and "普通问答" in skill
    assert "不得提交正式研判、反馈、派单或归档" in skill
    assert "不得仅凭工具列表缺项推断部署版本" in skill
    assert "三小时规则按代码给出的窗口使用" in skill
    assert "首条线索前三小时至首条，以及末条线索前后三小时" in skill
    assert "工单可后补" in skill
    assert "计划工单或故障单不是必要条件" in skill
    assert "触发后到场是处置线索，不解释异常初因" in skill
    # 2026-12-30：命中即定为合规运维核查，不因无作业内容回退成仪器故障类；入口页不写字段名
    assert "事件类型就定为「合规运维核查」，不因查不到作业内容回退为仪器故障类" in skill
    assert "原因未明" in skill and "下一项核验" in skill
    assert "按异常覆盖范围定位原因" in skill
    assert "短而可执行" in skill and "不超过 120 字" in skill
    assert "onsite_om_note" not in skill
    assert "摘要确实缺少关键事实时才按需读原始来源" in skill
    assert len(skill) + len("<selected_skill>\n") <= 4000

    references = SKILLS / "smart-event-judgment" / "references"
    rules = (references / "judgment-rules.md").read_text(encoding="utf-8")
    dictionary = (references / "event-type-dictionary.md").read_text(encoding="utf-8")
    evidence = (references / "evidence-contract.md").read_text(encoding="utf-8")
    workbench_rules = (references / "workbench-judgment-rules.md").read_text(encoding="utf-8")
    output = (references / "output-contract.md").read_text(encoding="utf-8")
    legacy_output = (references / "legacy-output-contract.md").read_text(encoding="utf-8")
    legacy_evidence = (references / "legacy-evidence-contract.md").read_text(encoding="utf-8")

    assert "单通道证据不解释整站断数" in dictionary
    assert "说明已确认影响与区分候选原因的下一项核验" in dictionary
    assert "按异常范围归因与待核出口" in rules
    assert "下一项核验" in rules
    assert "不重复计算时间" in workbench_rules
    assert "按任务明确的部署版本选择提交契约" in output
    assert "工具列表缺项不足以判断部署版本" in legacy_output
    assert "证据格式不代表提交部署版本" in legacy_evidence
    assert "新旧部署均可按本文件读取仍在使用的旧包" in legacy_evidence
    assert "三小时窗口只用于判断相关在场线索" in evidence
    # 2026-12-30：在场即定为合规运维核查，门槛不再是「能够解释」；告警汇总窗口仍是 6 小时
    assert "临近时段内有门禁或安防抓拍在场记录即选此类" in dictionary
    assert "不得因查不到作业内容回退为仪器故障类" in dictionary and "尚未核实" in dictionary
    assert "事件类型定为合规运维核查" in rules and "不得仅凭它判疑似仪器故障" in rules
    assert "线索前后 6 小时内的告警逐次列出" in evidence


def test_workbench_rules_route_through_skills_not_prompt_manuals():
    """两侧规则同源：模式提示词只路由到技能与规则章节，不复述 SOP 正文。"""
    prompt_order = (REPO_ROOT / "projects" / "jiangsu-ops" / "prompts"
                    / "jiangsu_work_order_review_chat.md").read_text(encoding="utf-8")
    prompt_event = (REPO_ROOT / "projects" / "jiangsu-ops" / "prompts"
                    / "jiangsu_smart_event_chat.md").read_text(encoding="utf-8")
    assert "fault-work-order-review" in prompt_order
    assert "smart-event-judgment" in prompt_event
    # 正式任务契约仍在正式技能正文，未因协作规则引入而改变。
    formal_task_file = (REPO_ROOT / "backend" / "app" / "scheduled_tasks"
                        / "jiangsu_default_tasks.py")
    assert "jiangsu_submit_fault_work_order_review" in formal_task_file.read_text(encoding="utf-8")
