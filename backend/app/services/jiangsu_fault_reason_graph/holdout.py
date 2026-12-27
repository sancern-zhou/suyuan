"""留出集划分（阶段 A-5）。只做抽样与冻结，不做成因判断。

对应方案 5.3：按主要验证目标分层，专家定层，不能靠关键词；稀有层过采样；覆盖作废、
撤回和冲突表单；样本不足时记录缺口。本模块不读数据库：调用方把候选行（已脱敏的 ID 与
专家标注）传进来，输出分层结果与冻结清单。抽签使用固定种子，同一输入得到同一留出集。

专家标注字段 ``target`` 取值见 :class:`ValidationTarget`；``confirmed_normal`` 表示现场确认
设备正常，它与「真实污染」分别标注（方案 5.3：前者不自动证明后者）。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any


class ValidationTarget(StrEnum):
    """主要验证目标。每例只计一次，允许附加标签。"""

    REAL_POLLUTION = "real_pollution"            # 真实污染
    SITE_NORMAL = "site_normal"                  # 现场核查正常（不自动等于真实污染）
    PM_SAMPLING = "pm_sampling"                  # 颗粒物采样异常
    QC_CALIBRATION = "qc_calibration"            # 质控及校准异常
    INSTRUMENT_PART = "instrument_part"          # 仪器部件故障
    POWER_NETWORK = "power_network"              # 供电、网络及传输
    COMPOSITE = "composite"                      # 多原因复合异常
    UNLOCATED = "unlocated"                      # 原因未定位或证据不足


# 方案 5.3 的计划例数。真实污染与现场核查正常合计 12。
PLANNED: dict[str, int] = {
    "real_pollution_or_site_normal": 12,
    ValidationTarget.PM_SAMPLING: 10,
    ValidationTarget.QC_CALIBRATION: 8,
    ValidationTarget.INSTRUMENT_PART: 6,
    ValidationTarget.POWER_NETWORK: 5,
    ValidationTarget.COMPOSITE: 5,
    ValidationTarget.UNLOCATED: 4,
}
_REAL_LAYER = (ValidationTarget.REAL_POLLUTION, ValidationTarget.SITE_NORMAL)


@dataclass(frozen=True, slots=True)
class Candidate:
    """一行候选。``row_id`` 是去标识的稳定行号；``order_id`` 用于按工单整体分组。"""

    row_id: str
    order_id: str
    target: ValidationTarget
    multi_version: bool = False     # 该工单的 FaultProcess 有多个不同文本的版本（冲突/退回重提）
    revoked_order: bool = False     # 工单已作废/撤回
    extra_labels: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Stratum:
    target: str
    planned: int
    available: int
    selected: tuple[str, ...]
    short_by: int                   # 负数或 0 表示满足；正数表示缺口


@dataclass(frozen=True, slots=True)
class Split:
    """划分结果。``holdout`` 是留出集，``train`` 是可用于归纳的其余候选。"""

    holdout: tuple[Candidate, ...]
    train: tuple[Candidate, ...]
    strata: tuple[Stratum, ...]
    seed: str
    digest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "digest": self.digest,
            "strata": [asdict(s) for s in self.strata],
            "holdout": [asdict(c) for c in self.holdout],
            "train_count": len(self.train),
            "holdout_count": len(self.holdout),
        }


def _layer_of(target: ValidationTarget) -> str:
    return "real_pollution_or_site_normal" if target in _REAL_LAYER else str(target)


def _draw_key(seed: str, row_id: str) -> str:
    return hashlib.sha256(f"{seed}|{row_id}".encode("utf-8")).hexdigest()


def split(candidates: tuple[Candidate, ...], *, seed: str, ratios: dict[str, float] | None = None) -> Split:
    """按层抽样。``ratios`` 可对稀有层过采样（默认每层按计划例数抽，不足则全取）。

    抽签顺序由 ``sha256(seed|row_id)`` 决定，与输入顺序无关。同一工单（``order_id``）的行
    只会整体落在一侧；多版本工单优先选入留出集以覆盖冲突表单。
    """
    by_layer: dict[str, list[Candidate]] = {}
    for cand in candidates:
        by_layer.setdefault(_layer_of(cand.target), []).append(cand)

    chosen: dict[str, Candidate] = {}
    strata: list[Stratum] = []
    for layer, planned in PLANNED.items():
        pool = sorted(by_layer.get(layer, ()), key=lambda c: (_draw_key(seed, c.row_id), c.row_id))
        # 多版本与已撤回的候选排前面：方案要求留出集覆盖这两类。
        pool.sort(key=lambda c: (not c.multi_version and not c.revoked_order,))
        target_n = planned if ratios is None else max(1, round(planned * ratios.get(layer, 1.0)))
        taken: list[str] = []
        for cand in pool:
            if len(taken) >= target_n:
                break
            if cand.order_id in {c.order_id for c in chosen.values()}:
                continue
            chosen[cand.row_id] = cand
            taken.append(cand.row_id)
        strata.append(Stratum(layer, target_n, len(pool), tuple(taken), max(0, target_n - len(taken))))

    holdout = tuple(chosen.values())
    holdout_orders = {c.order_id for c in holdout}
    train = tuple(c for c in candidates if c.order_id not in holdout_orders and c.row_id not in chosen)
    payload = json.dumps(
        {"seed": seed, "holdout": sorted(c.row_id for c in holdout), "train": sorted(c.row_id for c in train)},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return Split(holdout=holdout, train=train, strata=tuple(strata), seed=seed, digest=digest)


def excluded_order_ids(holdout: Split) -> set[str]:
    """训练/归纳时必须排除的工单 ID：留出集里的全部工单。来源隔离由调用方据此执行。"""
    return {c.order_id for c in holdout.holdout}
