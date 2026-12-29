"""平台枚举 → 规范现象 ID（方案第 3 节第 1 步；10.3 受控模板）。

匹配路径只认登记字段：平台告警规则类型（``ddRuleType``，即线索标签的 ``tag_name``）、
调用类型（``callType``）、结构化因子，以及受控模板解析出的仪器参数。因子只接受规则线索自带的结构化
字段，且必须是封闭因子集里的代码。不从告警正文按关键词猜现象；因子未知时显式返回「未定」，不退回
成任何现象。

仪器参数类告警（规则 ``仪器状态超上下限报警``）的 ``tag_object`` 自带固定模板
（``instrument_parameter_v1``：``<因子>-<厂商>-<型号>-<参数>的值为<数值><单位>，<低于|超过>限定值【<阈值>】``）。
模板只解析因子、厂商、型号、参数、数值与单位，用来定位现象——不据此判定故障原因。模板标识、允许单位
（``param_units``）和（参数 × 因子 → 现象）清单（``params``）都写在映射表里；模板不匹配记「信息不足」，
单位不在该参数的允许值内记「条件冲突」，其余可确认的通用路径与具体缺口分别保留。

映射表是项目资产（``phenomenon_map.json``），与知识资产放在同一目录、可审阅、可版本化。
它本身是待专家审核的草稿：把某条规则映射到哪个现象，是知识口径问题。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

# 六项污染物及其常见写法。因子只在这个封闭集合里认定，别的一律当作未知。
CANONICAL_FACTORS: tuple[str, ...] = ("PM10", "PM2.5", "SO2", "NO2", "CO", "O3", "NO", "NOX")

_MAPPED = "mapped"              # 已映射到规范现象
_UNRESOLVED = "unresolved"      # 规则依赖因子，而因子未知：现象未定
_OUT_OF_SCOPE = "out_of_scope"  # 因子（或参数）已知但未登记现象
_EXCLUDED = "excluded"          # 显式登记为「不是诊断现象」（如只作旁证的偏差告警）
_UNMAPPED = "unmapped"          # 映射表没有这条规则
_INFO_MISSING = "info_missing"  # 信息不足：模板不匹配、参数无法解析
_CONFLICT = "conflict"          # 条件冲突：单位不在该参数的允许值内等

REASONS = {
    _UNRESOLVED: "需要已知因子",
    _OUT_OF_SCOPE: "该因子未登记现象",
    _EXCLUDED: "显式不参与",
    _UNMAPPED: "规则未登记",
    _INFO_MISSING: "信息不足",
    _CONFLICT: "条件冲突",
}

INSTRUMENT_TEMPLATE = "instrument_parameter_v1"
# <因子>-<厂商>-<型号>-<参数>的值为<数值><单位>，<低于|超过>限定值【<阈值>】
_INSTRUMENT_PATTERN = re.compile(
    r"^(?P<factor>[A-Za-z0-9.]+)-(?P<vendor>[^-]+)-(?P<model>[^-]+)-(?P<parameter>[^的]+?)"
    r"的值为(?P<value>-?\d+(?:\.\d+)?)(?P<unit>[^，,]*?)[，,](?P<direction>低于|超过)"
    r"限定值[【\[]?(?P<limit>-?\d+(?:\.\d+)?)[】\]]?$"
)


def normalize_factor(value: Any) -> str | None:
    """把因子代码归一成规范名；不在封闭集合内返回 None（未知）。"""
    text = re.sub(r"[\s_.]", "", str(value or "")).upper()
    aliases = {"PM25": "PM2.5", "PM2P5": "PM2.5"}
    text = aliases.get(text, text)
    return text if text in CANONICAL_FACTORS else None


class MappingError(ValueError):
    """映射表不合法。"""


@dataclass(frozen=True, slots=True)
class InstrumentParameterAlarm:
    """受控模板 ``instrument_parameter_v1`` 的解析结果。只用于定位现象，不判定故障原因。"""

    factor: str
    vendor: str
    model: str
    parameter: str
    value: str
    unit: str
    direction: str
    limit: str

    @property
    def device_model(self) -> str:
        return f"{self.vendor}-{self.model}"


def parse_instrument_parameter_alarm(text: Any) -> InstrumentParameterAlarm | None:
    """按登记模板解析仪器参数越限告警的 ``tag_object``；模板不匹配返回 None（不猜）。"""
    match = _INSTRUMENT_PATTERN.match(str(text or "").strip())
    if match is None:
        return None
    parts = match.groupdict()
    return InstrumentParameterAlarm(
        factor=parts["factor"], vendor=parts["vendor"].strip(), model=parts["model"].strip(),
        parameter=parts["parameter"].strip(), value=parts["value"], unit=parts["unit"].strip(),
        direction=parts["direction"], limit=parts["limit"])


def instrument_template_issue(parsed: InstrumentParameterAlarm) -> tuple[str, str] | None:
    """核对模板数值与方向的矛盾（评审 16.1）：同一语句内同单位比较显示值与限定值。

    显示值与限定值明确矛盾（「超过」却小于、「低于」却大于）→ ``("conflict", 原因)``；
    两者相等时比较规则与舍入精度未核实，不能当作正常越限也不判冲突 → ``("info_missing", 原因)``；
    正常越限返回 None。只用于映射核对，不据此认定设备故障或数据无效。
    """
    try:
        value, limit = Decimal(parsed.value), Decimal(parsed.limit)
    except (InvalidOperation, ValueError):
        return ("info_missing", "数值无法解析为十进制，不能核对与限定值的关系")
    if value == limit:
        return ("info_missing",
                f"显示值等于限定值（{parsed.value} / {parsed.limit}），比较规则与舍入精度未核实")
    if parsed.direction == "超过" and value < limit:
        return ("conflict", f"数值 {parsed.value} 未超过限定值 {parsed.limit}，与「超过」方向矛盾")
    if parsed.direction == "低于" and value > limit:
        return ("conflict", f"数值 {parsed.value} 未低于限定值 {parsed.limit}，与「低于」方向矛盾")
    return None


@dataclass(frozen=True, slots=True)
class Resolution:
    """一条线索的映射结果。``phenomenon`` 只在 ``mapped`` 时有值。"""

    status: str
    phenomenon: str | None = None
    reason: str = ""

    @property
    def mapped(self) -> bool:
        return self.status == _MAPPED

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "phenomenon": self.phenomenon, "reason": self.reason}


@dataclass(frozen=True, slots=True)
class ParameterEntry:
    """受控模板规则里的一条（参数 × 因子 → 现象）登记。"""

    parameter: str
    factor: str
    phenomenon: str

    def to_dict(self) -> dict[str, Any]:
        return {"parameter": self.parameter, "factor": self.factor, "phenomenon": self.phenomenon}


@dataclass(frozen=True, slots=True)
class RuleEntry:
    rule: str
    phenomenon: str | None
    call_type: str | None = None
    factors: tuple[str, ...] = ()      # 空表示不依赖因子
    note: str = ""
    param_template: str = ""           # 受控模板标识；非空时按参数维度解析
    params: tuple[ParameterEntry, ...] = ()
    param_units: tuple[tuple[str, tuple[str, ...]], ...] = ()   # 参数 → 允许单位（小写）

    def units_for(self, parameter: str) -> tuple[str, ...]:
        for name, units in self.param_units:
            if name == parameter:
                return units
        return ()

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"rule": self.rule, "phenomenon": self.phenomenon}
        if self.call_type:
            data["call_type"] = self.call_type
        if self.factors:
            data["factors"] = list(self.factors)
        if self.param_template:
            data["param_template"] = self.param_template
        if self.params:
            data["params"] = [item.to_dict() for item in self.params]
        if self.param_units:
            data["param_units"] = {name: list(units) for name, units in self.param_units}
        if self.note:
            data["note"] = self.note
        return data


class PhenomenonMap:
    """规则 × 因子（× 参数）→ 规范现象。只读；``digest`` 是映射表的内容版本。"""

    def __init__(self, data: dict[str, Any]):
        if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
            raise MappingError("映射表必须是一个含 rules 列表的对象")
        self.version = str(data.get("version") or "")
        self.status = str(data.get("status") or "draft")
        codes = data.get("factor_codes")
        self.factor_codes: tuple[str, ...] = tuple(codes) if codes else CANONICAL_FACTORS
        if not self.factor_codes or any(normalize_factor(code) != code for code in self.factor_codes):
            raise MappingError("factor_codes 必须是非空的规范因子名列表")
        self._text = json.dumps(
            {"version": self.version, "status": self.status, "factor_codes": list(self.factor_codes),
             "rules": sorted((r for r in data["rules"] if isinstance(r, dict)),
                             key=lambda r: (str(r.get("rule") or ""), str(r.get("call_type") or "")))},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self.digest = hashlib.sha256(self._text.encode("utf-8")).hexdigest()
        self.entries: tuple[RuleEntry, ...] = tuple(self._entry(rule) for rule in data["rules"])
        seen: set[tuple[str, str]] = set()
        for entry in self.entries:
            key = (entry.rule, entry.call_type or "")
            if key in seen:
                raise MappingError(f"映射表规则重复：{entry.rule}（call_type={entry.call_type or '任意'}）")
            seen.add(key)

    def _entry(self, raw: dict[str, Any]) -> RuleEntry:
        rule = str(raw.get("rule") or "").strip()
        if not rule:
            raise MappingError("映射表的规则名不能为空")
        phenomenon = raw.get("phenomenon")
        if phenomenon is not None:
            phenomenon = str(phenomenon).strip()
            if not phenomenon:
                raise MappingError(f"规则 {rule} 的 phenomenon 为空串；不参与请显式写 null")
        factors = tuple(
            normalized for normalized in (
                normalize_factor(item) for item in (raw.get("factors") or ()))
            if normalized is not None)
        if raw.get("factors") and len(factors) != len(raw["factors"]):
            raise MappingError(f"规则 {rule} 的 factors 含未知因子代码")
        template = str(raw.get("param_template") or "").strip()
        if template and template != INSTRUMENT_TEMPLATE:
            raise MappingError(f"规则 {rule} 的 param_template 未登记：{template!r}")
        params: list[ParameterEntry] = []
        raw_params = raw.get("params") or ()
        if raw_params and not isinstance(raw_params, list):
            raise MappingError(f"规则 {rule} 的 params 必须是列表")
        for item in raw_params:
            if not isinstance(item, dict):
                raise MappingError(f"规则 {rule} 的 params 条目必须是对象")
            name = str(item.get("parameter") or "").strip()
            factor = normalize_factor(item.get("factor"))
            target = str(item.get("phenomenon") or "").strip()
            if not name or factor is None or not target:
                raise MappingError(f"规则 {rule} 的 params 条目需要 parameter、规范 factor 与 phenomenon")
            params.append(ParameterEntry(parameter=name, factor=factor, phenomenon=target))
        if template and not params:
            raise MappingError(f"规则 {rule} 声明了 param_template 却没有登记任何 params")
        if params and not template:
            raise MappingError(f"规则 {rule} 登记了 params 却没有声明 param_template")
        if params and phenomenon is not None:
            raise MappingError(f"规则 {rule} 不能同时登记 phenomenon 与 params")
        if factors and not params and phenomenon is None:
            raise MappingError(f"规则 {rule} 限定了因子却没有现象")
        units_raw = raw.get("param_units") or {}
        if not isinstance(units_raw, dict):
            raise MappingError(f"规则 {rule} 的 param_units 必须是 参数→允许单位 的对象")
        units: list[tuple[str, tuple[str, ...]]] = []
        for name, values in sorted(units_raw.items()):
            if not isinstance(values, list) or not values or any(
                    not isinstance(value, str) or not value.strip() for value in values):
                raise MappingError(f"规则 {rule} 的参数 {name} 允许单位必须是非空字符串列表")
            units.append((str(name).strip(), tuple(value.strip().lower() for value in values)))
        call_type = str(raw.get("call_type") or "").strip() or None
        return RuleEntry(rule=rule, phenomenon=phenomenon, call_type=call_type, factors=factors,
                         note=str(raw.get("note") or ""), param_template=template,
                         params=tuple(params), param_units=tuple(units))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PhenomenonMap":
        return cls(data)

    def _select(self, rule: str, call_type: str | None) -> tuple[RuleEntry | None, str]:
        """按规则与调用类型选条目：精确匹配 → 通用条目 → 该规则唯一条目。"""
        candidates = [entry for entry in self.entries if entry.rule == rule]
        if not candidates:
            return None, REASONS[_UNMAPPED]
        exact = [entry for entry in candidates if entry.call_type and entry.call_type == call_type]
        generic = [entry for entry in candidates if not entry.call_type]
        if exact:
            return exact[0], ""
        if generic:
            return generic[0], ""
        if len(candidates) == 1:
            return candidates[0], ""
        return None, "规则有多个调用类型条目，调用类型未知或不匹配"

    def template_for(self, rule: str, *, call_type: str | None = None) -> str:
        """该规则（调用类型）登记的受控模板标识；没有模板返回空串。"""
        entry, _ = self._select(str(rule or "").strip(), call_type)
        return entry.param_template if entry is not None else ""

    def units_for(self, rule: str, *, call_type: str | None = None, parameter: str = "") -> tuple[str, ...]:
        """该规则下某参数的允许单位（小写）；未登记返回空元组。"""
        entry, _ = self._select(str(rule or "").strip(), call_type)
        return entry.units_for(parameter) if entry is not None else ()

    def resolve(self, rule: str, *, call_type: str | None = None, factor: str | None = None,
                parameter: str | None = None, template_issue: tuple[str, str] | None = None) -> Resolution:
        """规则 × 因子（× 参数）→ 现象。

        同一规则可以按调用类型细分条目：先找调用类型精确匹配的，其次该规则的通用条目，最后是该
        规则唯一的条目（它声明的调用类型只作说明）。调用类型未知、而规则又有多个细分条目时无法
        判定，按未登记处理并说明原因。

        受控模板条目（``param_template``）另要求调用方先按模板解析线索：模板问题经
        ``template_issue=(status, reason)`` 传入（信息不足 / 条件冲突）；其余按（因子，参数）查找登记。
        """
        name = str(rule or "").strip()
        normalized = normalize_factor(factor)
        factor = normalized if normalized in self.factor_codes else None
        entry, problem = self._select(name, call_type)
        if entry is None:
            return Resolution(_UNMAPPED, reason=problem)
        if entry.param_template:
            if template_issue is not None:
                status, reason = template_issue
                return Resolution(status, reason=reason)
            if not isinstance(parameter, str) or not parameter.strip():
                return Resolution(_INFO_MISSING, reason="模板未给出可识别的参数")
            parameter = parameter.strip()
            if factor is None:
                return Resolution(_UNRESOLVED, reason=REASONS[_UNRESOLVED])
            for item in entry.params:
                if item.parameter == parameter and item.factor == factor:
                    return Resolution(_MAPPED, phenomenon=item.phenomenon)
            if any(item.parameter == parameter for item in entry.params):
                return Resolution(_OUT_OF_SCOPE, reason="该因子的此参数未登记现象")
            return Resolution(_OUT_OF_SCOPE, reason="该参数未登记现象")
        if entry.phenomenon is None:
            return Resolution(_EXCLUDED, reason=REASONS[_EXCLUDED])
        if entry.factors:
            if factor is None:
                return Resolution(_UNRESOLVED, reason=REASONS[_UNRESOLVED])
            if factor not in entry.factors:
                return Resolution(_OUT_OF_SCOPE, reason=REASONS[_OUT_OF_SCOPE])
        return Resolution(_MAPPED, phenomenon=entry.phenomenon)

    def unmapped_rules(self, observed: dict[str, int]) -> list[tuple[str, int]]:
        """观察到的规则里，映射表没有任何条目的那些（含次数），按次数降序。"""
        known = {entry.rule for entry in self.entries}
        return sorted(((rule, count) for rule, count in observed.items() if rule not in known),
                      key=lambda item: (-item[1], item[0]))

    def phenomena(self) -> tuple[str, ...]:
        """映射表里出现过的全部现象 ID（供对账/统计）。"""
        values: set[str] = set()
        for entry in self.entries:
            if entry.phenomenon:
                values.add(entry.phenomenon)
            values.update(item.phenomenon for item in entry.params)
        return tuple(sorted(values))

    def check_against(self, index) -> list[str]:
        """映射到的现象必须存在于知识资产；缺失的列出来，不在这里拒绝加载。"""
        return [f"映射的现象 {phenomenon} 不在知识资产 {index.version} 中"
                for phenomenon in sorted(self.phenomena()) if phenomenon not in index.nodes]
