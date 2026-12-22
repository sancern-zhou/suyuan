from importlib import import_module

from fastapi import FastAPI
from fastapi.routing import APIRoute

from app.core.routing import (
    ROUTER_REGISTRY,
    include_routers,
    project_router_specs,
    select_router_specs,
)
from app.project_config.loader import load_project_context

JIANGSU_ROUTERS = [
    "app.api.jiangsu_work_order_routes",
    "app.api.jiangsu_smart_event_routes",
    "app.api.jiangsu_work_order_review_routes",
    "app.api.jiangsu_data_audit_routes",
    "app.api.jiangsu_wechat_push_routes",
]


def _api_routes(router):
    return [route for route in router.routes if isinstance(route, APIRoute)]


def test_jiangsu_routers_come_from_project_extension_only():
    assert not [spec.module for spec in ROUTER_REGISTRY if "jiangsu" in spec.module]

    specs = project_router_specs("jiangsu-ops")
    modules = [spec.module for spec in specs]
    assert [module for module in modules if module in JIANGSU_ROUTERS] == JIANGSU_ROUTERS
    # 项目路由接在共享路由之后、系统兜底路由之前
    assert modules[-1] == "app.api.system"
    assert all(spec.optional for spec in specs if spec.module in JIANGSU_ROUTERS)

    context = load_project_context("jiangsu-ops")
    selected = select_router_specs(specs, context.enabled_modules)
    assert set(JIANGSU_ROUTERS) <= {spec.module for spec in selected}


def test_jiangsu_routers_assemble_after_shared_and_before_system_routes(monkeypatch):
    """按启动时的装配流程挂载真实路由：江苏接口在位、不重复、位于系统兜底路由之前。"""
    from app.api import project_config_routes

    monkeypatch.setattr(
        project_config_routes,
        "get_project_context",
        lambda: load_project_context("jiangsu-ops"),
    )
    app = FastAPI()
    include_routers(app)

    routes = [route for route in app.routes if isinstance(route, APIRoute)]
    keys = [(method, route.path) for route in routes for method in route.methods]
    assert len(keys) == len(set(keys))

    jiangsu = [_api_routes(import_module(module).router) for module in JIANGSU_ROUTERS]
    jiangsu_paths = {route.path for module in jiangsu for route in module}
    system_paths = {route.path for route in _api_routes(import_module("app.api.system").router)}
    assert jiangsu_paths and not jiangsu_paths & system_paths
    # 每个江苏路由模块的接口全部挂载
    indexes = [index for index, route in enumerate(routes) if route.path in jiangsu_paths]
    assert len(indexes) == sum(len(module) for module in jiangsu)

    shared = [index for index, route in enumerate(routes) if route.path not in jiangsu_paths | system_paths]
    system = [index for index, route in enumerate(routes) if route.path in system_paths]
    assert max(shared) < min(indexes)
    assert max(indexes) < min(system)
