"""空气质量单项指数与综合指数固定计算口径。

固定计算流程（与提示词口径一致）：
1. 先按 GB/T 8170-2008 四舍六入五成双修约污染物浓度；
2. 计算单项质量指数 Ii = Ci / Si（Si 取年均标准限值）；
3. 单项指数修约保留 3 位；
4. 按新标准权重（PM2.5=3、O3=2、NO2=2，其余=1）加权求和；
5. 综合指数修约保留 3 位。

旧标准（HJ 663-2013）权重均为 1。
"""

from decimal import Decimal, ROUND_HALF_EVEN
from typing import Any, Dict, Mapping, Optional

from app.utils.rounding_rules import ROUNDING_PRECISION


POLLUTANTS = ("PM2_5", "PM10", "SO2", "NO2", "CO", "O3_8h")

ANNUAL_STANDARD_LIMITS: Dict[str, Dict[str, float]] = {
    "new": {
        "PM2_5": 30,
        "PM10": 60,
        "SO2": 60,
        "NO2": 40,
        "CO": 4,
        "O3_8h": 160,
    },
    "old": {
        "PM2_5": 35,
        "PM10": 70,
        "SO2": 60,
        "NO2": 40,
        "CO": 4,
        "O3_8h": 160,
    },
}

WEIGHTS: Dict[str, Dict[str, float]] = {
    "new": {
        "PM2_5": 3,
        "PM10": 1,
        "SO2": 1,
        "NO2": 2,
        "CO": 1,
        "O3_8h": 2,
    },
    "old": {pollutant: 1 for pollutant in POLLUTANTS},
}

_ALIASES = {
    "PM2_5": "PM2_5",
    "PM2.5": "PM2_5",
    "PM25": "PM2_5",
    "PM10": "PM10",
    "SO2": "SO2",
    "NO2": "NO2",
    "CO": "CO",
    "O3_8H": "O3_8h",
    "O3_8h": "O3_8h",
    "O3": "O3_8h",
    "臭氧": "O3_8h",
    "O38H": "O3_8h",
}


class ConcentrationPrecisionError(ValueError):
    """输入浓度小数位少于固定流程修约要求时抛出。"""

    def __init__(
        self,
        pollutant: str,
        value: Any,
        provided_decimals: int,
        required_decimals: int,
        data_type: str,
    ) -> None:
        self.pollutant = pollutant
        self.value = value
        self.provided_decimals = provided_decimals
        self.required_decimals = required_decimals
        self.data_type = data_type
        super().__init__(
            f"污染物 {pollutant} 输入精度不足：data_type={data_type} 要求至少 "
            f"{required_decimals} 位小数，但输入 {value!r} 只有 {provided_decimals} 位。"
            "请传入未修约的原始/统计值（尾随零需用字符串保留，如 '0.800'），"
            "由固定流程统一修约，不要先自行修约。"
        )


def _decimal_places(value: Any) -> int:
    try:
        decimal_value = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"浓度不是合法数值: {value!r}") from exc
    if not decimal_value.is_finite():
        raise ValueError(f"浓度不是有限数值: {value!r}")
    return max(0, -decimal_value.as_tuple().exponent)


def _normalize_key(key: str) -> Optional[str]:
    text = str(key).strip().upper().replace("-", "_")
    canonical = _ALIASES.get(text)
    if canonical:
        return canonical
    if text in ("O3_8H", "O3_8H_", "O3_8"):
        return "O3_8h"
    return None


def _safe_round(value: float, precision: int) -> float:
    """四舍六入五成双（ROUND_HALF_EVEN）。"""
    decimal_value = Decimal(str(value))
    quantize_unit = Decimal("0." + "0" * precision) if precision > 0 else Decimal("1")
    return float(decimal_value.quantize(quantize_unit, rounding=ROUND_HALF_EVEN))


def _concentration_precision(pollutant: str, data_type: str) -> int:
    return int(ROUNDING_PRECISION.get(data_type, {}).get(pollutant, 2))


def _validate_concentration_precision(
    pollutant: str, value: Any, data_type: str
) -> int:
    required = _concentration_precision(pollutant, data_type)
    provided = _decimal_places(value)
    if provided < required:
        raise ConcentrationPrecisionError(
            pollutant=pollutant,
            value=value,
            provided_decimals=provided,
            required_decimals=required,
            data_type=data_type,
        )
    return required


def calculate_single_index(
    concentration: Any,
    pollutant: str,
    standard: str = "new",
    data_type: Optional[str] = None,
) -> Optional[float]:
    """按固定口径计算单项质量指数：先修约浓度，再 Ii=Ci/Si 并保留 3 位。"""
    if concentration is None:
        return None
    canonical = _normalize_key(pollutant)
    if canonical is None:
        raise ValueError(f"未知污染物: {pollutant}")

    std = standard.lower()
    if std not in ANNUAL_STANDARD_LIMITS:
        raise ValueError(f"未知标准: {standard}，可选 new/old")

    dtype = data_type or ("statistical_data_old" if std == "old" else "statistical_data")
    if dtype not in ROUNDING_PRECISION:
        raise ValueError(f"未知修约类型: {dtype}")

    precision = _validate_concentration_precision(canonical, concentration, dtype)
    try:
        raw_value = float(concentration)
    except (TypeError, ValueError):
        raise ValueError(f"污染物 {pollutant} 的浓度不是数值: {concentration!r}")

    rounded_concentration = _safe_round(raw_value, precision)
    single_index = rounded_concentration / ANNUAL_STANDARD_LIMITS[std][canonical]
    return _safe_round(single_index, 3)


def calculate_air_quality_index(
    concentrations: Mapping[str, Any],
    standard: str = "new",
    data_type: Optional[str] = None,
) -> Dict[str, Any]:
    """按固定口径计算单项指数与综合指数，返回完整中间过程。

    Args:
        concentrations: 六项污染物浓度，键支持 PM2_5/PM2.5/PM10/SO2/NO2/CO/O3/O3_8h 等写法。
        standard: "new"（HJ 663-2026 加权）或 "old"（HJ 663-2013 等权）。
        data_type: 浓度修约类型，默认新标准用 statistical_data、旧标准用 statistical_data_old；
            原始/日数据可显式传 raw_data。

    Returns:
        dict：含修约后浓度、单项指数、权重、加权项、综合指数和缺失项。
    """
    std = standard.lower()
    if std not in ANNUAL_STANDARD_LIMITS:
        raise ValueError(f"未知标准: {standard}，可选 new/old")

    dtype = data_type or ("statistical_data_old" if std == "old" else "statistical_data")
    if dtype not in ROUNDING_PRECISION:
        raise ValueError(f"未知修约类型: {dtype}")

    normalized: Dict[str, Any] = {}
    for key, value in concentrations.items():
        canonical = _normalize_key(key)
        if canonical is None:
            raise ValueError(f"未知污染物: {key}")
        normalized[canonical] = value

    limits = ANNUAL_STANDARD_LIMITS[std]
    weights = WEIGHTS[std]
    rounded_concentrations: Dict[str, Optional[float]] = {}
    single_indices: Dict[str, Optional[float]] = {}
    weighted_indices: Dict[str, Optional[float]] = {}
    missing = []

    for pollutant in POLLUTANTS:
        value = normalized.get(pollutant)
        if value is None:
            rounded_concentrations[pollutant] = None
            single_indices[pollutant] = None
            weighted_indices[pollutant] = None
            missing.append(pollutant)
            continue

        precision = _validate_concentration_precision(pollutant, value, dtype)
        try:
            raw_value = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"污染物 {pollutant} 的浓度不是数值: {value!r}")

        rounded = _safe_round(raw_value, precision)
        index = _safe_round(rounded / limits[pollutant], 3)
        rounded_concentrations[pollutant] = rounded
        single_indices[pollutant] = index
        weighted_indices[pollutant] = _safe_round(index * weights[pollutant], 3)

    total = sum(value for value in weighted_indices.values() if value is not None)
    composite_index = _safe_round(total, 3)

    return {
        "standard": std,
        "data_type": dtype,
        "limits": dict(limits),
        "weights": dict(weights),
        "concentrations": rounded_concentrations,
        "single_indices": single_indices,
        "weighted_indices": weighted_indices,
        "composite_index": composite_index,
        "missing_pollutants": missing,
        "complete": not missing,
    }
