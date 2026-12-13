# -*- coding: utf-8 -*-
"""江苏市级底图边界解析（项目资产：13 个地级市的下级行政区边界）。"""

import pytest

from app.services import map_assets

# (英文 key, 全名, 简称, adcode, 下级要素数)。
JIANGSU_CITIES = [
    ("nanjing", "南京市", "南京", "320100", 11),
    ("wuxi", "无锡市", "无锡", "320200", 7),
    ("xuzhou", "徐州市", "徐州", "320300", 10),
    ("changzhou", "常州市", "常州", "320400", 6),
    ("suzhou", "苏州市", "苏州", "320500", 9),
    ("nantong", "南通市", "南通", "320600", 7),
    ("lianyungang", "连云港市", "连云港", "320700", 6),
    ("huaian", "淮安市", "淮安", "320800", 7),
    ("yancheng", "盐城市", "盐城", "320900", 9),
    ("yangzhou", "扬州市", "扬州", "321000", 6),
    ("zhenjiang", "镇江市", "镇江", "321100", 6),
    ("taizhou", "泰州市", "泰州", "321200", 6),
    ("suqian", "宿迁市", "宿迁", "321300", 5),
]


def _reset_caches() -> None:
    map_assets._configured_boundary_assets.cache_clear()
    map_assets._configured_alias_map.cache_clear()
    map_assets._load_boundary_asset.cache_clear()


@pytest.fixture
def jiangsu_project(monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    _reset_caches()
    yield
    _reset_caches()


def test_jiangsu_declares_one_boundary_asset_per_prefecture_city():
    from app.project_config.loader import load_project_context

    assets = load_project_context("jiangsu-ops").manifest.backend.map_boundary_assets

    assert [asset.key for asset in assets] == [key for key, *_ in JIANGSU_CITIES]


def test_every_prefecture_city_resolves_by_full_name_short_name_and_adcode(jiangsu_project):
    resolved = []
    for key, full_name, short_name, adcode, feature_count in JIANGSU_CITIES:
        asset = map_assets.boundaries_for_region(full_name)
        assert asset is not None, full_name
        assert len(asset["features"]) == feature_count
        levels = {feature["properties"]["level"] for feature in asset["features"]}
        assert levels == {"district"}
        # 全名 / 简称 / adcode / 英文 key（不区分大小写）均落到同一资产。
        for alias in (short_name, adcode, key, key.upper()):
            assert map_assets.boundaries_for_region(alias) is asset, alias
        resolved.append(asset)
    # 各市资产互不相同：别名之间没有互相抢占。
    assert len({id(asset) for asset in resolved}) == len(JIANGSU_CITIES)
    # 资产内的区县名也可直接作为地图名。
    assert map_assets.boundaries_for_region("玄武区") is resolved[0]


def test_province_and_national_maps_are_not_shadowed_by_project_assets(jiangsu_project):
    province = map_assets.boundaries_for_region("江苏省")

    assert len(province["features"]) == 13
    assert {feature["properties"]["level"] for feature in province["features"]} == {"city"}
    assert len(map_assets.boundaries_for_region("china")["features"]) == 370
    # 省外城市不在此项目的声明范围内，仍返回未知（非项目资产）。
    assert map_assets.boundaries_for_region("杭州市") is None


def test_nanjing_station_map_embeds_district_basemap_at_publish(jiangsu_project):
    """geo.map="南京市" 发布时内嵌区县底图，前端不回退注册全国边界。"""
    spec = {
        "type": "scatter",
        "data": {
            "geo": {"map": "南京市"},
            "series": [
                {
                    "type": "scatter",
                    "coordinateSystem": "geo",
                    "data": [{"name": "玄武区监测站", "value": [118.797, 32.045, 54]}],
                }
            ],
        },
    }

    attached = map_assets.attach_map_assets(spec)

    assert list(attached["mapAssets"]) == ["南京市"]
    assert len(attached["mapAssets"]["南京市"]["features"]) == 11
