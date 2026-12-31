"""
广东省生态环境厅 Suncere API 客户端

基于 Vanna 项目实现的广东省空气质量数据查询 API 客户端
支持 token 认证、自动刷新和多种查询接口
"""
import requests
import base64
import os
import time
import structlog
from typing import Dict, Any, List, Optional
from datetime import datetime, timedelta
from functools import lru_cache

logger = structlog.get_logger()


def _valid_token_candidate(candidate: Any) -> bool:
    """平台凭据错误时仍可能返回 success=true、result 为中文错误文案。

    真实 token 是非空可打印 ASCII 串且不含空白；错误文案不能进入缓存，
    否则后续 Authorization 头编码会远离根因地报错。
    """
    return (
        isinstance(candidate, str)
        and bool(candidate)
        and candidate.isascii()
        and candidate.isprintable()
        and not any(ch.isspace() for ch in candidate)
    )


def validate_daily_scope(dataset, sand_type, cal_area_type=None):
    """只接受工具已定义的扣沙和统计范围，不把城市枚举套用到区县。"""
    if sand_type is not None and (type(sand_type) is not int or sand_type not in (0, 1)):
        raise ValueError("sand_type 仅支持 0 不扣沙、1 扣沙")
    if dataset == "StationDay":
        return
    allowed = (0, 2, 3, 4, 5) if dataset == "CityDay" else (0, 1, 2)
    if type(cal_area_type) is not int or cal_area_type not in allowed:
        raise ValueError(f"{dataset} 的 cal_area_type 仅支持 {allowed}")


def observation_endpoint(dataset: str, response_format: str, data_type: Optional[int], ns_type: int) -> str:
    """固定允许的观测入口；发布、混合和回算不能套用常规观测的契约。"""
    if dataset not in ("CityHour", "CityDay", "StationHour", "StationDay", "DistrictHour", "DistrictDay"):
        raise ValueError("未知观测数据集")
    if response_format not in ("display", "structured"):
        raise ValueError("response_format 仅支持 display 或 structured")
    if type(ns_type) is not int or ns_type not in (1, 2):
        raise ValueError("ns_type 仅支持 1 或 2")
    auto_day = data_type is None and dataset in ("CityDay", "StationDay")
    if not auto_day and (type(data_type) is not int or data_type not in (0, 1, 2, 3)):
        raise ValueError("常规观测 data_type 只支持 0、1、2、3，不支持发布、混合或回算")
    shape = "Display" if response_format == "display" else ""
    page = "Paged" if dataset in ("DistrictHour", "DistrictDay") else ""
    return f"/api/airprovinceproduct/airdata/DAT{dataset}/GetDAT{dataset}{shape}{page}ListAsync"


PUBLISH_GRANULARITIES = ("hour", "day", "month", "year")
RANK_GRANULARITIES = ("hourly", "daily", "monthly", "quarterly", "yearly", "any_range")
DATACENTER_GRANULARITIES = RANK_GRANULARITIES


def publish_endpoint(granularity: str, paged: bool = False) -> str:
    """城市发布接口路由；小时/日支持分页，月/年只有 List 入口。"""
    names = {"hour": "Hour", "day": "Day", "month": "Month", "year": "Year"}
    if granularity not in names:
        raise ValueError("发布粒度仅支持 hour、day、month、year")
    suffix = "PagedAsync" if paged else "ListAsync"
    if paged and granularity not in ("hour", "day"):
        raise ValueError("只有小时/日发布接口支持分页")
    return f"/api/airprovinceproduct/airdata/DATCityPublish{names[granularity]}/GetDATCityPublish{names[granularity]}{suffix}"


def rank_endpoint(granularity: str) -> str:
    """官方城市排名接口路由（平台 CityRank 代理 DataCenter）。"""
    if granularity not in RANK_GRANULARITIES:
        raise ValueError("排名粒度仅支持 hourly、daily、monthly、quarterly、yearly、any_range")
    if granularity in ("hourly", "daily"):
        name = "GetCityAQIRank"
    elif granularity == "any_range":
        name = "GetCityAnyRangRank"
    else:
        name = "GetCityAQCIRank"
    return f"/api/airprovinceproduct/airdata/CityRank/{name}"


def datacenter_endpoint(granularity: str) -> str:
    """数据中心发布数据接口路由。"""
    names = {
        "hourly": "GetCityPublishHourlyAirQualityAsync",
        "daily": "GetCityPublishDailyAirQualityAsync",
        "monthly": "GetCityPublishMonthlyAirQualityAsync",
        "quarterly": "GetCityPublishQuarterlyAirQualityAsync",
        "yearly": "GetCityPublishYearlyAirQualityAsync",
        "any_range": "GetCityPublishAnyTimeRangeAirQuality",
    }
    if granularity not in names:
        raise ValueError("数据中心发布粒度仅支持 hourly、daily、monthly、quarterly、yearly、any_range")
    return f"/api/airprovinceproduct/airdata/DataCenter/{names[granularity]}"


STATION_STATISTIC_ENDPOINTS = {
    "transfer_rate": "GetStationTransferRateQueryDataPage",
    "effective_rate": "GetStationEffectiveRateQueryDataPage",
    "receive_rate": "GetStationReceiveRateQueryDataPage",
    "networking": "GetCityTownStationNetworkingListAsync",
    "realtime": "GetStationRealTimeDataStatisticsAsync",
    "station_o3_rank": "GetStationO3RankStatisticsAsync",
    "station_over_day": "GetStationOverDayStatisticsAsync",
    "station_rank": "GetStationRankStatisticsAsync",
    "district_rank": "GetDistrictRankStatisticsAsync",
    "city_rank": "GetCityRankStatisticsAsync",
}
STATION_ALARM_ENDPOINTS = {
    "logs": "GetAlarmLogListAsync",
    "summary": "GetSummaryAlarmInfo",
}


def station_statistic_endpoint(name: str) -> str:
    """站点统计分析接口路由（固定白名单，不透传任意路径）。"""
    if name not in STATION_STATISTIC_ENDPOINTS:
        raise ValueError("未知站点统计分析端点")
    return (
        "/api/airprovinceproduct/dataanalysis/StationDataStatisticQuery/"
        + STATION_STATISTIC_ENDPOINTS[name]
    )


def station_alarm_endpoint(name: str) -> str:
    """站房一体化告警接口路由。"""
    if name not in STATION_ALARM_ENDPOINTS:
        raise ValueError("未知站点告警端点")
    return (
        "/api/airprovinceproduct/stationintegrate/StationIntegrate/"
        + STATION_ALARM_ENDPOINTS[name]
    )


class GDSuncereAPIClient:
    """
    广东省 Suncere API 客户端

    提供广东省空气质量数据的查询功能，包括：
    - Token 认证和自动刷新
    - 城市日报数据查询
    - 站点小时数据查询
    - 综合统计报表查询
    """

    # API 配置
    BASE_URL = "http://113.108.142.147:20161"
    TOKEN_ENDPOINT = "/api/airprovinceproduct/AirCityBaseCommon/GetExternalApiToken"

    # 认证凭据
    # Token 缓存配置
    TOKEN_CACHE_DURATION = 1800  # 30分钟

    def __init__(self):
        """初始化 API 客户端"""
        self.username = os.getenv("GD_SUNCERE_API_USERNAME", "")
        self.password = os.getenv("GD_SUNCERE_API_PASSWORD", "")
        self._token = None
        self._token_expires_at = None
        self._session = requests.Session()

        logger.info(
            "gd_suncere_api_client_initialized",
            base_url=self.BASE_URL,
            token_cache_duration=self.TOKEN_CACHE_DURATION
        )

    def get_token(self, force_refresh: bool = False) -> str:
        """
        获取访问令牌（自动缓存和刷新）

        参考 Vanna 项目实现：
        - 使用 GET 请求
        - 参数通过查询字符串传递 (UserName, Pwd)
        - 需要 SysCode header

        Args:
            force_refresh: 是否强制刷新 token

        Returns:
            访问令牌字符串
        """
        if not self.username or not self.password:
            raise RuntimeError(
                "GD_SUNCERE_API_USERNAME and GD_SUNCERE_API_PASSWORD are required"
            )

        # 检查是否需要刷新 token
        if not force_refresh and self._token is not None:
            if self._token_expires_at and time.time() < self._token_expires_at:
                logger.debug(
                    "using_cached_token",
                    expires_in=int(self._token_expires_at - time.time())
                )
                return self._token

        # 获取新 token
        logger.info("refreshing_api_token")
        invalid_token_message = None

        try:
            auth_url = f"{self.BASE_URL}{self.TOKEN_ENDPOINT}"

            # 使用 GET 请求 + 查询参数（参考 Vanna 实现）
            headers = {
                "SysCode": "SunAirProvince",
                "syscode": "SunAirProvince"
            }

            params = {
                "UserName": self.username,
                "Pwd": self.password,
            }

            logger.debug(
                "token_request",
                url=auth_url,
                method="GET",
                username=self.username,
            )

            # 首选 GET 方式（依据 Vanna 文档）
            response = requests.get(
                auth_url,
                params=params,
                headers=headers,
                timeout=10
            )

            if response.status_code == 200:
                data = response.json()
                # Vanna API 返回格式: {"success": true, "result": "token_string"}
                if data and data.get("success") and data.get("result"):
                    candidate = data["result"]
                    if not _valid_token_candidate(candidate):
                        invalid_token_message = str(candidate)
                        logger.warning(
                            "token_get_failed_invalid_candidate",
                            response_text=invalid_token_message[:200],
                        )
                    else:
                        token = candidate
                        self._token = token
                        self._token_expires_at = time.time() + self.TOKEN_CACHE_DURATION

                        logger.info(
                            "token_refreshed_success",
                            token_length=len(token),
                            expires_in=self.TOKEN_CACHE_DURATION
                        )
                        return token
                else:
                    logger.warning(
                        "token_get_failed_invalid_response",
                        response_data=data
                    )
            else:
                logger.warning(
                    "token_get_http_error",
                    status_code=response.status_code,
                    response_text=response.text[:500]
                )

            # 退回 POST form 方式（部分部署可能只接受 POST）
            logger.debug("token_fallback_to_post")
            response2 = requests.post(
                auth_url,
                data=params,  # form data
                headers=headers,
                timeout=10
            )

            if response2.status_code == 200:
                data2 = response2.json()
                if data2 and data2.get("success") and data2.get("result"):
                    candidate2 = data2["result"]
                    if not _valid_token_candidate(candidate2):
                        invalid_token_message = str(candidate2)
                        logger.warning(
                            "token_post_failed_invalid_candidate",
                            response_text=invalid_token_message[:200],
                        )
                    else:
                        token = candidate2
                        self._token = token
                        self._token_expires_at = time.time() + self.TOKEN_CACHE_DURATION

                        logger.info(
                            "token_refreshed_success_via_post",
                            token_length=len(token)
                        )
                        return token
                else:
                    logger.warning(
                        "token_post_failed_invalid_response",
                        response_data=data2
                    )
            else:
                logger.warning(
                    "token_post_http_error",
                    status_code=response2.status_code
                )

            if invalid_token_message:
                raise Exception(f"Token 获取失败: {invalid_token_message}")
            raise Exception("Token 获取失败（GET 和 POST 均失败）")

        except Exception as e:
            logger.error(
                "token_refresh_failed",
                error=str(e),
                error_type=type(e).__name__
            )
            raise

    def _make_request(
        self,
        endpoint: str,
        payload: Any,
        method: str = "POST",
        timeout: int = 30
    ) -> Dict[str, Any]:
        """
        发起 API 请求

        Args:
            endpoint: API 端点路径
            payload: 请求参数
            method: HTTP 方法 (POST/GET)
            timeout: 超时时间（秒）

        Returns:
            API 响应数据
        """
        # 获取 token
        token = self.get_token()

        headers = {
            "Authorization": f"Bearer {token}",
            "SysCode": "SunAirProvince",
            "syscode": "SunAirProvince",
            "Content-Type": "application/json"
        }

        url = f"{self.BASE_URL}{endpoint}"

        logger.info(
            "api_request_start",
            endpoint=endpoint,
            method=method,
            timeout=timeout
        )

        try:
            if method.upper() == "POST":
                response = requests.post(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=timeout
                )
            else:
                response = requests.get(
                    url,
                    headers=headers,
                    params=payload,
                    timeout=timeout
                )

            logger.info(
                "api_request_complete",
                endpoint=endpoint,
                status_code=response.status_code
            )

            if response.status_code == 200:
                return response.json()
            elif response.status_code == 401:
                # Token 可能过期，强制刷新后重试
                logger.warning("token_expired_refreshing")
                token = self.get_token(force_refresh=True)
                headers["Authorization"] = f"Bearer {token}"

                if method.upper() == "POST":
                    response = requests.post(
                        url,
                        headers=headers,
                        json=payload,
                        timeout=timeout
                    )
                else:
                    response = requests.get(
                        url,
                        headers=headers,
                        params=payload,
                        timeout=timeout
                    )

                if response.status_code == 200:
                    return response.json()
                else:
                    raise Exception(f"API 请求失败（刷新 token 后）: {response.status_code}")
            else:
                raise Exception(f"API 请求失败: {response.status_code} - {response.text}")

        except requests.exceptions.Timeout:
            logger.error("api_request_timeout", endpoint=endpoint, timeout=timeout)
            raise Exception(f"API 请求超时: {endpoint}")
        except Exception as e:
            logger.error(
                "api_request_error",
                endpoint=endpoint,
                error=str(e),
                error_type=type(e).__name__
            )
            raise

    @staticmethod
    def _to_indexed_query_params(params: Dict[str, Any]) -> List[tuple]:
        """Convert list values to query keys like codes[0], timePoint[0]."""
        indexed_params: List[tuple] = []
        for key, value in params.items():
            if isinstance(value, list):
                indexed_params.extend((f"{key}[{index}]", item) for index, item in enumerate(value))
            else:
                indexed_params.append((key, value))
        return indexed_params

    def query_city_day_data(
        self,
        city_codes: List[str],
        start_date: str,
        end_date: str,
        data_type: Optional[int] = None,
        sand_type: Optional[int] = 1,
        ns_type: int = 2,
        cal_area_type: int = 0,
        skip_count: int = 0,
        max_result_count: int = 1000,
        response_format: str = "display",
    ) -> Dict[str, Any]:
        """
        查询城市日报数据

        API 文档参考：https://server/api/airprovinceproduct/airdata/DATCityDay/GetDATCityDayDisplayListAsync
        请求方式：GET
        参数：
          - codes: 城市代码数组（可重复传多个）
          - timePoint: 时间数组，格式 ["YYYY-MM-DD 00:00:00", "YYYY-MM-DD 23:59:59"]
          - dataType: 数据类型（0原始实况，1审核实况，2原始标况，3审核标况）
          - nsType: 标准类型（2新国标，1旧国标）
          - calAreaType: 统计类型（0总站，2省站，3国控，4国控+省控，5国控+省控(除区域)）
          - sandType: 扣沙类型（0不扣沙，1扣沙；如接口支持则透传）

        Args:
            city_codes: 城市代码列表（如 ["440100", "440300"] 表示广州、深圳）
            start_date: 开始日期 (YYYY-MM-DD)
            end_date: 结束日期 (YYYY-MM-DD)
            data_type: 数据类型；None时自动使用近三天原始、三天外审核
            sand_type: 扣沙类型，0不扣沙，1扣沙；默认1扣沙
            ns_type: 标准类型，2新国标，1旧国标；默认2
            cal_area_type: 统计类型，0总站，2省站，3国控，4国控+省控，5国控+省控(除区域)；默认0
            skip_count: 分页跳过数
            max_result_count: 每页结果数

        Returns:
            城市日报数据
        """
        validate_daily_scope("CityDay", sand_type, cal_area_type)
        endpoint = observation_endpoint("CityDay", response_format, data_type, ns_type)

        date_segments = self._split_day_range_for_daily_query(start_date, end_date, data_type)
        if len(date_segments) > 1:
            return self._query_city_day_data_segments(
                endpoint=endpoint,
                city_codes=city_codes,
                segments=date_segments,
                sand_type=sand_type,
                ns_type=ns_type,
                cal_area_type=cal_area_type,
                skip_count=skip_count,
                max_result_count=max_result_count
            )

        seg_start, seg_end, plan_type, resolved_data_type = date_segments[0]

        # GET 请求：参数通过查询字符串传递
        params = {
            "codes": city_codes,  # 数组参数会被 requests 展开为 ?codes=x&codes=y
            "timePoint": [
                f"{seg_start} 00:00:00",
                f"{seg_end} 23:59:59"
            ],
            "dataType": resolved_data_type,
            "planType": plan_type,
            "calAreaType": cal_area_type,
            "nsType": ns_type,
        }
        if sand_type is not None:
            params["sandType"] = sand_type

        logger.info(
            "query_city_day_data",
            city_codes=city_codes,
            start_date=seg_start,
            end_date=seg_end,
            data_type=resolved_data_type,
            sand_type=sand_type,
            plan_type=plan_type,
            ns_type=ns_type,
            cal_area_type=cal_area_type,
            skip_count=skip_count,
            max_result_count=max_result_count
        )

        response = self._make_request(endpoint, self._to_indexed_query_params(params), method="GET")
        if isinstance(response, dict) and response.get("success") is True:
            response = {**response, "completed_segments": [
                {"start": seg_start, "end": seg_end, "data_type": resolved_data_type}
            ]}
        return response

    def _query_city_day_data_segments(
        self,
        endpoint: str,
        city_codes: List[str],
        segments: List[tuple],
        sand_type: Optional[int],
        ns_type: int,
        cal_area_type: int,
        skip_count: int,
        max_result_count: int
    ) -> Dict[str, Any]:
        """按站点属性 planType 分段查询城市日报并合并结果。"""
        requests_by_date = []

        for seg_start, seg_end, plan_type, resolved_data_type in segments:
            params = {
                "codes": city_codes,
                "timePoint": [
                    f"{seg_start} 00:00:00",
                    f"{seg_end} 23:59:59"
                ],
                "dataType": resolved_data_type,
                "planType": plan_type,
                "calAreaType": cal_area_type,
                "nsType": ns_type,
            }
            if sand_type is not None:
                params["sandType"] = sand_type

            logger.info(
                "query_city_day_data_segment",
                city_codes=city_codes,
                start_date=seg_start,
                end_date=seg_end,
                data_type=resolved_data_type,
                sand_type=sand_type,
                plan_type=plan_type,
                ns_type=ns_type,
                cal_area_type=cal_area_type,
                skip_count=skip_count,
                max_result_count=max_result_count
            )

            requests_by_date.append((seg_start, seg_end, resolved_data_type, self._to_indexed_query_params(params)))

        return self._collect_day_segments(endpoint, "GET", requests_by_date)

    def query_city_hour_data(
        self,
        city_codes: List[str],
        start_time: str,
        end_time: str,
        data_type: int = 0,
        ns_type: int = 2,
        skip_count: int = 0,
        max_result_count: int = 1000,
        response_format: str = "display",
    ) -> Dict[str, Any]:
        """
        查询城市小时数据

        API 文档参考：
        https://server/api/airprovinceproduct/airdata/DATCityHour/GetDATCityHourDisplayListAsync

        请求方式：GET
        查询参数：
          - codes: 城市代码数组（可重复）
          - timePoint: 时间数组，格式 ["YYYY-MM-DD HH:MM:SS", "YYYY-MM-DD HH:MM:SS"]
          - dataType: 数据类型（0原始实况，1审核实况，2原始标况，3审核标况）
          - nsType: 标准类型（2新国标，1旧国标）

        Args:
            city_codes: 城市代码列表（如 ["440100", "440300"] 表示广州、深圳）
            start_time: 开始时间 (YYYY-MM-DD HH:MM:SS)
            end_time: 结束时间 (YYYY-MM-DD HH:MM:SS)
            data_type: 数据类型，默认 0（原始实况）
            ns_type: 标准类型，2新国标，1旧国标；默认2
            skip_count: 分页跳过数
            max_result_count: 每页结果数

        Returns:
            城市小时数据
        """
        endpoint = observation_endpoint("CityHour", response_format, data_type, ns_type)

        # GET 请求：参数通过查询字符串传递
        params = {
            "codes": city_codes,
            "timePoint": [
                start_time,
                end_time
            ],
            "dataType": data_type,
            "nsType": ns_type,
        }

        logger.info(
            "query_city_hour_data",
            city_codes=city_codes,
            start_time=start_time,
            end_time=end_time,
            data_type=data_type,
            ns_type=ns_type,
            skip_count=skip_count,
            max_result_count=max_result_count
        )

        return self._make_request(endpoint, self._to_indexed_query_params(params), method="GET")

    def query_station_hour_data(
        self,
        station_codes: List[str],
        start_time: str,
        end_time: str,
        data_type: int = 0,
        ns_type: int = 2,
        skip_count: int = 0,
        max_result_count: int = 1000,
        response_format: str = "display",
    ) -> Dict[str, Any]:
        """
        查询站点小时数据

        API 文档参考：
        https://server/api/airprovinceproduct/airdata/DATStationHour/GetDATStationHourDisplayListAsync

        请求方式：POST
        Body 参数：
          - codes: 站点代码数组，如 ["1001A", "1002A"]
          - timePoint: 时间数组，格式 ["YYYY-MM-DD HH:MM:SS", "YYYY-MM-DD HH:MM:SS"]
          - dataType: 数据类型（0原始实况，1审核实况，2原始标况，3审核标况）
          - nsType: 标准类型（2新国标，1旧国标）

        Args:
            station_codes: 站点代码列表（如 ["1001A", "1002A"]）
            start_time: 开始时间 (YYYY-MM-DD HH:MM:SS)
            end_time: 结束时间 (YYYY-MM-DD HH:MM:SS)
            data_type: 数据类型，默认 0（原始实况）
            ns_type: 标准类型，2新国标，1旧国标；默认2
            skip_count: 分页跳过数
            max_result_count: 每页结果数

        Returns:
            站点小时数据
        """
        endpoint = observation_endpoint("StationHour", response_format, data_type, ns_type)

        # POST 请求：参数通过 JSON body 传递
        payload = {
            "codes": station_codes,
            "timePoint": [
                start_time,
                end_time
            ],
            "dataType": data_type,
            "nsType": ns_type,
        }

        logger.info(
            "query_station_hour_data",
            station_codes=station_codes,
            start_time=start_time,
            end_time=end_time,
            data_type=data_type,
            ns_type=ns_type,
            skip_count=skip_count,
            max_result_count=max_result_count
        )

        return self._make_request(endpoint, payload, method="POST")

    def query_station_day_data(
        self,
        station_codes: List[str],
        start_date: str,
        end_date: str,
        data_type: Optional[int] = None,
        sand_type: Optional[int] = 1,
        ns_type: int = 2,
        skip_count: int = 0,
        max_result_count: int = 1000,
        response_format: str = "display",
    ) -> Dict[str, Any]:
        """
        查询站点日报数据

        API 文档参考：
        https://server/api/airprovinceproduct/airdata/DATStationDay/GetDATStationDayDisplayListAsync

        请求方式：POST
        Body 参数：
          - codes: 站点代码数组，如 ["1001A", "1002A"]
          - timePoint: 时间数组，格式 ["YYYY-MM-DD 00:00:00", "YYYY-MM-DD 23:59:59"]
          - dataType: 数据类型（0原始实况，1审核实况，2原始标况，3审核标况）
          - nsType: 标准类型（2新国标，1旧国标）
          - sandType: 扣沙类型（0不扣沙，1扣沙；如接口支持则透传）

        Args:
            station_codes: 站点代码列表（如 ["1001A", "1002A"]）
            start_date: 开始日期 (YYYY-MM-DD)
            end_date: 结束日期 (YYYY-MM-DD)
            data_type: 数据类型；None时自动使用近三天原始、三天外审核
            sand_type: 扣沙类型，0不扣沙，1扣沙；默认1扣沙
            ns_type: 标准类型，2新国标，1旧国标；默认2
            skip_count: 分页跳过数
            max_result_count: 每页结果数

        Returns:
            站点日报数据
        """
        validate_daily_scope("StationDay", sand_type)
        endpoint = observation_endpoint("StationDay", response_format, data_type, ns_type)

        date_segments = self._split_day_range_for_daily_query(start_date, end_date, data_type)
        if len(date_segments) > 1:
            return self._query_station_day_data_segments(
                endpoint=endpoint,
                station_codes=station_codes,
                segments=date_segments,
                sand_type=sand_type,
                ns_type=ns_type,
                skip_count=skip_count,
                max_result_count=max_result_count
            )

        seg_start, seg_end, plan_type, resolved_data_type = date_segments[0]

        # POST 请求：参数通过 JSON body 传递
        payload = {
            "codes": station_codes,
            "timePoint": [
                f"{seg_start} 00:00:00",
                f"{seg_end} 23:59:59"
            ],
            "dataType": resolved_data_type,
            "nsType": ns_type,
        }
        if sand_type is not None:
            payload["sandType"] = sand_type

        logger.info(
            "query_station_day_data",
            station_codes=station_codes,
            start_date=seg_start,
            end_date=seg_end,
            data_type=resolved_data_type,
            sand_type=sand_type,
            plan_type=plan_type,
            ns_type=ns_type,
            skip_count=skip_count,
            max_result_count=max_result_count
        )

        response = self._make_request(endpoint, payload, method="POST")
        if isinstance(response, dict) and response.get("success") is True:
            response = {**response, "completed_segments": [
                {"start": seg_start, "end": seg_end, "data_type": resolved_data_type}
            ]}
        return response

    def _query_station_day_data_segments(
        self,
        endpoint: str,
        station_codes: List[str],
        segments: List[tuple],
        sand_type: Optional[int],
        ns_type: int,
        skip_count: int,
        max_result_count: int
    ) -> Dict[str, Any]:
        """按站点属性 planType 分段查询站点日报并合并结果。"""
        requests_by_date = []

        for seg_start, seg_end, plan_type, resolved_data_type in segments:
            payload = {
                "codes": station_codes,
                "timePoint": [
                    f"{seg_start} 00:00:00",
                    f"{seg_end} 23:59:59"
                ],
                "dataType": resolved_data_type,
                "nsType": ns_type,
            }
            if sand_type is not None:
                payload["sandType"] = sand_type

            logger.info(
                "query_station_day_data_segment",
                station_codes=station_codes,
                start_date=seg_start,
                end_date=seg_end,
                data_type=resolved_data_type,
                sand_type=sand_type,
                plan_type=plan_type,
                ns_type=ns_type,
                skip_count=skip_count,
                max_result_count=max_result_count
            )

            requests_by_date.append((seg_start, seg_end, resolved_data_type, payload))

        return self._collect_day_segments(endpoint, "POST", requests_by_date)

    def query_district_hour_data(
        self,
        district_codes: List[str],
        start_time: str,
        end_time: str,
        data_type: int = 1,
        ns_type: int = 2,
        cal_area_type: int = 0,
        skip_count: int = 0,
        max_result_count: int = 20,
        response_format: str = "display",
    ) -> Dict[str, Any]:
        """查询区县小时数据；平台没有 sandType 参数。"""
        validate_daily_scope("DistrictHour", None, cal_area_type)
        endpoint = observation_endpoint("DistrictHour", response_format, data_type, ns_type)
        params = {
            "codes": district_codes,
            "timePoint": [start_time, end_time],
            "calAreaType": cal_area_type,
            "dataType": data_type,
            "nsType": ns_type,
            "skipCount": skip_count,
            "maxResultCount": max_result_count,
        }
        return self._make_request(
            endpoint,
            self._to_indexed_query_params(params),
            method="GET",
            timeout=60,
        )

    def query_city_publish_data(
        self,
        granularity: str,
        start_time: str,
        end_time: Optional[str] = None,
        city_codes: Optional[List[str]] = None,
        skip_count: int = 0,
        max_result_count: int = 1000,
    ) -> Dict[str, Any]:
        """查询城市官方发布数据（时/日分页并支持 Codes，月/年整表后本地筛选）。"""
        if granularity not in PUBLISH_GRANULARITIES:
            raise ValueError("发布粒度仅支持 hour、day、month、year")
        if granularity in ("hour", "day"):
            if not city_codes:
                raise ValueError("小时/日发布查询需要城市编码")
            if (type(skip_count) is not int or type(max_result_count) is not int
                    or skip_count < 0 or max_result_count < 1):
                raise ValueError("发布分页参数无效")
            endpoint = publish_endpoint(granularity, paged=True)
            params = {
                "Codes": city_codes,
                "TimePoint": [start_time, end_time or start_time],
                "SkipCount": skip_count,
                "MaxResultCount": max_result_count,
                "Sorting": "time asc",
            }
        elif granularity == "month":
            endpoint = publish_endpoint(granularity)
            params = {"StartTime": start_time, "EndTime": end_time or start_time}
        else:
            endpoint = publish_endpoint(granularity)
            params = {"TimePoint": start_time}
        return self._make_request(
            endpoint,
            self._to_indexed_query_params(params),
            method="GET",
            timeout=60,
        )

    def query_city_rank_data(
        self,
        granularity: str,
        area_code: str,
        time_point: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        column_key: Optional[str] = None,
        order: str = "ascend",
        keywords: Optional[str] = None,
    ) -> Dict[str, Any]:
        """查询平台官方城市排名（CityRank）。"""
        if granularity not in RANK_GRANULARITIES:
            raise ValueError("排名粒度仅支持 hourly、daily、monthly、quarterly、yearly、any_range")
        date_types = {"hourly": 0, "daily": 1, "monthly": 2, "quarterly": 3, "yearly": 4, "any_range": 5}
        params = {
            "DateType": date_types[granularity],
            "AreaCode": area_code,
            "ColumnKey": column_key or "",
            "Order": order,
        }
        if keywords:
            params["Keywords"] = keywords
        if granularity == "any_range":
            if not start_time or not end_time:
                raise ValueError("区间排名需要 start_time 和 end_time")
            params["TimePoint"] = [start_time, end_time]
            params["ReviseType"] = 0
        else:
            if not time_point:
                raise ValueError("排名查询需要 time_point")
            params["TimePoint"] = time_point
        return self._make_request(
            rank_endpoint(granularity),
            self._to_indexed_query_params(params),
            method="GET",
            timeout=60,
        )

    def query_data_center_publish_data(
        self,
        granularity: str,
        area_code: str,
        time_point: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
    ) -> Dict[str, Any]:
        """查询数据中心城市发布数据。"""
        if granularity not in DATACENTER_GRANULARITIES:
            raise ValueError("数据中心发布粒度仅支持 hourly、daily、monthly、quarterly、yearly、any_range")
        params: Dict[str, Any] = {"AreaCode": area_code}
        if granularity == "any_range":
            if not start_time or not end_time:
                raise ValueError("数据中心区间查询需要 start_time 和 end_time")
            params["StartTime"] = start_time
            params["EndTime"] = end_time
        else:
            if not time_point:
                raise ValueError("数据中心发布查询需要 time_point")
            params["TimePoint"] = time_point
        return self._make_request(
            datacenter_endpoint(granularity),
            self._to_indexed_query_params(params),
            method="GET",
            timeout=60,
        )

    def query_station_rate_statistics(
        self,
        statistic_type: str,
        station_codes: List[str],
        start_time: str,
        end_time: str,
        data_type: int = 1,
        ns_type: int = 2,
        skip_count: int = 0,
        max_result_count: int = 500,
    ) -> Dict[str, Any]:
        """查询站点传输率/有效率/接收率（分页接口，内部翻页由工具负责）。"""
        if statistic_type not in ("transfer_rate", "effective_rate", "receive_rate"):
            raise ValueError("statistic_type 仅支持 transfer_rate、effective_rate、receive_rate")
        if not station_codes:
            raise ValueError("站点编码不能为空")
        if type(data_type) is not int or data_type not in (0, 1, 2, 3):
            raise ValueError("data_type 仅支持 0、1、2、3")
        if type(ns_type) is not int or ns_type not in (1, 2):
            raise ValueError("ns_type 仅支持 1 或 2")
        if type(skip_count) is not int or type(max_result_count) is not int or skip_count < 0 or max_result_count < 1:
            raise ValueError("分页参数无效")
        payload: Dict[str, Any] = {
            "Codes": station_codes,
            "TimePoint": [start_time, end_time],
            "DataType": data_type,
            "NsType": ns_type,
            "SkipCount": skip_count,
            "MaxResultCount": max_result_count,
        }
        if statistic_type == "receive_rate":
            payload["SandType"] = 0
            payload["SubstitutionType"] = 0
        return self._make_request(
            station_statistic_endpoint(statistic_type),
            payload,
            method="POST",
            timeout=90,
        )

    def query_station_networking_statistics(
        self,
        start_time: str,
        end_time: str,
        station_type: int = 1,
        skip_count: int = 0,
        max_result_count: int = 500,
    ) -> Dict[str, Any]:
        """乡镇数据获取率（联网/在线统计）诊断接口。"""
        params = {
            "TimePoint": [start_time, end_time],
            "StationType": station_type,
            "SkipCount": skip_count,
            "MaxResultCount": max_result_count,
        }
        return self._make_request(
            station_statistic_endpoint("networking"),
            self._to_indexed_query_params(params),
            method="GET",
            timeout=90,
        )

    def query_station_realtime_statistics(
        self,
        station_codes: List[str],
        time_point: str,
        data_type: int = 1,
        is_asc: bool = True,
    ) -> Dict[str, Any]:
        """站点小时实时数据与平台状态位。"""
        if not station_codes:
            raise ValueError("站点编码不能为空")
        if type(data_type) is not int or data_type not in (0, 1, 2, 3):
            raise ValueError("data_type 仅支持 0、1、2、3")
        params = {
            "StationCode": station_codes,
            "TimePoint": time_point,
            "DataType": data_type,
            "IsAsc": is_asc,
        }
        return self._make_request(
            station_statistic_endpoint("realtime"),
            self._to_indexed_query_params(params),
            method="GET",
            timeout=90,
        )

    def query_station_rank_statistics(
        self,
        statistic_type: str,
        object_codes: List[str],
        start_date: str,
        end_date: str,
        data_type: int = 1,
        is_asc: bool = True,
        pollutant_code: Optional[str] = None,
        cal_area_type: int = 0,
    ) -> Dict[str, Any]:
        """查询站点/区县/城市排名或超标天、臭氧排名统计。"""
        if statistic_type not in ("station_o3_rank", "station_over_day", "station_rank", "district_rank", "city_rank"):
            raise ValueError("未知排名统计类型")
        if not object_codes:
            raise ValueError("查询对象编码不能为空")
        if type(data_type) is not int or data_type not in (0, 1, 2, 3):
            raise ValueError("data_type 仅支持 0、1、2、3")
        if type(cal_area_type) is not int or cal_area_type not in (0, 1, 2, 3, 4, 5):
            raise ValueError("cal_area_type 仅支持 0 至 5")
        key = {
            "station_o3_rank": "StationCode",
            "station_over_day": "StationCode",
            "station_rank": "StationCode",
            "district_rank": "DistrictCode",
            "city_rank": "CityCode",
        }[statistic_type]
        params: Dict[str, Any] = {
            key: object_codes,
            "TimePoint": [start_date, end_date],
            "TimeType": 100,
            "DataType": data_type,
            "IsAsc": is_asc,
        }
        if statistic_type == "station_over_day":
            params["PollutantCode"] = pollutant_code or "PM2_5"
        if statistic_type in ("district_rank", "city_rank"):
            params["CalAreaType"] = cal_area_type
        return self._make_request(
            station_statistic_endpoint(statistic_type),
            self._to_indexed_query_params(params),
            method="GET",
            timeout=120,
        )

    def query_station_alarm_logs(
        self,
        start_time: str,
        end_time: str,
        station_codes: Optional[List[str]] = None,
        process_status: Optional[str] = None,
    ) -> Dict[str, Any]:
        """查询站点告警日志（未指定站点时平台按智能站点范围过滤）。"""
        params: Dict[str, Any] = {"TimePoint": [start_time, end_time]}
        if station_codes:
            params["StationCode"] = station_codes
        if process_status is not None:
            params["ProcessStatus"] = process_status
        return self._make_request(
            station_alarm_endpoint("logs"),
            self._to_indexed_query_params(params),
            method="GET",
            timeout=120,
        )

    def query_station_alarm_summary(self) -> Dict[str, Any]:
        """查询平台当日告警态势摘要。"""
        return self._make_request(
            station_alarm_endpoint("summary"),
            [],
            method="GET",
            timeout=120,
        )

    def _collect_day_segments(self, endpoint, method, requests_by_date):
        """隔离单段失败，保留实际请求的时段和数据类型，不返回原始异常信息。"""
        records, failed, completed = [], [], []
        for start, end, data_type, params in requests_by_date:
            scope = {"start": start, "end": end, "data_type": data_type}
            try:
                response = self._make_request(endpoint, params, method=method)
            except Exception:
                failed.append({**scope, "reason": "request_failed"})
                continue
            if not isinstance(response, dict) or response.get("success") is not True:
                failed.append({**scope, "reason": "unsuccessful_response"})
                continue
            rows = response.get("result")
            if not isinstance(rows, list) or any(not isinstance(row, dict) or not row for row in rows):
                failed.append({**scope, "reason": "invalid_result"})
                continue
            records.extend(rows)
            completed.append({**scope, "row_count": len(rows)})
        if not records and (failed or not completed):
            return {"success": False, "msg": "日查询分段失败，无法确认结果", "failed_segments": failed}
        return {"success": True, "result": records, "failed_segments": failed, "completed_segments": completed}

    @staticmethod
    def _split_day_range_for_daily_query(
        start_date: str,
        end_date: str,
        data_type: Optional[int]
    ) -> List[tuple]:
        """
        按站点属性 planType 和数据类型 dataType 切分日数据查询范围。

        planType:
        - 2021-01-01 前：十三五站点，planType=135
        - 2021-01-01 及之后：十四五站点，planType=0

        dataType:
        - 显式传入时完全尊重用户选择
        - None时自动：今天及此前3个自然日使用原始实况0，更早使用审核实况1
        """
        plan_boundary = datetime.strptime("2021-01-01", "%Y-%m-%d").date()
        start = datetime.strptime(start_date, "%Y-%m-%d").date()
        end = datetime.strptime(end_date, "%Y-%m-%d").date()

        if start > end:
            raise ValueError("开始日期晚于结束日期")
        plan_segments = []
        if end < plan_boundary:
            plan_segments.append((start, end, 135))
        elif start >= plan_boundary:
            plan_segments.append((start, end, 0))
        else:
            pre_end = plan_boundary - timedelta(days=1)
            plan_segments.append((start, pre_end, 135))
            plan_segments.append((plan_boundary, end, 0))

        if data_type is not None:
            return [
                (seg_start.isoformat(), seg_end.isoformat(), plan_type, data_type)
                for seg_start, seg_end, plan_type in plan_segments
            ]

        today = datetime.now().date()
        recent_start = today - timedelta(days=3)
        segments = []
        for seg_start, seg_end, plan_type in plan_segments:
            if seg_end < recent_start:
                segments.append((seg_start.isoformat(), seg_end.isoformat(), plan_type, 1))
            elif seg_start >= recent_start:
                segments.append((seg_start.isoformat(), seg_end.isoformat(), plan_type, 0))
            else:
                historical_end = recent_start - timedelta(days=1)
                segments.append((seg_start.isoformat(), historical_end.isoformat(), plan_type, 1))
                segments.append((recent_start.isoformat(), seg_end.isoformat(), plan_type, 0))

        return segments




# 全局单例
_api_client_instance: Optional[GDSuncereAPIClient] = None


def get_gd_suncere_api_client() -> GDSuncereAPIClient:
    """获取全局 API 客户端实例"""
    global _api_client_instance
    if _api_client_instance is None:
        _api_client_instance = GDSuncereAPIClient()
    return _api_client_instance
