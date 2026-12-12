"""会商报表的批量查询、局部失败回退和模板写入。"""

import pytest
from openpyxl import Workbook

from app.project_config.extensions.default.backend.fetchers import ConsultationFileFetcher


@pytest.mark.parametrize("failed_scope", [None, "national", "provincial"])
async def test_pollutant_sheets_share_queries_and_preserve_template(failed_scope):
    fetcher = object.__new__(ConsultationFileFetcher)
    fetcher._consultation_period_cache = {}
    book = Workbook()
    for name in ("全国PM2.5", "全国AQI", "全省PM10", "全省AQI"):
        book.create_sheet(name)["C2"] = "=B2-D2"
    period = dict(year="2024", last_year="2023", month="02",
                  start_date="2024-02-01", end_date="2024-02-29")
    calls = []

    async def query(*, scope, pollutant, start_date, end_date, return_all_data=False):
        calls.append((scope, return_all_data, end_date))
        previous = start_date == "2023-02-01"
        names = ["广东", "乙"] if scope == "national" else ["广州", "深圳"]
        values = [3, 7] if previous else [5, 8]
        if not return_all_data:
            return names, values
        if previous and scope == failed_scope:
            raise ValueError("batch failed")
        return names, {
            "area_names": names,
            "all_data": {name: dict.fromkeys(("PM2.5", "PM10", "AQI"), value)
                         for name, value in zip(names, values)},
        }

    async def audited_values(*, return_all_data=False, **kwargs):
        if return_all_data:
            return {"current": {"PM2.5": 9, "AQI": 9}, "last_year": {"PM2.5": 4, "AQI": 4}}
        return {"current": 9, "last_year": 4}

    fetcher._query_with_date_range = query
    fetcher._get_guangdong_province_data = audited_values
    await fetcher._fill_pollutant_sheets(book, period, full_month=True)

    for scope in ("national", "provincial"):
        assert [end for area, batch, end in calls if area == scope and batch] == [
            "2024-02-29", "2023-02-28",
        ]
    assert [area for area, batch, _ in calls if not batch] == ([failed_scope] * 4 if failed_scope else [])
    assert ("national" in fetcher._consultation_period_cache) == (failed_scope != "national")
    national = book["全国PM2.5"]
    assert [national[key].value for key in ("A2", "B2", "C2", "D2", "N2", "W2")] == [
        "广东", 9, "=B2-D2", 4, 5, "乙",
    ]
    assert [book["全国AQI"][key].value for key in ("I2", "J2", "K2", "L2")] == ["广东", 4, 9, 5]
    assert book["全省PM10"]["B1"].value == "2024年2月达标率"
    assert book["全省AQI"]["H2"].value == 1
