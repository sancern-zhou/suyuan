# -*- coding: utf-8 -*-
"""广东市级底图边界解析（项目资产：21 个地级市的下级行政区边界）。"""

import pytest

from app.services import map_assets

# (英文 key, 全名, 简称, adcode, 下级要素数)。东莞、中山不设区，仅市域轮廓。
GUANGDONG_CITIES = [
    ("guangzhou", "广州市", "广州", "440100", 11),
    ("shaoguan", "韶关市", "韶关", "440200", 10),
    ("shenzhen", "深圳市", "深圳", "440300", 9),
    ("zhuhai", "珠海市", "珠海", "440400", 3),
    ("shantou", "汕头市", "汕头", "440500", 7),
    ("foshan", "佛山市", "佛山", "440600", 5),
    ("jiangmen", "江门市", "江门", "440700", 7),
    ("zhanjiang", "湛江市", "湛江", "440800", 9),
    ("maoming", "茂名市", "茂名", "440900", 5),
    ("zhaoqing", "肇庆市", "肇庆", "441200", 8),
    ("huizhou", "惠州市", "惠州", "441300", 5),
    ("meizhou", "梅州市", "梅州", "441400", 8),
    ("shanwei", "汕尾市", "汕尾", "441500", 4),
    ("heyuan", "河源市", "河源", "441600", 6),
    ("yangjiang", "阳江市", "阳江", "441700", 4),
    ("qingyuan", "清远市", "清远", "441800", 8),
    ("dongguan", "东莞市", "东莞", "441900", 1),
    ("zhongshan", "中山市", "中山", "442000", 1),
    ("chaozhou", "潮州市", "潮州", "445100", 3),
    ("jieyang", "揭阳市", "揭阳", "445200", 5),
    ("yunfu", "云浮市", "云浮", "445300", 5),
]
OUTLINE_ONLY_CITIES = {"东莞市", "中山市"}


def _reset_caches() -> None:
    map_assets._configured_boundary_assets.cache_clear()
    map_assets._configured_alias_map.cache_clear()
    map_assets._load_boundary_asset.cache_clear()


@pytest.fixture
def guangdong_project(monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "guangdong")
    _reset_caches()
    yield
    _reset_caches()


def test_guangdong_declares_one_boundary_asset_per_prefecture_city():
    from app.project_config.loader import load_project_context

    assets = load_project_context("guangdong").manifest.backend.map_boundary_assets

    assert [asset.key for asset in assets] == [key for key, *_ in GUANGDONG_CITIES]


def test_every_prefecture_city_resolves_by_full_name_short_name_and_adcode(guangdong_project):
    resolved = []
    for key, full_name, short_name, adcode, feature_count in GUANGDONG_CITIES:
        asset = map_assets.boundaries_for_region(full_name)
        assert asset is not None, full_name
        assert len(asset["features"]) == feature_count
        levels = {feature["properties"]["level"] for feature in asset["features"]}
        assert levels == ({"city"} if full_name in OUTLINE_ONLY_CITIES else {"district"})
        # 全名 / 简称 / adcode / 英文 key（不分大小写）均落到同一资产。
        for alias in (short_name, adcode, key, key.upper()):
            assert map_assets.boundaries_for_region(alias) is asset, alias
        resolved.append(asset)
    # 各市资产互不相同：别名之间没有互相抢占。
    assert len({id(asset) for asset in resolved}) == len(GUANGDONG_CITIES)
    # 资产内的区县名也可直接作为地图名。
    assert map_assets.boundaries_for_region("天河区") is resolved[0]


def test_province_and_national_maps_are_not_shadowed_by_project_assets(guangdong_project):
    province = map_assets.boundaries_for_region("广东省")

    assert len(province["features"]) == 21
    assert {feature["properties"]["level"] for feature in province["features"]} == {"city"}
    assert len(map_assets.boundaries_for_region("china")["features"]) == 370
    # 省外城市不在此项目的声明范围，仍返回未知（HTTP 404）。
    assert map_assets.boundaries_for_region("杭州市") is None


def test_guangzhou_station_map_embeds_district_basemap_at_publish(guangdong_project):
    """2026-12-04 回归：geo.map="广州市" 此前无资产可解析，前端回退注册了全国边界。"""
    spec = {
        "type": "scatter",
        "data": {
            "geo": {"map": "广州市"},
            "series": [
                {
                    "type": "scatter",
                    "coordinateSystem": "geo",
                    "data": [{"name": "广雅中学 54", "value": [113.2347, 23.1422, 54]}],
                }
            ],
        },
    }

    attached = map_assets.attach_map_assets(spec)

    assert list(attached["mapAssets"]) == ["广州市"]
    assert len(attached["mapAssets"]["广州市"]["features"]) == 11
