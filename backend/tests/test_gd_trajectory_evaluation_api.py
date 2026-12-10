"""广东旧调用轨迹路径兼容：实现已上收共享层，这里只守住别名与守卫。

完整行为（报告作业、按运行诊断、评分）由共享测试
`backend/tests/test_evaluation_trajectory_api.py` 覆盖，这里不再复制。
"""
import importlib.util
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import evaluation_trajectory_routes as shared
from app.api import gd_ops_audit_evaluation_routes as gd
from app.api.project_config_routes import get_project_context
from app.auth.dependencies import require_current_user
from app.auth.models import CurrentUser

ADMIN = CurrentUser(id="ops-admin", username="admin", display_name="管理员", is_admin=True)
VIEWER = CurrentUser(id="viewer", username="viewer", display_name="普通用户", is_admin=False)
LEGACY = "/api/gd/ops-audit-evaluation/trajectory"


def test_gd_prefix_mounts_the_shared_router_without_a_copy():
    # 薄别名：同一份路由对象，广东不再维护第二套实现。
    assert gd.trajectory_router is shared.router
    paths = {route.path for route in gd.router.routes}
    assert f"{LEGACY}/report" in paths
    assert f"{LEGACY}/runs/score" in paths


def test_gd_report_manager_copy_is_gone():
    assert importlib.util.find_spec("app.tools.guangdong.trajectory_report") is None


@pytest.fixture
def registry(tmp_path, monkeypatch):
    import app.agent.evaluation.trajectory_report_jobs as jobs
    import app.services.context_trajectory as context_trajectory
    import app.services.model_trajectory as model_trajectory

    for module in (jobs, context_trajectory, model_trajectory, shared):
        monkeypatch.setattr(module, "get_data_registry", lambda: tmp_path)
    return tmp_path


def _client(user: CurrentUser) -> TestClient:
    app = FastAPI()
    app.include_router(gd.trajectory_router, prefix="/api/gd/ops-audit-evaluation")
    app.dependency_overrides[require_current_user] = lambda: user
    app.dependency_overrides[get_project_context] = lambda: SimpleNamespace(
        manifest=SimpleNamespace(project="guangdong"),
    )
    return TestClient(app)


def test_legacy_prefix_serves_the_shared_report_under_admin_guard(registry):
    client = _client(ADMIN)

    response = client.get(f"{LEGACY}/report")

    assert response.status_code == 200
    assert response.json() == {"status": None, "report": None}
    assert client.get(f"{LEGACY}/runs").json() == {"since": None, "generated_at": None, "runs": []}
    assessment = client.get(f"{LEGACY}/runs/assessment", params={"session_id": "s", "run_id": "r"})
    assert assessment.json()["reason"] == "no_context_steps"
    assert _client(VIEWER).get(f"{LEGACY}/report").status_code == 403
