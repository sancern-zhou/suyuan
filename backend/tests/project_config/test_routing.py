from app.core.routing import RouterSpec, select_router_specs
from app.project_config.loader import load_project_context


def test_router_selection_keeps_core_and_enabled_modules():
    specs = [
        RouterSpec("app.core_route", owner="core"),
        RouterSpec("app.air_route", owner="atmosphere"),
        RouterSpec("app.noise_route", owner="noise"),
    ]

    selected = select_router_specs(specs, frozenset({"core", "noise"}))

    assert [spec.module for spec in selected] == ["app.core_route", "app.noise_route"]


def test_every_registered_router_has_a_migration_owner():
    from app.core.routing import ROUTER_REGISTRY

    assert ROUTER_REGISTRY
    assert all(spec.owner in {"core", "legacy", "xuchang-air-quality"} for spec in ROUTER_REGISTRY)
    assert next(
        spec for spec in ROUTER_REGISTRY if spec.module == "app.api.project_config_routes"
    ).owner == "core"


def test_default_project_excludes_xuchang_router():
    from app.core.routing import ROUTER_REGISTRY

    context = load_project_context("default")
    selected = select_router_specs(ROUTER_REGISTRY, context.enabled_modules)

    assert "app.api.xuchang_air_quality_routes" not in {
        spec.module for spec in selected
    }


def test_xuchang_project_includes_xuchang_router():
    from app.core.routing import ROUTER_REGISTRY

    context = load_project_context("xuchang")
    selected = select_router_specs(ROUTER_REGISTRY, context.enabled_modules)

    assert "app.api.xuchang_air_quality_routes" in {
        spec.module for spec in selected
    }


def test_map_data_router_remains_shared_after_project_dashboard_split():
    from app.core.routing import ROUTER_REGISTRY

    context = load_project_context("default")
    selected = select_router_specs(ROUTER_REGISTRY, context.enabled_modules)
    assert "app.api.query_dashboard_routes" in {spec.module for spec in selected}

    context = load_project_context("guangdong")
    selected = select_router_specs(ROUTER_REGISTRY, context.enabled_modules)
    assert "app.api.query_dashboard_routes" in {spec.module for spec in selected}

def test_project_routes_respect_feature_and_keep_system_last(monkeypatch):
    from types import SimpleNamespace
    from app.core.routing import ROUTER_REGISTRY, project_router_specs
    from app.project_config import extensions

    route = RouterSpec("example.panel", required_feature="panel")

    def load(project, package):
        assert package == "routes"
        return SimpleNamespace(ROUTERS=[route]) if project == "example" else None

    monkeypatch.setattr(extensions, "load_extension", load)
    specs = project_router_specs("example")
    assert specs[-2:] == [route, ROUTER_REGISTRY[-1]]
    assert specs[-1].module == "app.api.system"
    assert route not in project_router_specs("default")
    modules = frozenset({"legacy"})
    assert route not in select_router_specs(specs, modules)
    assert route in select_router_specs(specs, modules, enabled_features={"panel": True})
    assert route not in select_router_specs(specs, frozenset(), enabled_features={"panel": True})
