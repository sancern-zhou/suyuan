"""广东超站组分查询工具的统一返回信封构造器。

对应《查询类工具开发规范》（backend/docs/query-tool-development.md）与组分工具
审计 G1-G8：九个工具的取数返回路径统一在这里拼装五个核心字段，避免逐处手写漂移：

- status ∈ success/empty/partial/failed 在工具内显式写定，不依赖适配层默认；
- failed 一律 ``data=None``，上游/异常文本过 :func:`sanitize_error_text`；
- summary 以「站点 + 时段 + 口径」执行范围开头，零行写「匹配 0 条」，
  不追加「请扩大时间范围/请稍后重试」类无依据建议；
- 顶层既有键（station/code/file_path/count/...）保持不变，关键事实同时写进
  metadata 一份（会话历史投影只保留 metadata 与 summary，见 G3/G4）。

只服务 ``tools/guangdong/component_query`` 下的项目专属工具，不进共享层。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from app.tools.guangdong.query_result_status import sanitize_error_text

# 客户端层跨度校验的既有错误码（app/utils/query_window_limits.py）
WINDOW_ERROR_CODE = "query_range_too_large"

_DATA_TYPE_LABELS = {0: "原始", 1: "审核", 4: "初审", 5: "复审"}
_GRANULARITY_LABELS = {0: "小时", 1: "小时", 2: "日", 3: "月", 5: "年"}


def data_type_label(data_type: Any) -> str:
    """数据审核口径的中文标签；未知值原样回显，不臆造。"""
    try:
        return _DATA_TYPE_LABELS.get(int(data_type), f"data_type={data_type}")
    except (TypeError, ValueError):
        return f"data_type={data_type}"


def granularity_label(granularity: Any) -> str:
    """统计粒度编码的中文标签（0 与 1 在组分接口同为小时数值）。"""
    try:
        return _GRANULARITY_LABELS.get(int(granularity), f"粒度{granularity}")
    except (TypeError, ValueError):
        return f"粒度{granularity}"


def station_label(station: Optional[str], code: Optional[str]) -> str:
    """执行范围的站点表述：站点名优先，仅传编码时用编码。"""
    return f"{station}站" if station else f"编码 {code}"


def scope_text(
    station: Optional[str],
    code: Optional[str],
    start_time: Any,
    end_time: Any,
    *,
    data_type: Any = None,
    granularity: Any = None,
) -> str:
    """summary 用的执行范围前缀：站点、时段、口径（data_type+粒度）。"""
    parts = [station_label(station, code), f"{start_time} ~ {end_time}"]
    if data_type is not None and granularity is not None:
        parts.append(f"{data_type_label(data_type)}口径{granularity_label(granularity)}粒度")
    return " ".join(parts)


def externalization_note(file_path: Optional[str], total: int, sample: int) -> str:
    """外部化/采样事实的一句话表述（G3：总量、样本量、资源引用）。"""
    if file_path:
        return f"返回样本 {sample} 条，完整 {total} 条已保存 {file_path}"
    if sample < total:
        return f"完整数据落盘失败，仅内联样本 {sample}/{total} 条"
    return f"全部 {total} 条内联返回"


def quality_digest(quality_report: Any) -> Dict[str, Any]:
    """quality_report 的紧凑摘要：只保留完整率数值与闭合计数（G3）。

    历史投影只保留 metadata/summary，完整 quality_report 不进上下文；
    这里把模型需要的逐项完整率压成 ``名称 -> 完整率`` 一层。
    """
    if not isinstance(quality_report, dict):
        return {}
    digest: Dict[str, Any] = {}
    for key, value in quality_report.items():
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            digest[key] = value
        elif isinstance(value, dict) and "completeness" in value:
            digest[key] = value.get("completeness")
        elif key == "closure_ratio_in_band" and isinstance(value, dict):
            digest[key] = {"count": value.get("count"), "total": value.get("total")}
    return digest


def failed_result(
    *,
    error: Any,
    summary: str,
    station: Optional[str] = None,
    code: Optional[str] = None,
    error_code: Optional[str] = None,
    extra_metadata: Optional[Dict[str, Any]] = None,
    sanitize_limit: int = 200,
) -> Dict[str, Any]:
    """failed 信封：data=None（G5），error 脱敏，station/code 进 metadata（G5）。"""
    sanitized = sanitize_error_text(error, limit=sanitize_limit)
    metadata: Dict[str, Any] = {"station": station, "code": code}
    if error_code:
        metadata["error_code"] = error_code
    if extra_metadata:
        metadata.update(extra_metadata)
    envelope: Dict[str, Any] = {
        "status": "failed",
        "success": False,
        "data": None,
        "error": sanitized,
        "summary": summary,
        "metadata": metadata,
    }
    # 既有顶层键：station/code/error_code 沿用不删（部分失败路径测试断言顶层 station/code）
    if station is not None:
        envelope["station"] = station
    if code is not None:
        envelope["code"] = code
    if error_code:
        envelope["error_code"] = error_code
    return envelope


def client_failure_result(
    api_result: Dict[str, Any],
    *,
    station: Optional[str],
    code: Optional[str],
    start_time: Any,
    end_time: Any,
) -> Dict[str, Any]:
    """把 API 客户端的失败返回转成 failed 信封（G6/G7）。

    - 跨度超限（查询未执行）：透传客户端 error 原文与 error_code，
      summary 写明未执行与跨度事实（首句含实际跨度与上限）；
    - 其余（网络/超时/token/上游业务失败）：写失败阶段与脱敏原因。
    """
    error = str(api_result.get("error") or "未知错误")
    error_code = api_result.get("error_code")
    if error_code == WINDOW_ERROR_CODE:
        # 上限文案为工具自生成的指导文本（含上限表与拆分建议），放宽截断保留完整纠正信息
        text = sanitize_error_text(error, limit=600)
        return failed_result(
            error=text,
            summary=f"查询未执行：{text.split('。', 1)[0]}。",
            station=station,
            code=code,
            error_code=error_code,
        )
    scope = scope_text(station, code, start_time, end_time)
    return failed_result(
        error=error,
        summary=f"{scope} 查询执行失败：{sanitize_error_text(error)}",
        station=station,
        code=code,
        error_code=error_code,
    )


def empty_result(
    *,
    summary: str,
    station: Optional[str] = None,
    code: Optional[str] = None,
    extra_metadata: Optional[Dict[str, Any]] = None,
    **extra: Any,
) -> Dict[str, Any]:
    """empty 信封：查询正常完成、匹配零行（G2）。data=[]，不携带 error。"""
    metadata: Dict[str, Any] = {"station": station, "code": code}
    if extra_metadata:
        metadata.update(extra_metadata)
    envelope: Dict[str, Any] = {
        "status": "empty",
        "success": True,
        "data": [],
        "summary": summary,
        "metadata": metadata,
    }
    if station is not None:
        envelope["station"] = station
    if code is not None:
        envelope["code"] = code
    envelope.update(extra)
    return envelope
