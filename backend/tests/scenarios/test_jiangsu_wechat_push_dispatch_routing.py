"""派单群推送路由单元测试：配置解析、站点→单位→群名解析、文案渲染。"""

from __future__ import annotations

import json

import pytest

from app.scenarios.jiangsu_wechat_push import dispatch_routing as routing


@pytest.fixture
def push_config(tmp_path):
    """写一份启用的单位→群名配置并把 registry 指向 tmp_path。"""
    config_path = tmp_path / routing.PUSH_CONFIG_DIR_NAME
    config_path.mkdir(parents=True, exist_ok=True)

    def _write(payload: dict) -> None:
        (config_path / routing.PUSH_CONFIG_FILE).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

    return _write


def test_load_push_config_missing_file_is_disabled(tmp_path):
    config = routing.load_push_config(tmp_path)
    assert config["enabled"] is False
    assert config["unit_groups"] == {}
    assert config["station_units"] == {}


def test_load_push_config_parses_entries(tmp_path, push_config):
    push_config({
        "enabled": True,
        "unit_groups": {
            "江苏苏力": {"group_name": "江苏苏力运维群"},
            "武汉天虹": "武汉天虹运维群",
            "空单位": {"group_name": "  "},
            "": {"group_name": "无名单位群"},
        },
        "station_units": {" 3048A ": " 隆力德 ", "3002A": "隆力德", "": "隆力德", "3003A": "  "},
    })
    config = routing.load_push_config(tmp_path)
    assert config["enabled"] is True
    assert config["unit_groups"] == {
        "江苏苏力": "江苏苏力运维群",
        "武汉天虹": "武汉天虹运维群",
    }
    assert config["station_units"] == {"3048A": "隆力德", "3002A": "隆力德"}


def _run(coro):
    import asyncio

    return asyncio.run(coro)


def _patch_units(monkeypatch, units: list[str]):
    async def fake_query(station_code, *, pg_dsn=None):
        return units

    monkeypatch.setattr(routing, "_query_station_units", fake_query)


def test_resolve_disabled_without_config(tmp_path):
    result = _run(routing.resolve_station_group("320382004", root=tmp_path))
    assert result["ok"] is False
    assert result["reason"] == "wechat_push_disabled"


def test_resolve_missing_site_id(tmp_path, push_config, monkeypatch):
    push_config({"enabled": True, "unit_groups": {"江苏苏力": {"group_name": "群"}}})
    result = _run(routing.resolve_station_group("  ", root=tmp_path))
    assert result["ok"] is False
    assert result["reason"] == "site_id_missing"


def test_resolve_unit_not_found(tmp_path, push_config, monkeypatch):
    push_config({"enabled": True, "unit_groups": {"江苏苏力": {"group_name": "群"}}})
    _patch_units(monkeypatch, [])
    result = _run(routing.resolve_station_group("320382004", root=tmp_path))
    assert result["ok"] is False
    assert result["reason"] == "operation_unit_not_found"


def test_resolve_unit_ambiguous(tmp_path, push_config, monkeypatch):
    push_config({"enabled": True, "unit_groups": {"江苏苏力": {"group_name": "群"}}})
    _patch_units(monkeypatch, ["江苏苏力", "武汉天虹"])
    result = _run(routing.resolve_station_group("320382004", root=tmp_path))
    assert result["ok"] is False
    assert result["reason"] == "operation_unit_ambiguous"


def test_resolve_station_override_beats_ambiguous_ods(tmp_path, push_config, monkeypatch):
    """平台把同一站点挂在多个单位班组下时，按历史工单派发单位写死的站点归属优先；没写死的照旧报歧义。"""
    push_config({
        "enabled": True,
        "unit_groups": {"隆力德": {"group_name": "隆力德运维群"}, "武汉天虹": {"group_name": "武汉天虹运维群"}},
        "station_units": {"3048A": "隆力德"},
    })
    _patch_units(monkeypatch, ["武汉天虹", "隆力德"])
    assert _run(routing.resolve_station_group("3048A", root=tmp_path)) == {
        "ok": True,
        "unit_name": "隆力德",
        "group_name": "隆力德运维群",
    }
    unresolved = _run(routing.resolve_station_group("3002A", root=tmp_path))
    assert unresolved["ok"] is False
    assert unresolved["reason"] == "operation_unit_ambiguous"


def test_resolve_station_override_still_needs_group(tmp_path, push_config, monkeypatch):
    push_config({"enabled": True, "unit_groups": {"隆力德": {"group_name": "群"}},
                 "station_units": {"3048A": "武汉天虹"}})
    _patch_units(monkeypatch, ["隆力德"])
    result = _run(routing.resolve_station_group("3048A", root=tmp_path))
    assert result["ok"] is False
    assert result["reason"] == "wechat_group_not_configured"


def test_resolve_group_not_configured(tmp_path, push_config, monkeypatch):
    push_config({"enabled": True, "unit_groups": {"江苏苏力": {"group_name": "群"}}})
    _patch_units(monkeypatch, ["武汉天虹"])
    result = _run(routing.resolve_station_group("320382004", root=tmp_path))
    assert result["ok"] is False
    assert result["reason"] == "wechat_group_not_configured"


def test_resolve_ok_returns_unit_and_group(tmp_path, push_config, monkeypatch):
    push_config({"enabled": True, "unit_groups": {"江苏苏力": {"group_name": "江苏苏力运维群"}}})
    _patch_units(monkeypatch, ["江苏苏力"])
    result = _run(routing.resolve_station_group("320382004", root=tmp_path))
    assert result == {
        "ok": True,
        "unit_name": "江苏苏力",
        "group_name": "江苏苏力运维群",
    }


def _event(**overrides):
    event = {
        "site_id": "320382004",
        "site_name": "示范站",
        "city_name": "徐州市",
        "district_name": "贾汪区",
    }
    event.update(overrides)
    return event


def test_compose_dispatch_message_renders_all_sections():
    text = routing.compose_dispatch_message(
        event=_event(),
        order_type="InstrumentFault",
        urgency_type="Urgent",
        assignee="张运维",
        title="示范站仪器故障处置",
        description="仪器数据中断，需现场排查供电与数采传输。",
        platform_result={"status": "synced", "work_order_code": "FA2601"},
    )
    lines = text.splitlines()
    assert lines[0] == "【智能事件派单】"
    assert "1.告警站点：示范站（320382004）" in lines
    assert "2.所属区域：徐州市贾汪区" in lines
    assert "3.工单类型：仪器故障报警" in lines
    assert "4.紧急程度：紧急" in lines
    assert "5.工单内容：仪器数据中断，需现场排查供电与数采传输。" in lines
    assert "6.处置人员：张运维" in lines
    assert "7.平台工单：FA2601（已同步）" in lines


def test_compose_dispatch_message_platform_variants_and_fallbacks():
    linked = routing.compose_dispatch_message(
        event=_event(),
        order_type="FogCannon",
        urgency_type="Middle",
        assignee=None,
        title="派单",
        description="",
        platform_result={"status": "linked", "work_order_code": "YJ2601"},
    )
    assert "3.工单类型：雾炮喷淋报警" in linked
    assert "4.紧急程度：较急" in linked
    assert "5.工单内容：派单" in linked
    assert "6.处置人员：运维处置人员" in linked
    assert "7.平台工单：YJ2601（关联在办工单）" in linked

    disabled = routing.compose_dispatch_message(
        event=_event(),
        order_type="",
        urgency_type=None,
        assignee="",
        title="派单",
        description=None,
        platform_result=None,
    )
    assert "3.工单类型：未指定" in disabled
    assert "7.平台工单：平台同步中" in disabled

    failed = routing.compose_dispatch_message(
        event=_event(),
        order_type="InstrumentFault",
        urgency_type="Normal",
        assignee="张运维",
        title="派单",
        description="正文",
        platform_result={"status": "failed"},
    )
    assert "7.平台工单：平台同步失败，待重试" in failed


def test_compose_dispatch_message_truncates_long_description():
    long_text = "仪" * (routing.DESCRIPTION_DISPLAY_LIMIT + 50)
    text = routing.compose_dispatch_message(
        event=_event(),
        order_type="InstrumentFault",
        urgency_type="Normal",
        assignee="张运维",
        title="派单",
        description=long_text,
        platform_result=None,
    )
    content_line = next(line for line in text.splitlines() if line.startswith("5.工单内容："))
    assert content_line.endswith("…")
    assert len(content_line) < len(long_text)
