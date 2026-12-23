"""Project fetchers are isolated by the selected manifest."""
from types import SimpleNamespace

import pytest

from app.project_config.extensions import project_fetchers


def test_default_fetchers_are_project_local():
    factories = project_fetchers("default", explicit=False)
    assert set(factories) == {"consultation", "monthly_consultation", "annual_ytd_consultation"}
    assert factories["consultation"].manual_followups == ("monthly_consultation_file_fetcher",)
    assert factories["monthly_consultation"].manual_followups == ()
    assert factories["annual_ytd_consultation"].manual_followups == ()
    assert project_fetchers("no-extensions", explicit=True) == {}
    with pytest.raises(ValueError):
        project_fetchers("../default", explicit=True)


def test_extensions_require_explicit_selection_by_default(monkeypatch):
    from app.project_config import extensions

    package = SimpleNamespace(FETCHERS={"local": object()})
    monkeypatch.setattr(extensions, "import_module", lambda name: package)
    assert project_fetchers("default", explicit=False) == {}
    assert project_fetchers("default", explicit=True) == package.FETCHERS


def test_project_selection_and_registration_errors(monkeypatch):
    from app.services import lifecycle_manager as lifecycle

    job = object()
    backend = SimpleNamespace(fetchers=["local"], weather_history=None)
    manifest = SimpleNamespace(project="example", backend=backend)
    context = SimpleNamespace(manifest=manifest, enabled_modules=frozenset())
    monkeypatch.setattr(lifecycle, "project_fetchers", lambda project, explicit: {"local": lambda: job})
    assert lifecycle._configured_fetchers(context) == [job]
    backend.fetchers = []
    assert lifecycle._configured_fetchers(context) == []
    backend.fetchers = ["consultation"]
    with pytest.raises(ValueError, match="unknown project fetchers"):
        lifecycle._configured_fetchers(context)
    monkeypatch.setattr(lifecycle, "project_fetchers", lambda project, explicit: {"task_review_feedback": object})
    with pytest.raises(ValueError, match="duplicate project fetchers"):
        lifecycle._configured_fetchers(context)
