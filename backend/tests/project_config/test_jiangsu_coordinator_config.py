from pathlib import Path

from app.project_config.loader import load_project_context


REPO_ROOT = Path(__file__).resolve().parents[3]


def test_jiangsu_coordinator_uses_project_station_image():
    context = load_project_context("jiangsu-ops", repo_root=REPO_ROOT)

    assert context.manifest.frontend.coordinator is not None
    assert context.manifest.frontend.coordinator.name == "苏环智管"
    assert (
        context.manifest.frontend.coordinator.station_image_url
        == "/project-assets/jiangsu-ops/nanjing-demo-station.png"
    )
    assert (
        REPO_ROOT
        / "frontend/public/project-assets/jiangsu-ops/nanjing-demo-station.png"
    ).is_file()


def test_jiangsu_agent_platform_groups_by_business_logic():
    context = load_project_context("jiangsu-ops", repo_root=REPO_ROOT)
    frontend = context.manifest.frontend

    assert frontend.agent_scenes == ["office", "monitoring", "operations"]
    groups = {
        scene_id: frontend.agent_scene_overrides[scene_id]
        for scene_id in frontend.agent_scenes
    }
    assert [groups[scene_id]["name"] for scene_id in frontend.agent_scenes] == [
        "监测数据与知识服务",
        "巡检诊断与事件处置",
        "工单审核与监管报告",
    ]
    assert "办公" not in {group["name"] for group in groups.values()}
    assert "监测分析" not in {group["name"] for group in groups.values()}
    assert "运维管理" not in {group["name"] for group in groups.values()}

    grouped_modes = [mode for scene_id in frontend.agent_scenes for mode in groups[scene_id]["mode_ids"]]
    assert grouped_modes == [
        "jiangsu_query",
        "knowledge",
        "smart_inspection",
        "station_fault_diagnosis",
        "device_control",
        "smart_event_external",
        "smart_event_instrument",
        "ops",
        "operations_analysis",
    ]
    assert len(grouped_modes) == len(set(grouped_modes))
