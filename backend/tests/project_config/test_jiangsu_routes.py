"""江苏专属路由只经项目 routes 扩展包接入，不进共享 ROUTER_REGISTRY。"""

from app.core.routing import ROUTER_REGISTRY, project_router_specs, select_router_specs
from app.project_config import load_project_context
from app.project_config.extensions import load_extension

# 与 projects/jiangsu-ops/backend/routes/__init__.py 的 ROUTERS 同序
JIANGSU_ROUTES = (
    "app.api.jiangsu_review_evaluation_routes",
    "app.api.jiangsu_work_order_routes",
    "app.api.jiangsu_smart_event_routes",
    "app.api.jiangsu_work_order_review_routes",
    "app.api.jiangsu_data_audit_routes",
    "app.api.jiangsu_wechat_push_routes",
)
FEATURE_GATED = "app.api.jiangsu_review_evaluation_routes"


def test_jiangsu_routers_live_only_in_the_project_extension():
    shared = {spec.module for spec in ROUTER_REGISTRY}
    assert not [module for module in shared if module.startswith("app.api.jiangsu")]

    extension = load_extension("jiangsu-ops", "routes")
    assert [spec.module for spec in extension.ROUTERS] == list(JIANGSU_ROUTES)


def test_jiangsu_project_registers_its_routers_before_the_system_catch_all():
    context = load_project_context("jiangsu-ops")
    specs = select_router_specs(
        project_router_specs("jiangsu-ops"),
        context.enabled_modules,
        scheduled_tasks_enabled=context.manifest.scheduled_tasks_enabled,
        enabled_features=context.manifest.frontend.features,
    )
    modules = [spec.module for spec in specs]

    assert set(JIANGSU_ROUTES) - {FEATURE_GATED} <= set(modules)
    feature_on = bool(context.manifest.frontend.features.get("jiangsu_review_evaluation"))
    assert (FEATURE_GATED in modules) is feature_on
    assert modules[-1] == "app.api.system"
    assert all(modules.index(module) < modules.index("app.api.system") for module in JIANGSU_ROUTES if module in modules)
