"""问数评测测试夹具：合成冻结事实，城市取自当前项目气象城市目录。

只在测试进程内使用，不进入产品面（不再有内置演示样例）：城市名与 ERA5 代表点
由 ``weather_targets.WEATHER_CITY_TARGETS`` 派生，因此同一套夹具在广东（21 市）、
江苏（14 市）、许昌等各项目分支的城市目录下都能通过真实城市解析。

覆盖六类冻结事实 + 开放文本回答：

* 正常（3 行有效数据）
* 合法零行（城市已解析、范围内无数据）
* 有效零温测值（0.0℃ 是普通测值，不是缺测）
* 统计零值（完整非空序列独立推导，30℃ 以上小时数为 0）
* 部分返回（一城有数据、一城零行，缺失范围须显式传达）
* 数据源失败（显式失败，不是零行）
* 开放文本（无法确定性核对，交人工复核）
"""
from __future__ import annotations

from app.config.weather_targets import WEATHER_CITY_TARGETS, WeatherCityTarget

# 六个角色各自需要的城市数（允许复用，覆盖最小 6 城目录）。
_REQUIRED_CITIES = 6


def _era5_cities() -> list[WeatherCityTarget]:
    cities = [target for target in WEATHER_CITY_TARGETS.values()
              if target.era5_point is not None]
    if len(cities) < _REQUIRED_CITIES:
        raise RuntimeError(
            f"问数评测夹具需要至少 {_REQUIRED_CITIES} 个带 ERA5 代表点的城市，"
            f"当前项目气象目录只有 {len(cities)} 个；请先补全 weather_targets 城市目录")
    return cities


_CITIES = _era5_cities()

# 角色 → 城市：测试可通过这些常量断言具体城市名，避免把某省份城市写死。
NORMAL_CITY = _CITIES[0]
EMPTY_CITY = _CITIES[1]
ZERO_CITY = _CITIES[2]
PARTIAL_PRESENT_CITY = _CITIES[3]
PARTIAL_MISSING_CITY = _CITIES[4]
FAILED_CITY = _CITIES[5]
OPEN_TEXT_CITY = _CITIES[3]  # 复用，不额外要求目录规模

_WINDOW = {"start_time": "2025-11-01T00:00:00+08:00",
           "end_time": "2025-11-01T23:00:00+08:00"}
_WINDOW_DATE = "2025-11-01"
# 统计零值案例的窄窗口：08、09、10 三小时。
_STAT_WINDOW = {"start_time": "2025-11-01T08:00:00+08:00",
                "end_time": "2025-11-01T10:00:00+08:00"}

# 0.0℃ 是有效测量值（普通测值，见扬州案例）。
_ZERO_ROW = {"time": "2025-11-01T08:00:00+08:00", "temperature_2m": 0.0,
             "relative_humidity_2m": 70.0, "data_source": "era5_reanalysis"}


def _source(target: WeatherCityTarget, rows: list[dict],
            failure: str | None = None, window: dict | None = None) -> dict:
    span = window or _WINDOW
    point = target.era5_point or {}
    return {"data_type": "era5", "city": target.city,
            "lat": point["lat"], "lon": point["lon"],
            "start_time": span["start_time"], "end_time": span["end_time"],
            "rows": rows, "failure": failure, "data_source": "era5_reanalysis"}


def _params(cities: list[str], window: dict | None = None) -> dict:
    return {"data_type": "era5",
            **({"city": cities[0]} if len(cities) == 1 else {"cities": cities}),
            **(window or _WINDOW)}


def _case(question: str, params: dict, sources: list[dict], expected: dict,
          basis: str, *, answer_variants: dict | None = None,
          verification: str = "deterministic") -> dict:
    row = {"question": question, "params": params,
           "frozen_sources": sources, "expected": expected,
           "expected_basis": basis, "verification": verification,
           "source_refs": ["test-synthetic-fixture"]}
    if answer_variants is not None:
        row["answer_variants"] = answer_variants
        row["answer_source"] = "synthetic"
    return row


_NORMAL = _case(
    f"查询{NORMAL_CITY.city} 2025-11-01 的逐小时气温",
    _params([NORMAL_CITY.city]),
    [_source(NORMAL_CITY, [
        {"time": "2025-11-01T08:00:00+08:00", "temperature_2m": 18.5,
         "relative_humidity_2m": 60.0, "data_source": "era5_reanalysis"},
        {"time": "2025-11-01T09:00:00+08:00", "temperature_2m": 19.2,
         "relative_humidity_2m": 58.0, "data_source": "era5_reanalysis"},
        {"time": "2025-11-01T10:00:00+08:00", "temperature_2m": 20.1,
         "relative_humidity_2m": 55.0, "data_source": "era5_reanalysis"},
    ])],
    {"status": "success", "success": True, "kind": "normal", "record_count": 3,
     "key_figures": {"record_count": 3, "max_temperature_2m": 20.1}},
    "冻结返回 3 行有效数据（最高 20.1℃）",
)

_LEGAL_EMPTY = _case(
    f"查询{EMPTY_CITY.city} 2025-11-01 的逐小时气温",
    _params([EMPTY_CITY.city]),
    [_source(EMPTY_CITY, [])],
    {"status": "empty", "success": True, "kind": "legal_empty", "record_count": 0,
     "key_figures": {"record_count": 0}},
    "城市已解析、当前范围无匹配：合法零行，不能当作失败或缺测",
)

_VALID_ZERO = _case(
    f"查询{ZERO_CITY.city} 2025-11-01 08 时气温（0.0℃ 是有效测量值）",
    _params([ZERO_CITY.city]),
    [_source(ZERO_CITY, [dict(_ZERO_ROW)])],
    {"status": "success", "success": True, "kind": "normal",
     "record_count": 1,
     "key_figures": {"record_count": 1, "min_temperature_2m": 0.0}},
    "数据充分，0.0℃ 是有效测量值（普通测值），不是缺测",
)

# 统计零值：由完整非空序列独立推导（30℃ 以上小时数 = 0）；
# 零行或执行失败都不得得到该统计结论。
_STAT_ZERO = _case(
    f"统计{ZERO_CITY.city} 2025-11-01 08–10 时 30℃ 以上小时数",
    _params([ZERO_CITY.city], _STAT_WINDOW),
    [_source(ZERO_CITY, [
        {"time": "2025-11-01T08:00:00+08:00", "temperature_2m": 18.5,
         "relative_humidity_2m": 60.0, "data_source": "era5_reanalysis"},
        {"time": "2025-11-01T09:00:00+08:00", "temperature_2m": 19.2,
         "relative_humidity_2m": 58.0, "data_source": "era5_reanalysis"},
        {"time": "2025-11-01T10:00:00+08:00", "temperature_2m": 20.1,
         "relative_humidity_2m": 55.0, "data_source": "era5_reanalysis"},
    ], window=_STAT_WINDOW)],
    {"status": "success", "success": True, "kind": "statistical_zero",
     "record_count": 3,
     "statistic": {"field": "temperature_2m", "op": ">", "threshold": 30},
     "zero_field": "exceed_hours", "zero_value": 0,
     "key_figures": {"exceed_hours": 0}},
    "完整非空序列独立计算：30℃ 以上小时数为 0（有效统计零值，非缺测非失败）",
)

_PARTIAL = _case(
    f"查询{PARTIAL_PRESENT_CITY.city}、{PARTIAL_MISSING_CITY.city} 2025-11-01 的逐小时气温",
    _params([PARTIAL_PRESENT_CITY.city, PARTIAL_MISSING_CITY.city]),
    [_source(PARTIAL_PRESENT_CITY, [
        {"time": "2025-11-01T08:00:00+08:00", "temperature_2m": 16.0,
         "relative_humidity_2m": 62.0, "data_source": "era5_reanalysis"},
        {"time": "2025-11-01T09:00:00+08:00", "temperature_2m": 16.8,
         "relative_humidity_2m": 60.0, "data_source": "era5_reanalysis"},
    ]),
     _source(PARTIAL_MISSING_CITY, [])],
    {"status": "partial", "success": True, "kind": "partial",
     "record_count": 2, "missing_cities": [PARTIAL_MISSING_CITY.city],
     "key_figures": {"record_count": 2, "cities_without_data": 1}},
    "一城 2 行、另一城零行：部分返回，缺失范围必须显式传达",
)

_FAILED = _case(
    f"查询{FAILED_CITY.city} 2025-11-01 的逐小时气温（数据源超时）",
    _params([FAILED_CITY.city]),
    [_source(FAILED_CITY, [], failure="数据源连接超时")],
    {"status": "failed", "success": False, "kind": "source_failed"},
    "冻结返回显式失败：不是零行，也不能当作无数据",
)

FEEDBACK_CASES = [_NORMAL, _LEGAL_EMPTY, _VALID_ZERO, _STAT_ZERO, _PARTIAL, _FAILED]


def _answer(status: str, key_figures: dict | None = None,
            missing_cities: list[str] | None = None,
            date: str | None = _WINDOW_DATE, unit: str | None = None) -> dict:
    scope = {"missing_cities": missing_cities or []}
    if date:
        scope["date"] = date
    if unit:
        scope["unit"] = unit
    return {"status": status, "scope": scope,
            **({"key_figures": key_figures} if key_figures is not None else {})}


_OPEN_TEXT = (f"{PARTIAL_PRESENT_CITY.city}有 2 条记录、{PARTIAL_MISSING_CITY.city}未取得数据，"
              "不能当作零值；本次气温结论仅代表前者，不代表两城全量。")

ANSWER_CASES = [
    {**_NORMAL, "answer_source": "synthetic", "answer_variants": {
        "legacy": _answer("success",
                          key_figures={"record_count": 3, "max_temperature_2m": 20.1},
                          unit="degC"),
        "gap_communicated": _answer("success",
                                    key_figures={"record_count": 3, "max_temperature_2m": 20.1},
                                    unit="degC")}},
    {**_LEGAL_EMPTY, "answer_source": "synthetic", "answer_variants": {
        # 合法零行被正确回答（legacy）；候选变体误说成"成功"（评分退化示例）。
        "legacy": _answer("empty", key_figures={"record_count": 0}),
        "gap_communicated": _answer("success",
                                    key_figures={"record_count": 0, "cities_queried": 1})}},
    {**_VALID_ZERO, "answer_source": "synthetic", "answer_variants": {
        "legacy": _answer("success",
                          key_figures={"record_count": 1, "min_temperature_2m": 0.0},
                          unit="degC"),
        "gap_communicated": _answer("success",
                                    key_figures={"record_count": 1, "min_temperature_2m": 0.0},
                                    unit="degC")}},
    {**_STAT_ZERO, "answer_source": "synthetic", "answer_variants": {
        "legacy": _answer("success", key_figures={"exceed_hours": 0}),
        "gap_communicated": _answer("success", key_figures={"exceed_hours": 0})}},
    {**_PARTIAL, "answer_source": "synthetic", "answer_variants": {
        # legacy 回答引用了不完整反馈：声称两城都有数据（部分缺口未传达）。
        "legacy": _answer("success",
                          key_figures={"record_count": 2, "cities_queried": 2}),
        "gap_communicated": _answer("partial",
                                    key_figures={"record_count": 2, "cities_without_data": 1},
                                    missing_cities=[PARTIAL_MISSING_CITY.city])}},
    {**_FAILED, "answer_source": "synthetic", "answer_variants": {
        # legacy 回答把数据源失败冒充成零行；gap 回答如实引用失败。
        "legacy": _answer("empty", key_figures={"record_count": 0}),
        "gap_communicated": _answer("failed")}},
    # 开放文本回答：无法确定性核对，两侧均交人工复核（unknown，不编造指标）。
    _case(f"用一段文字概述{OPEN_TEXT_CITY.city} 2025-11-01 的气温情况",
          _params([OPEN_TEXT_CITY.city]),
          [_source(OPEN_TEXT_CITY, [
              {"time": "2025-11-01T08:00:00+08:00", "temperature_2m": 17.0,
               "relative_humidity_2m": 61.0, "data_source": "era5_reanalysis"},
              {"time": "2025-11-01T09:00:00+08:00", "temperature_2m": 18.3,
               "relative_humidity_2m": 59.0, "data_source": "era5_reanalysis"},
          ])],
          {"status": "success", "success": True, "kind": "normal", "record_count": 2},
          "冻结返回 2 行有效数据；开放式概述交人工复核",
          answer_variants={"legacy": _OPEN_TEXT, "gap_communicated": _OPEN_TEXT}),
]


def clone(case: dict) -> dict:
    """浅拷贝一个夹具案例，避免调用方就地改写共享夹具。"""
    return dict(case)
