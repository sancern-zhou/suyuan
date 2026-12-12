"""插件机制测试的公共夹具。

每条用例拿到一个隔离的"仓库"：临时共享清单目录、一个项目（demo）及其
project.yaml、以及一份内存工具注册表替身——不依赖真实清单、真实项目声明与
真实工具注册过程。
"""

from types import SimpleNamespace

import pytest
import yaml

import app.agent.plugins.loader as loader_module


def write_yaml(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


@pytest.fixture
def plugin_repo(tmp_path, monkeypatch):
    shared = tmp_path / "shared_manifests"
    shared.mkdir()
    monkeypatch.setattr(loader_module, "SHARED_MANIFESTS_DIR", shared)
    project_dir = tmp_path / "projects" / "demo"
    project_dir.mkdir(parents=True)
    schemas = {}

    def declare(plugins=None, **backend):
        manifest = {"schema_version": 1, "project": "demo"}
        backend = dict(backend)
        if plugins is not None:
            backend["plugins"] = plugins
        if backend:
            manifest["backend"] = backend
        write_yaml(project_dir / "project.yaml", manifest)

    def register(name, description="测试工具"):
        schemas[name] = {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {"q": {"type": "string", "description": "参数"}},
            },
        }

    def manifest(plugin_id, *, tools=None, directory=None, **fields):
        data = {
            "id": plugin_id,
            "name": fields.pop("name", plugin_id),
            "description": "测试插件",
            "version": 1,
            "risk": "read",
            "tools": tools or {"resident": [f"{plugin_id}_tool"]},
        }
        data.update(fields)
        for tool in (*data["tools"].get("resident", []), *data["tools"].get("deferred", [])):
            register(tool)
        return write_yaml((directory or shared) / f"{plugin_id}.yaml", data)

    def load(**kwargs):
        return loader_module.load_plugin_catalog(
            "demo",
            repo_root=tmp_path,
            tool_schema=lambda name: schemas.get(name),
            **kwargs,
        )

    declare()
    return SimpleNamespace(
        root=tmp_path,
        shared=shared,
        project_dir=project_dir,
        schemas=schemas,
        declare=declare,
        register=register,
        manifest=manifest,
        load=load,
        write_yaml=write_yaml,
    )
