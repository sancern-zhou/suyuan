"""江西噪声周报/月报证据包与 QMD 组装守门测试（离线样本）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.scenarios.jiangxi_noise_report import evidence, qmd_report
from app.scenarios.jiangxi_noise_report.constants import EVENT_MONTHLY, EVENT_WEEKLY
from app.utils.path_config import PROJECT_ROOT

SESSION = Path(
    "backend_data_registry_jiangxi/sessions/"
    "agent_session_scheduled_task_task_jiangxi_noise_weekly_report_20261123_080000_ed960f5d/data"
)

AGENT_TEXT = {
    "conclusion": "上周全省昼间达标率 98.1%、夜间 95.0%，夜间萍乡市偏低。",
    "chapters": {
        "一、声环境质量概况": ["全省昼间达标率 98.1%，夜间 95.0%，综合达标率 96.9%。"],
        "二、重点问题分析": ["超标记录集中在夜间，共 12 个站点涉及超标。"],
        "三、趋势分析": ["受可用周数限制，趋势仅覆盖本期。"],
        "四、声源结构分析": ["本期声源结构数据缺失，仅作定性说明。"],
    },
}


def _load(pattern: str):
    matches = sorted(SESSION.glob(pattern))
    assert matches, f"缺少离线样本 {pattern}"
    return json.loads(matches[0].read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def weekly_package(tmp_path_factory):
    registry = tmp_path_factory.mktemp("jiangxi_registry")
    sources = {
        "stats": _load("get_jiangxi_noise_statistics_result--6b9ce465*.json"),
        "detail": _load("get_jiangxi_noise_statistics_result--e9727d79*.json"),
        "previous_stats": [],
        "yoy_stats": [],
        "trend_stats": _load("get_jiangxi_noise_statistics_result--6b9ce465*.json"),
        "source_current": None,
        "source_previous": None,
        "events": [],
        "station_count": len(_load("get_jiangxi_noise_directory_result--4cc21b61*.json")),
    }
    package = evidence.write_evidence_package("weekly", sources, registry=registry)
    return package, Path(package["manifest_path"])


def test_weekly_aggregates_ignore_missing_values(weekly_package):
    _, manifest = weekly_package
    brief = json.loads((Path(manifest).parent / "report_brief.json").read_text(encoding="utf-8"))
    summary = brief["summary"]
    assert summary["day_rate"] == pytest.approx(98.1, abs=0.1)
    assert summary["night_rate"] == pytest.approx(95.0, abs=0.1)
    assert summary["overall_rate"] == pytest.approx(96.9, abs=0.1)
    assert brief["data_quality"]["missing_ratio"] > 0


def test_weekly_evidence_manifest_contract(weekly_package):
    package, manifest = weekly_package
    assert package["chart_count"] >= 1
    data = json.loads(Path(manifest).read_text(encoding="utf-8"))
    assert data["schema_version"] == "jiangxi_noise_weekly_report/v1"
    assert data["report_kind"] == "weekly"
    for chart in data["charts"]:
        assert (Path(manifest).parent / "charts" / chart["name"]).is_file()


def test_qmd_render_and_validate(weekly_package, tmp_path):
    package, manifest = weekly_package
    output = tmp_path / "weekly.qmd"
    result = qmd_report.write_qmd_report_from_evidence(
        "weekly", package["manifest_path"], AGENT_TEXT, str(output), "exec_1"
    )
    assert result["validation"] == {
        "headings": 4, "tables": 7, "chart_count": package["chart_count"],
    }
    assert result["title"].startswith("江西省声环境质量周报")
    text = output.read_text(encoding="utf-8")
    assert text.count("](assets/charts/") == package["chart_count"]
    assert "数据来源与口径说明：" in text
    assert "(assets/charts/" in text and "](assets/charts/" in text


@pytest.mark.parametrize(
    "bad",
    [
        {"conclusion": "结论", "chapters": {}},
        {"conclusion": "结论" * 50, "chapters": AGENT_TEXT["chapters"]},
        {
            "conclusion": "结论",
            "chapters": {**AGENT_TEXT["chapters"], "五、其他": ["x"]},
        },
        {
            "conclusion": "结论",
            "chapters": {**AGENT_TEXT["chapters"], "一、声环境质量概况": []},
        },
        {
            "conclusion": "结论",
            "chapters": {
                **AGENT_TEXT["chapters"],
                "二、重点问题分析": ["一段\n第二行"],
            },
        },
    ],
)
def test_agent_text_rejects_wrong_shape(bad):
    with pytest.raises(ValueError):
        qmd_report.validate_agent_text(bad)


def test_event_types_are_distinct():
    assert EVENT_WEEKLY != EVENT_MONTHLY
    assert EVENT_WEEKLY.startswith("jiangxi.noise.")


def test_task_seeds_are_event_driven():
    for kind, event_type in (("weekly", EVENT_WEEKLY), ("monthly", EVENT_MONTHLY)):
        seed = json.loads(
            (PROJECT_ROOT / "projects" / "jiangxi" / "scheduled_tasks"
             / f"task_jiangxi_noise_{kind}_report.json").read_text(encoding="utf-8")
        )
        assert seed["trigger_type"] == "event"
        assert seed["event_type"] == event_type
        assert seed["event_filters"] == {"report_kind": kind}
        assert "schedule_type" not in seed
        assert seed["tool_names"] == ["execute_python", "create_report_package"]
        assert "get_jiangxi_noise_statistics" not in seed["prompt"]


def test_project_registers_evidence_fetchers():
    from app.project_config.loader import load_project_context
    from app.services.lifecycle_manager import _configured_fetchers

    context = load_project_context("jiangxi")
    fetchers = {fetcher.name: fetcher for fetcher in _configured_fetchers(context)}
    weekly = fetchers["jiangxi_noise_weekly_evidence_fetcher"]
    monthly = fetchers["jiangxi_noise_monthly_evidence_fetcher"]
    assert weekly.report_kind if hasattr(weekly, "report_kind") else True
    assert weekly.schedule == "5 8 * * 1"
    assert monthly.schedule == "10 8 2 * *"


def test_lifecycle_registers_manual_event_builders():
    from app.lifecycle.scheduled import register_project_workflow_handlers
    from app.scheduled_tasks.event_builders import get_manual_event_builder

    register_project_workflow_handlers("jiangxi")
    assert get_manual_event_builder(EVENT_WEEKLY) is evidence.build_weekly_evidence_event
    assert get_manual_event_builder(EVENT_MONTHLY) is evidence.build_monthly_evidence_event


def test_task_migration_upgrades_seed_once():
    from app.scheduled_tasks.models import ScheduledTask
    from app.scenarios.jiangxi_noise_report.task_migration import migrate_noise_report_task
    from app.utils.path_config import PROJECT_ROOT

    seeds = {}
    for task_id in ("task_jiangxi_noise_weekly_report", "task_jiangxi_noise_monthly_report"):
        seed = ScheduledTask.model_validate_json(
            (PROJECT_ROOT / "projects" / "jiangxi" / "scheduled_tasks"
             / f"{task_id}.json").read_text(encoding="utf-8")
        )
        seeds[task_id] = seed.model_copy(update={
            "trigger_type": "schedule", "event_type": None, "event_filters": {},
            "schedule_type": "monthly_custom", "tool_names": ["get_jiangxi_noise_statistics"],
            "prompt": "使用 get_jiangxi_noise_statistics 取数",
        })

    class _Storage:
        def __init__(self, tasks):
            self.tasks = tasks

        def get(self, task_id):
            return self.tasks.get(task_id)

    class _Service:
        def __init__(self, tasks):
            self.task_storage = _Storage(tasks)
            self.updated = []

        def update_task(self, task):
            self.updated.append(task)

    service = _Service(dict(seeds))
    assert migrate_noise_report_task(service) is True
    assert len(service.updated) == 2
    for task in service.updated:
        assert task.trigger_type == "event"
        assert task.event_type in {EVENT_WEEKLY, EVENT_MONTHLY}
        assert task.tool_names == ["execute_python", "create_report_package"]

    again = _Service({task.task_id: task for task in service.updated})
    assert migrate_noise_report_task(again) is False
    assert again.updated == []
