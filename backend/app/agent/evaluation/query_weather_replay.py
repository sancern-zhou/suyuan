"""get_weather_data 生产路径离线回放：冻结数据源响应，真实参数解析与反馈组装。

执行仍走 GetWeatherDataTool 的生产代码（时间归一化、城市解析、数据组合、
模型可见反馈生成），仅数据源存根按规范化请求返回冻结行；未命中明确报缺证。
唯一的计划变化（partial 时缺失范围是否显式传达）由反馈处理逻辑的候选版本实现，
生产路径本身不被改坏。
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from enum import Enum
from types import SimpleNamespace
from typing import Any

from app.utils.weather_time import weather_query_time

from .jobs import EvaluationRequestError
from .query_eval import ExperimentParameterError
from .store import _canonical_json, _digest

# 真实 repo 行（ERA5ReanalysisData）携带的字段：工具按属性访问，缺属性会 AttributeError。
_ERA5_ROW_FIELDS = (
    "temperature_2m", "relative_humidity_2m", "dew_point_2m", "wind_speed_10m",
    "wind_direction_10m", "wind_gusts_10m", "surface_pressure", "precipitation",
    "cloud_cover", "shortwave_radiation", "visibility", "boundary_layer_height",
    "data_source",
)


def _source_key(data_type: str, lat: float, lon: float,
                start_time: Any, end_time: Any) -> str:
    """数据源请求键：与工具内的网格对齐/时间归一化保持一致。"""
    start = start_time if isinstance(start_time, datetime) else datetime.fromisoformat(
        str(start_time).replace("Z", "+00:00"))
    end = end_time if isinstance(end_time, datetime) else datetime.fromisoformat(
        str(end_time).replace("Z", "+00:00"))
    if data_type == "era5":
        start = weather_query_time(start)
        end = weather_query_time(end)
        point = (round(float(lat) * 4) / 4, round(float(lon) * 4) / 4)
    else:
        point = (float(lat), float(lon))
    return _digest(_canonical_json(
        [data_type, point[0], point[1], start.isoformat(), end.isoformat()]))


class FrozenWeatherRepo:
    """冻结数据源响应存根：以工具真实调用的 (网格点, 时间窗) 检索；未命中报缺证。"""

    def __init__(self, frozen_sources: list[dict]):
        self._rows: dict[str, list[dict]] = {}
        self._failures: dict[str, str] = {}
        for source in frozen_sources:
            key = _source_key(source["data_type"], source["lat"], source["lon"],
                              source["start_time"], source["end_time"])
            if source.get("failure"):
                self._failures[key] = source["failure"]
            else:
                self._rows[key] = [dict(row) for row in source.get("rows") or []]
        self.used: list[dict] = []

    def covers(self, key: str) -> bool:
        """预检用：该数据源请求键是否有冻结夹具（数据行或显式失败）。"""
        return key in self._rows or key in self._failures

    async def get_weather_data(self, grid_lat: float, grid_lon: float,
                               start_time: datetime, end_time: datetime) -> list:
        key = _source_key("era5", grid_lat, grid_lon, start_time, end_time)
        if key in self._failures:
            failure = self._failures[key]
            self.used.append({"key": key, "failure": failure})
            raise TimeoutError(failure)
        rows = self._rows.get(key)
        if rows is None:
            raise LookupError(
                f"冻结数据源响应未命中：网格点 ({grid_lat:.2f}, {grid_lon:.2f}) "
                f"{start_time.isoformat()} ~ {end_time.isoformat()} 不在冻结范围内，"
                "请核对样例参数与冻结的数据源请求")
        self.used.append({"key": key, "rows": len(rows)})
        return [_row_namespace(row) for row in rows]


def _json_safe(value: Any) -> Any:
    """把工具反馈折算为 JSON 可序列化证据（与 store 的规范 JSON 契约对齐）。

    测量值缺失由工具以 NaN 表示、状态为 str 枚举：不净化则落库报错，且落库内容
    与评分所见不一致。NaN/Inf→None、枚举→值、datetime→ISO 串。
    """
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    return value


def _row_namespace(row: dict) -> SimpleNamespace:
    """按真实 repo 行模型还原：time 为 datetime，测量字段缺省为 None（工具按 None→NaN 处理）。"""
    payload = {field: row.get(field) for field in _ERA5_ROW_FIELDS}
    time_value = row["time"]
    if isinstance(time_value, str):
        time_value = datetime.fromisoformat(time_value.replace("Z", "+00:00"))
    return SimpleNamespace(time=time_value, **payload)


def build_replay_tool(case: dict, *, variant: str):
    """按变体构建生产路径回放工具：legacy=生产现状，gap_communicated=候选反馈处理逻辑。

    fcntl 等开发机兼容桩不在此安装：共享 worker 路径不得向进程注入假锁
    （tests/conftest 打桩、CLI 独立子进程自带替身，生产缺依赖时显式报不可用）。
    """
    from app.tools.query.get_weather_data.tool import GetWeatherDataTool

    if variant == "gap_communicated":
        # 候选反馈处理逻辑（唯一计划变化）：partial 时显式传达缺失范围，
        # data_complete 如实标注；其余全部走生产代码路径。
        class _GapCommunicatedWeatherTool(GetWeatherDataTool):
            def _combine_city_results(self, **kwargs):
                result = super()._combine_city_results(**kwargs)
                if result.get("status") == "partial":
                    metadata = result.get("metadata") or {}
                    missing = sorted(
                        set(metadata.get("unresolved_cities") or [])
                        | set(metadata.get("incomplete_cities") or [])
                        | set(metadata.get("no_data_cities") or []))
                    zero = sorted(metadata.get("no_data_cities") or [])
                    result["coverage"] = {
                        "available_cities": sorted(
                            set(metadata.get("resolved_cities") or []) - set(zero)),
                        "missing_cities": missing,
                        "zero_data_cities": zero,
                    }
                    result["data_complete"] = False
                    result["missing_note"] = (
                        "以下城市未取得数据，不能当作零值，也不能用其余城市代表全量："
                        + "、".join(missing))
                return result

        tool = _GapCommunicatedWeatherTool()
    elif variant == "legacy":
        tool = GetWeatherDataTool()
    else:
        raise ExperimentParameterError(f"未知反馈处理变体：{variant}")
    # 离线回放：关闭历史补取与副作用边界（不访问网络、不写数据文件）。
    tool.history = None
    repo = FrozenWeatherRepo(case["frozen_sources"])
    tool.repo = repo
    return tool, repo


def _project_tool_result_via_session(case: dict, feedback_raw: dict) -> str:
    """经生产会话内存链路取模型实际可见消息。

    工具结果写回（add_streaming_tool_results 的生产适配）→ 模型请求投影
    （get_messages_for_llm 的 fresh 注入/预算回退/资源剥离）→ 按 tool_use_id
    捕获最终 tool_result。隔离临时会话，不触发真实模型或外部请求。
    """
    import tempfile
    import uuid

    from app.agent.memory.session_memory import SessionMemory

    tool_use_id = f"call_{uuid.uuid4().hex[:24]}"
    with tempfile.TemporaryDirectory(prefix="qeval-session-") as base_dir:
        session = SessionMemory(session_id=f"qeval_{uuid.uuid4().hex[:12]}",
                                base_dir=base_dir, use_llm_compression=False)
        session.add_user_message(str(case.get("question") or "气象数据查询"))
        session.add_streaming_tool_results([{
            "tool_name": "get_weather_data",
            "tool_use_id": tool_use_id,
            "tool_input": case.get("params") or {},
            "result": feedback_raw,
            "is_error": feedback_raw.get("status") == "failed",
        }])
        for message in session.get_messages_for_llm():
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if (isinstance(block, dict) and block.get("type") == "tool_result"
                        and block.get("tool_use_id") == tool_use_id):
                    return str(block.get("content") or "")
    raise RuntimeError("未能在模型请求投影中捕获 get_weather_data 的最终 tool_result")


async def replay_query_feedback(case: dict, *, variant: str) -> dict:
    """经生产路径执行一次工具调用，保留三层独立证据：原始返回、模型可见消息、数据源返回。

    模型可见消息走生产投影链路（工具结果写回会话 → get_messages_for_llm 请求投影）：
    工具返回有 coverage 而最终投影丢失（如超预算压缩）时，评分会如实失分。
    """
    tool, repo = build_replay_tool(case, variant=variant)
    params = dict(case["params"])
    params.pop("expected", None)
    feedback_raw = await asyncio.wait_for(
        tool.execute(None, **params), timeout=60)
    feedback_raw = _json_safe(feedback_raw)
    feedback = _project_tool_result_via_session(case, feedback_raw)
    row_count = sum(item.get("rows", 0) for item in repo.used if "rows" in item)
    return {
        "feedback": feedback,  # 模型请求中的最终 tool_result（生产投影）
        "feedback_raw": feedback_raw,  # 工具原始返回（独立证据）
        "params": params,  # 实际传入的规范化业务输入（执行白名单）
        "data_source_returns": repo.used,  # 原始数据源返回（行数或失败）
        "frozen_source_row_count": row_count,
    }


def preflight_frozen_coverage(case: dict) -> None:
    """作业级预检：可解析的请求城市必须都有冻结数据源夹具（行或显式失败）。

    未命中夹具时显式报缺证（EvaluationRequestError），避免 continue_on_case_error
    把夹具缺口吞成单案例评分失败。不可解析的城市跳过（工具会标 unresolved，
    由评分器的冻结缺失范围核对兜底）。
    """
    from app.config.weather_targets import resolve_weather_city_target

    params = case["params"]
    requested = params.get("cities") or ([params["city"]] if params.get("city") else [])
    repo = FrozenWeatherRepo(case["frozen_sources"])
    for city in requested:
        target = resolve_weather_city_target(str(city))
        if target is None or target.era5_point is None:
            continue
        key = _source_key("era5", target.era5_lat, target.era5_lon,
                          params["start_time"], params["end_time"])
        if not repo.covers(key):
            start = weather_query_time(str(params["start_time"]))
            end = weather_query_time(str(params["end_time"]))
            raise EvaluationRequestError(
                f"案例「{case.get('question', '')[:40]}」城市 {city} 的冻结数据源响应缺失："
                f"网格点 ({round(target.era5_lat * 4) / 4:.2f}, {round(target.era5_lon * 4) / 4:.2f}) "
                f"{start.isoformat()} ~ {end.isoformat()} 没有对应夹具，请补冻结数据或修正参数")
