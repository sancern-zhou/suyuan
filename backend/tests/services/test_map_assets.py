# -*- coding: utf-8 -*-
"""共享地图资产服务（app.services.map_assets）单元测试。"""

import json

from app.services.map_assets import (
    attach_map_assets,
    boundaries_for_region,
    canonicalize_map_series_data,
    collect_map_series_names,
    normalize_map_series_data,
    resolve_province_adcode,
)


def _district_fc() -> dict:
    return {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "properties": {"name": "甲区", "adcode": 990002}, "geometry": {"type": "Polygon", "coordinates": []}},
            {"type": "Feature", "properties": {"name": "乙市", "adcode": 990081}, "geometry": {"type": "Polygon", "coordinates": []}},
            {"type": "Feature", "properties": {"name": "丙县", "adcode": 990025}, "geometry": {"type": "Polygon", "coordinates": []}},
        ],
    }


def _timeline_map_option() -> dict:
    return {
        "timeline": {"data": ["00:00", "01:00"]},
        "series": [{"type": "map", "map": "henan", "data": [["郑州市", 42.0]]}],
        "options": [{"series": [{"data": [["洛阳市", 44.0]]}]}],
    }


def test_resolve_province_adcode_accepts_full_name_short_pinyin_and_adcode():
    assert resolve_province_adcode("河南省") == 410000
    assert resolve_province_adcode("河南") == 410000
    assert resolve_province_adcode("henan") == 410000
    assert resolve_province_adcode("Henan") == 410000
    assert resolve_province_adcode("410000") == 410000
    assert resolve_province_adcode("41") == 410000
    assert resolve_province_adcode("内蒙古自治区") == 150000
    assert resolve_province_adcode("内蒙古") == 150000
    assert resolve_province_adcode("新疆维吾尔自治区") == 650000
    assert resolve_province_adcode("香港特别行政区") == 810000
    assert resolve_province_adcode("香港") == 810000
    assert resolve_province_adcode("陕西") == 610000
    assert resolve_province_adcode("山西") == 140000


def test_resolve_province_adcode_rejects_national_and_unknown_names():
    assert resolve_province_adcode("china") is None
    assert resolve_province_adcode("中国") is None
    assert resolve_province_adcode("") is None
    assert resolve_province_adcode(None) is None
    assert resolve_province_adcode("亚特兰蒂斯省") is None


def test_boundaries_for_region_returns_full_national_asset():
    national = boundaries_for_region(None)
    assert national["type"] == "FeatureCollection"
    assert len(national["features"]) >= 330
    # 全国别名共享同一缓存对象。
    assert boundaries_for_region("china") is national
    assert boundaries_for_region("中国") is national


def test_boundaries_for_region_filters_single_province():
    henan = boundaries_for_region("henan")
    assert henan is not None
    names = [feature["properties"]["name"] for feature in henan["features"]]
    assert len(names) == 18
    assert "许昌市" in names
    assert "济源市" in names
    assert all(
        feature["properties"]["province_adcode"] == 410000
        for feature in henan["features"]
    )
    # 全名/拼音/adcode 命中同一缓存对象。
    assert boundaries_for_region("河南") is henan
    assert boundaries_for_region("HENAN") is henan
    assert boundaries_for_region("410000") is henan


def test_boundaries_for_region_unknown_region_returns_none():
    assert boundaries_for_region("atlantis") is None
    assert boundaries_for_region("亚特兰蒂斯") is None


def test_collect_map_series_names_walks_timeline_layers_and_geo():
    option = _timeline_map_option()
    option["geo"] = {"map": "china"}
    assert collect_map_series_names(option) == ["henan", "china"]
    assert collect_map_series_names({"series": [{"type": "bar", "data": [1]}]}) == []


def test_normalize_map_series_data_converts_pairs_in_timeline_layers():
    option = _timeline_map_option()
    normalize_map_series_data(option)
    assert option["series"][0]["data"] == [{"name": "郑州市", "value": 42.0}]
    assert option["options"][0]["series"][0]["data"] == [{"name": "洛阳市", "value": 44.0}]


def test_normalize_map_series_data_converts_name_value_dict():
    option = {"series": [{"type": "map", "map": "henan", "data": {"郑州市": 42}}]}
    normalize_map_series_data(option)
    assert option["series"][0]["data"] == [{"name": "郑州市", "value": 42}]


def test_normalize_map_series_data_keeps_non_map_series_untouched():
    option = {"series": [{"type": "line", "data": [["2026-12-02", 42]]}]}
    normalize_map_series_data(option)
    assert option["series"][0]["data"] == [["2026-12-02", 42]]


def test_attach_map_assets_embeds_resolved_province_geojson():
    spec = {"id": "v1", "type": "map", "title": "河南省", "data": _timeline_map_option()}
    attached = attach_map_assets(spec)
    assert "mapAssets" in attached
    henan = attached["mapAssets"]["henan"]
    assert henan["type"] == "FeatureCollection"
    assert len(henan["features"]) == 18
    # 数据规范化同步进快照，且原 spec 不被修改。
    assert attached["data"]["series"][0]["data"] == [{"name": "郑州市", "value": 42.0}]
    assert "mapAssets" not in spec


def test_attach_map_assets_skips_without_map_series_or_known_region():
    bar_spec = {"data": {"series": [{"type": "bar", "data": [1]}]}}
    assert attach_map_assets(bar_spec) is bar_spec
    unknown_spec = {"data": {"series": [{"type": "map", "map": "atlantis", "data": []}]}}
    assert attach_map_assets(unknown_spec) is unknown_spec


def test_attach_map_assets_does_not_embed_national_asset():
    spec = {"data": {"series": [{"type": "map", "map": "china", "data": []}]}}
    assert attach_map_assets(spec) is spec


def test_canonicalize_map_series_data_aligns_district_short_names():
    option = {
        "series": [
            {
                "type": "map",
                "map": "示例市",
                "data": [
                    {"name": "乙", "value": 1},
                    {"name": "某市甲区", "value": 2},
                    {"name": "功能区丁", "value": 3},
                ],
            }
        ]
    }
    canonicalize_map_series_data(option, _district_fc(), map_name="示例市")
    assert [item["name"] for item in option["series"][0]["data"]] == [
        "乙市",
        "甲区",
        "功能区丁",
    ]


def test_canonicalize_map_series_data_keeps_non_target_maps_untouched():
    option = {
        "series": [
            {"type": "map", "map": "示例市", "data": [{"name": "乙", "value": 1}]},
            {"type": "map", "map": "示例省", "data": [{"name": "乙", "value": 2}]},
        ]
    }
    canonicalize_map_series_data(option, _district_fc(), map_name="示例市")
    assert option["series"][0]["data"][0]["name"] == "乙市"
    assert option["series"][1]["data"][0]["name"] == "乙"


def test_configured_boundary_asset_resolves_by_alias_and_feature_name(monkeypatch, tmp_path):
    from app.services import map_assets

    path = tmp_path / "districts.geojson"
    path.write_text(json.dumps(_district_fc(), ensure_ascii=False), encoding="utf-8")
    asset = map_assets._BoundaryAsset(
        "sample_districts",
        ("sample", "示例市"),
        path,
        {"功能区丁": [[113.1, 34.1], [113.2, 34.2]]},
    )
    monkeypatch.setattr(map_assets, "_configured_boundary_assets", lambda: (asset,))
    map_assets._configured_alias_map.cache_clear()
    map_assets._load_boundary_asset.cache_clear()
    try:
        for name in ("示例市", "示例", "sample", "Sample", "乙市"):
            boundaries = map_assets.boundaries_for_region(name)
            assert boundaries is not None, name
            assert len(boundaries["features"]) == 3
        assert map_assets.boundaries_for_region("示例市")["pointRegions"] == {
            "功能区丁": [[113.1, 34.1], [113.2, 34.2]]
        }
    finally:
        map_assets._configured_alias_map.cache_clear()
        map_assets._load_boundary_asset.cache_clear()

