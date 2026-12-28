"""平台枚举 → 规范现象 ID（方案第 3 节第 1 步）。

匹配路径只认登记字段：平台告警规则类型（``ddRuleType``，即线索标签的 ``tag_name``）、
调用类型（``callType``）和因子。因子只接受规则线索自带的结构化字段，且必须是封闭因子集
里的代码。不从告警正文按关键词猜现象；因子未知时显式返回「未定」，不退回成任何现象。

映射表是项目资产（``phenomenon_map.json``），与知识资产放在同一目录、可审阅、可版本化。
它本身是待专家审核的草稿：把某条规则映射到哪个现象，是知识口径问题。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

# 六项污染物及其常见写法。因子只在这个封闭集合里认定，别的一律当作未知。
CANONICAL_FACTORS: tuple[str, ...] = ("PM10", "PM2.5", "SO2", "NO2", "CO", "O3", "NO", "NOX")

_MAPPED = "mapped"              # 已映射到规范现象
_UNRESOLVED = "unresolved"      # 规则依赖因子，而因子未知：现象未定
_OUT_OF_SCOPE = "out_of_scope"  # 因子已知但不在该规则的适用因子内：没有为它登记现象
_EXCLUDED = "excluded"          # 显式登记为「不是诊断现象」（如只作旁证的偏差告警）
_UNMAPPED = "unmapped"          # 映射表没有这条规则

REASONS = {
    _UNRESOLVED: "需要已知因子",
    _OUT_OF_SCOPE: "该因子未登记现象",
    _EXCLUDED: "显式不参与",
    _UNMAPPED: "规则未登记",
}


def normalize_factor(value: Any) -> str | None:
    """把因子代码归一成规范名；不在封闭集合内返回 None（未知）。"""
    text = re.sub(r"[\s_.]", "", str(value or "")).upper()
    aliases = {"PM25": "PM2.5", "PM2P5": "PM2.5"}
    text = aliases.get(text, text)
    return text if text in CANONICAL_FACTORS else None


class MappingError(ValueError):
    """映射表不合法。"""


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
class RuleEntry:
    rule: str
    phenomenon: str | None
    call_type: str | None = None
    factors: tuple[str, ...] = ()      # 空表示不依赖因子
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"rule": self.rule, "phenomenon": self.phenomenon}
        if self.call_type:
            data["call_type"] = self.call_type
        if self.factors:
            data["factors"] = list(self.factors)
        if self.note:
            data["note"] = self.note
        return data


class PhenomenonMap:
    """规则 × 因子 → 规范现象。只读；``digest`` 是映射表的内容版本。"""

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
        if factors and phenomenon is None:
            raise MappingError(f"规则 {rule} 限定了因子却没有现象")
        call_type = str(raw.get("call_type") or "").strip() or None
        return RuleEntry(rule=rule, phenomenon=phenomenon, call_type=call_type,
                         factors=factors, note=str(raw.get("note") or ""))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PhenomenonMap":
        return cls(data)

    def resolve(self, rule: str, *, call_type: str | None = None, factor: str | None = None) -> Resolution:
        """规则 × 因子 → 现象。

        同一规则可以按调用类型细分条目：先找调用类型精确匹配的，其次该规则的通用条目，最后是该
        规则唯一的条目（它声明的调用类型只作说明）。调用类型未知、而规则又有多个细分条目时无法
        判定，按未登记处理并说明原因。
        """
        name = str(rule or "").strip()
        normalized = normalize_factor(factor)
        factor = normalized if normalized in self.factor_codes else None
        candidates = [entry for entry in self.entries if entry.rule == name]
        if not candidates:
            return Resolution(_UNMAPPED, reason=REASONS[_UNMAPPED])
        exact = [entry for entry in candidates if entry.call_type and entry.call_type == call_type]
        generic = [entry for entry in candidates if not entry.call_type]
        if exact:
            entry = exact[0]
        elif generic:
            entry = generic[0]
        elif len(candidates) == 1:
            entry = candidates[0]
        else:
            return Resolution(_UNMAPPED, reason="规则有多个调用类型条目，调用类型未知或不匹配")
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

    def check_against(self, index) -> list[str]:
        """映射到的现象必须存在于知识资产；缺失的列出来，不在这里拒绝加载。"""
        missing = sorted({
            entry.phenomenon for entry in self.entries
            if entry.phenomenon and entry.phenomenon not in index.nodes})
        return [f"映射的现象 {phenomenon} 不在知识资产 {index.version} 中" for phenomenon in missing]
