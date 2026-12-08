# -*- coding: utf-8 -*-
"""许昌区县交互地图边界解析（项目资产 + 区县短名归一化）。"""

from app.services import map_assets


def _reset_caches() -> None:
    map_assets._configured_boundary_assets.cache_clear()
    map_assets._configured_alias_map.cache_clear()
    map_assets._load_boundary_asset.cache_clear()


def test_xuchang_project_declares_district_boundary_asset(monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "xuchang")
    _reset_caches()
    try:
        districts = map_assets.boundaries_for_region("许昌市")
        assert districts is not None
        names = {feature["properties"]["name"] for feature in districts["features"]}
        assert names == {"魏都区", "建安区", "鄢陵县", "襄城县", "禹州市", "长葛市"}
        # 别名 / 拼音 / 单个区县名均解析到同一项目资产。
        assert map_assets.boundaries_for_region("xuchang") is districts
        assert map_assets.boundaries_for_region("许昌") is districts
        assert map_assets.boundaries_for_region("禹州市") is districts
        # 3 个无边界功能区随资产下发点位（散点叠加，不伪造边界）。
        assert set(districts["pointRegions"]) == {"东城区", "开发区", "示范区"}
        assert len(districts["pointRegions"]["东城区"]) == 5
        assert len(districts["pointRegions"]["开发区"]) == 2
        assert len(districts["pointRegions"]["示范区"]) == 1
    finally:
        _reset_caches()


def test_xuchang_district_timeline_names_are_canonicalized(monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "xuchang")
    _reset_caches()
    try:
        spec = {
            "data": {
                "timeline": {"data": ["00:00"]},
                "series": [
                    {"type": "map", "map": "许昌市", "data": [["禹州", 42], ["魏都", 44]]}
                ],
                "options": [{"series": [{"data": [["长葛", 50]]}]}],
            }
        }
        attached = map_assets.attach_map_assets(spec)
        assert "mapAssets" in attached
        assert len(attached["mapAssets"]["许昌市"]["features"]) == 6
        assert set(attached["mapAssets"]["许昌市"]["pointRegions"]) == {
            "东城区",
            "开发区",
            "示范区",
        }
        assert [item["name"] for item in attached["data"]["series"][0]["data"]] == [
            "禹州市",
            "魏都区",
        ]
        assert [
            item["name"] for item in attached["data"]["options"][0]["series"][0]["data"]
        ] == ["长葛市"]
    finally:
        _reset_caches()
