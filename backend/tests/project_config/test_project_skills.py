from pathlib import Path

from app.agent.selection_context import active_skills_dir, load_skill_selection
from app.project_config.loader import load_project_context
from app.project_config.paths import project_skills_dir
from app.tools.utility.skill_management.list_skills_tool import ListSkillsTool
from config.settings import settings

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_jiangsu_skill_directory_contains_only_project_skills():
    context = load_project_context("jiangsu-ops", repo_root=REPO_ROOT)
    skills_dir = project_skills_dir(context)

    selection = load_skill_selection("station-alarm-diagnosis", skills_dir=skills_dir)
    assert selection.skill_id == "station-alarm-diagnosis"
    assert "江苏站点告警诊断" in selection.content
    audit_selection = load_skill_selection("ops-work-order-audit", skills_dir=skills_dir)
    assert audit_selection.skill_id == "ops-work-order-audit"
    assert "运维工单审核" in audit_selection.content
    assert "references/report-format.md" in audit_selection.content
    smart_event_selection = load_skill_selection("smart-event-judgment", skills_dir=skills_dir)
    assert smart_event_selection.skill_id == "smart-event-judgment"
    assert "最终事件类型" in smart_event_selection.content
    try:
        load_skill_selection("ops_work_order_audit", skills_dir=skills_dir)
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("shared skills must not be visible to Jiangsu")


def test_runtime_skill_resolution_uses_the_jiangsu_directory(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")

    tool = ListSkillsTool()
    assert tool.skills_dir == active_skills_dir()

    result = __import__("asyncio").run(tool.execute())

    assert result["success"] is True
    # 索引存在时 list_skills 只读索引：江苏索引 = 全部项目技能 + 已启用插件声明的共享
    # 方法技能（2026-12-04 能力插件接入；办公阅读与三个创作技能来自共享层），共享库其余
    # 技能不进江苏目录。
    files = {item["file"] for item in result["data"]["skills"]}

    def skill_id(path):
        # 目录包取目录名，平铺文件取文件名（与技能目录的 id 规则一致）。
        path = Path(path)
        return path.parent.name if path.name == "SKILL.md" else path.stem

    assert {skill_id(path) for path in files} == {
        "backup-quarterly-analysis",
        "daily-operations-supervision-report",
        "data-audit-review",
        "fault-work-order-monthly-analysis",
        "fault-work-order-review",
        "operations-risk-prevention-report",
        "ops-work-order-audit",
        "smart-event-judgment",
        "station-alarm-diagnosis",
        "工单轨迹合理性分析",
        "jiangsu-ops-metrics-answers",
        "jiangsu-monitoring-data-answers",
        "office-document-reading",
        "data-chart-delivery",
        "knowledge-evidence-answering",
        "docx_authoring",
        "xlsx_authoring",
        "pptx_authoring",
    }
    # 返回的路径必须可用：索引链接为仓库相对路径（旧写法 目录/SKILL.md 会被拼到仓库根）。
    assert all(Path(path).is_file() for path in files)


def test_ops_audit_report_reference_preserves_output_contract():
    report_reference = (
        REPO_ROOT
        / "projects/jiangsu-ops/skills/ops-work-order-audit/references/report-format.md"
    ).read_text(encoding="utf-8")

    assert "与共享版运维工单审核报告口径一致" in report_reference
    assert "正文仅包含以下两个章节" in report_reference
    assert "## 审核范围" in report_reference
    assert "## 问题工单明细" in report_reference
    assert "结论与整改建议" not in report_reference
    assert "本次审核未发现需保留的问题工单" in report_reference
    assert "问题明细只使用本轮 `jiangsu_ops_audit_run_rules` 返回的 `report_input_path` 指向的条目" in report_reference
    assert "必须按 `operation_unit_name` 运维单位分组" in report_reference
    assert "| 站点 | 检查表单 | 工单号 | 问题描述 | 原始备注/说明 | 命中规则 |" in report_reference
    assert "不得只把备注藏在 `evidence` JSON" in report_reference
    assert "不得向用户展示内部 `rule_item_tag`" in report_reference
    assert "必须完整列出所有保留问题" in report_reference
    assert "必须标注待人工确认" in report_reference
    assert "语义复核结论不单设章节" in report_reference
