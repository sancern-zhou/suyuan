"""名称未匹配时的反馈：先分清“目录里没有”和“有但类型不符”，再给目录候选。

对应查询类工具开发规范第 3 节：知道原因才解释，有明确纠正依据才建议。
"""

import pytest

from app.tools.jiangsu.fault_diagnosis import JiangsuFaultWorkOrdersTool
from app.tools.jiangsu.query_tools import JiangsuStatisticsTool
from app.tools.jiangsu.station_data import JiangsuStationDataTool
from app.tools.jiangsu.station_type import (
    close_directory_names,
    directory_name_hit,
    filter_station_rows,
)

DIRECTORY = [
    {"positionName": "江宁淳溪站", "cityName": "南京市", "districtName": "江宁区",
     "stationCode": "1001A", "stationTypeName": "国控"},
    {"positionName": "江宁东善桥站", "cityName": "南京市", "districtName": "江宁区",
     "stationCode": "1002A", "stationTypeName": "国控"},
    {"positionName": "高淳淳溪站", "cityName": "南京市", "districtName": "高淳区",
     "stationCode": "1003A", "stationTypeName": "省控"},
]


def test_close_directory_names_returns_catalog_labels_by_similarity():
    close = close_directory_names(DIRECTORY, "江宁春溪站", ("positionName",))

    assert close[0] == "江宁淳溪站"
    assert close_directory_names(DIRECTORY, "完全无关的名字", ("positionName",)) == []
    # 比较规则与站点工具一致：只去行政后缀；简称“高淳淳溪”不等于“高淳淳溪站”
    assert directory_name_hit(DIRECTORY, "高淳淳溪站", ("positionName",)) is True
    assert directory_name_hit(DIRECTORY, "高淳淳溪", ("positionName",)) is False
    assert directory_name_hit(DIRECTORY, "南京市", ("cityName",)) is True


@pytest.mark.asyncio
async def test_fault_tool_unmatched_station_name_offers_directory_candidates(monkeypatch):
    async def fake_get(self, path, params):
        return {"success": True, "result": DIRECTORY}

    monkeypatch.setattr("app.tools.jiangsu.fault_diagnosis._JiangsuAuthenticatedApi.get", fake_get)

    with pytest.raises(ValueError) as excinfo:
        await JiangsuFaultWorkOrdersTool._resolve_stations_by_place("江宁春溪站", None, None)

    message = str(excinfo.value)
    assert "尚未查询" in message
    assert "目录中有相近名称：江宁淳溪站" in message

    with pytest.raises(ValueError) as unrelated:
        await JiangsuFaultWorkOrdersTool._resolve_stations_by_place("完全无关的名字", None, None)

    assert "目录中没有相近名称" in str(unrelated.value)


@pytest.mark.asyncio
async def test_station_tool_distinguishes_missing_station_from_other_station_type():
    tool = JiangsuStationDataTool()
    tool._station_directory = [dict(row) for row in DIRECTORY]

    # 站点存在，但本工具未指定类型时默认只查国控：说明类型，不能说目录里没有
    with pytest.raises(ValueError) as wrong_type:
        await tool._resolve_station_codes([], ["高淳淳溪站"], None, None)

    assert "不是国控站点" in str(wrong_type.value)

    with pytest.raises(ValueError) as missing:
        await tool._resolve_station_codes([], ["江宁春溪站"], None, None)

    assert "目录中有相近名称：江宁淳溪站" in str(missing.value)


def test_statistics_tool_unmatched_name_states_station_type_or_offers_candidates():
    tool = JiangsuStatisticsTool()
    tool._directory_rows = [dict(row) for row in DIRECTORY]
    typed_rows, _ = filter_station_rows(tool._directory_rows, "国控")

    with pytest.raises(ValueError) as wrong_type:
        tool._match_station_codes(typed_rows, ["高淳淳溪站"], None, None, scope="国控")

    assert "不是国控站点" in str(wrong_type.value)

    with pytest.raises(ValueError) as missing:
        tool._match_station_codes(typed_rows, ["江宁春溪站"], None, None, scope="国控")

    assert "目录中有相近名称：江宁淳溪站" in str(missing.value)
    assert tool._match_station_codes(typed_rows, ["江宁淳溪站"], None, None, scope="国控") == ["1001A"]
