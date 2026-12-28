"""留出集划分（阶段 A-5）。只做抽样与冻结，不做成因判断。

对应方案 5.3：按主要验证目标分层，专家定层，不能靠关键词；稀有层过采样；覆盖作废、
撤回和冲突表单；样本不足时记录缺口。本模块不读数据库：调用方把候选行（已脱敏的 ID 与
专家标注）传进来，输出分层结果与冻结清单。

三条硬约束：

- **唯一性**：``row_id`` 全局唯一；``order_id`` 只能属于一个 ``event_id``；同一 ``order_id``
  的各行 ``target`` 必须一致（一单多行不能被标成互相矛盾的层）；同一事件的全部行必须标成
  同一个主要验证目标（主层），辅助标签放 ``extra_labels``——跨层冲突交专家确认，不静默选层。
- **事件级来源隔离与抽样单位**：分组与抽签单位都是 ``event_id``（智能事件及其关联的全部
  工单）。同一事件的所有工单、所有行只落一侧，也只在它的主层里计一个可用事件。分层计划
  与缺口都按事件计；工单数与行数另存供追溯。``excluded_source_ids`` 给出归纳时必须整体
  排除的事件与工单。
- **完整内容版本冻结**：``digest`` 覆盖全部候选的全部字段、种子与计划表。任何标注、顺序
  无关的内容变化都会改变 digest；输入书写顺序不改变 digest。

抽签顺序由 ``sha256(seed|event_id)`` 决定，与输入顺序无关。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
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


class HoldoutError(ValueError):
    """候选集合违反硬约束。"""


@dataclass(frozen=True, slots=True)
class Candidate:
    """一行候选。``row_id`` 是去标识的稳定行号。

    ``event_id`` 是隔离单位：一个智能事件及其关联的全部工单。``order_id`` 是其中一张工单。
    一单多行时各行 ``target`` 必须一致。
    """

    row_id: str
    order_id: str
    event_id: str
    target: ValidationTarget
    multi_version: bool = False     # 该工单的 FaultProcess 有多个不同文本的版本（冲突/退回重提）
    revoked_order: bool = False     # 工单已作废/撤回
    extra_labels: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # 直接传字符串也统一成枚举；写错的层名当场报错，不能悄悄生成一个计划表里没有的层。
        try:
            target = ValidationTarget(self.target)
        except ValueError as exc:
            raise HoldoutError(f"未知的验证目标 {self.target!r}") from exc
        object.__setattr__(self, "target", target)

    def content(self) -> dict[str, Any]:
        """参与内容摘要的全部字段（书写顺序无关：extra_labels 排序）。"""
        return {
            "row_id": self.row_id, "order_id": self.order_id, "event_id": self.event_id,
            "target": str(self.target), "multi_version": self.multi_version,
            "revoked_order": self.revoked_order, "extra_labels": sorted(self.extra_labels),
        }


@dataclass(frozen=True, slots=True)
class Stratum:
    target: str
    planned: int                   # 计划抽的事件数
    available: int                 # 该层可抽的独立事件数（一事件多工单多行只算一个事件）
    selected: tuple[str, ...]      # 抽中的事件号（排序）
    short_by: int                  # 0 表示满足；正数表示缺口（按事件计）
    order_count: int = 0           # 该层可用事件关联的工单数（追溯用，不参与抽签）
    row_count: int = 0             # 该层可用事件的候选行数（追溯用，不参与抽签）


@dataclass(frozen=True, slots=True)
class Exclusion:
    """归纳时必须整体排除的来源：留出集里的全部事件与工单。"""

    event_ids: tuple[str, ...] = field(default_factory=tuple)
    order_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {"event_ids": list(self.event_ids), "order_ids": list(self.order_ids)}


@dataclass(frozen=True, slots=True)
class Split:
    """划分结果。``holdout`` 是留出集，``train`` 是可用于归纳的其余候选。"""

    holdout: tuple[Candidate, ...]
    train: tuple[Candidate, ...]
    strata: tuple[Stratum, ...]
    seed: str
    content_digest: str             # 输入全部候选的内容版本
    split_digest: str               # 划分结果的内容版本（含 content_digest）
    exclusion: Exclusion = field(default_factory=Exclusion)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "content_digest": self.content_digest,
            "split_digest": self.split_digest,
            "exclusion": self.exclusion.to_dict(),
            "strata": [asdict(s) for s in self.strata],
            "holdout": [c.content() for c in self.holdout],
            "train_count": len(self.train),
            "holdout_count": len(self.holdout),
        }


def _layer_of(target: ValidationTarget) -> str:
    return "real_pollution_or_site_normal" if target in _REAL_LAYER else str(target)


def _draw_key(seed: str, row_id: str) -> str:
    return hashlib.sha256(f"{seed}|{row_id}".encode("utf-8")).hexdigest()


def content_digest(candidates: tuple[Candidate, ...], *, seed: str) -> str:
    """输入内容版本：全部候选的全部字段 + 种子 + 计划表，与书写顺序无关。"""
    payload = {
        "seed": seed,
        "planned": {str(k): v for k, v in sorted(PLANNED.items(), key=lambda kv: str(kv[0]))},
        "candidates": sorted((c.content() for c in candidates), key=lambda c: c["row_id"]),
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def validate_candidates(candidates: tuple[Candidate, ...]) -> None:
    """唯一性与一致性校验。违反即抛 :class:`HoldoutError`。"""
    seen_rows: dict[str, Candidate] = {}
    order_event: dict[str, str] = {}
    order_target: dict[str, ValidationTarget] = {}
    event_target: dict[str, ValidationTarget] = {}
    for cand in candidates:
        if not cand.row_id or not cand.order_id or not cand.event_id:
            raise HoldoutError(f"候选 {cand.row_id!r} 缺少 row_id / order_id / event_id")
        if cand.row_id in seen_rows:
            raise HoldoutError(f"row_id 重复：{cand.row_id}")
        seen_rows[cand.row_id] = cand
        if cand.order_id in order_event and order_event[cand.order_id] != cand.event_id:
            raise HoldoutError(
                f"工单 {cand.order_id} 被归到两个事件：{order_event[cand.order_id]} 与 {cand.event_id}"
            )
        order_event[cand.order_id] = cand.event_id
        if cand.order_id in order_target and order_target[cand.order_id] != cand.target:
            raise HoldoutError(
                f"工单 {cand.order_id} 的多行被标成不同的验证目标："
                f"{order_target[cand.order_id]} 与 {cand.target}"
            )
        order_target[cand.order_id] = cand.target
        if cand.event_id in event_target and event_target[cand.event_id] != cand.target:
            # 每事件一个主层；跨层冲突不能静默选层，交专家确认标注。
            raise HoldoutError(
                f"事件 {cand.event_id} 的候选行被标到不同主层："
                f"{event_target[cand.event_id]} 与 {cand.target}（跨层冲突需专家确认；辅助标签放 extra_labels）"
            )
        event_target[cand.event_id] = cand.target


def split(
    candidates: tuple[Candidate, ...], *, seed: str, ratios: dict[str, float] | None = None
) -> Split:
    """按层抽样。``ratios`` 可对稀有层过采样（默认每层按计划事件数抽，不足则全取）。

    抽签单位是独立事件：抽签顺序由 ``sha256(seed|event_id)`` 决定，与输入顺序无关。
    抽中一个事件即整体落入留出集（其全部工单与版本一起隔离）。含多版本或已撤回工单的
    事件优先选入留出集，以覆盖冲突表单。分层计数 realized 与缺口都按事件计。
    """
    validate_candidates(candidates)
    digest = content_digest(candidates, seed=seed)
    events: dict[str, list[Candidate]] = {}
    for cand in candidates:
        events.setdefault(cand.event_id, []).append(cand)
    by_layer: dict[str, dict[str, list[Candidate]]] = {}
    for event_id, rows in events.items():
        by_layer.setdefault(_layer_of(rows[0].target), {})[event_id] = rows
    uncovered = set(by_layer) - set(PLANNED)
    if uncovered:
        # 计划表漏了某个层：该层候选会被静默跳过，既抽不到也不出现在任何层的记录里。
        raise HoldoutError(f"候选落在计划表没有的层：{sorted(uncovered)}")

    selected_events: set[str] = set()
    strata: list[Stratum] = []
    for layer, planned in PLANNED.items():
        pool = by_layer.get(layer, {})
        ordered = sorted(pool, key=lambda event_id: (_draw_key(seed, event_id), event_id))
        ordered.sort(key=lambda event_id: not any(c.multi_version or c.revoked_order for c in pool[event_id]))
        target_n = planned if ratios is None else max(1, round(planned * ratios.get(layer, 1.0)))
        taken = ordered[:target_n]
        selected_events.update(taken)
        strata.append(Stratum(
            layer, target_n, len(pool), tuple(sorted(taken)), max(0, target_n - len(taken)),
            order_count=sum(len({c.order_id for c in pool[event_id]}) for event_id in pool),
            row_count=sum(len(pool[event_id]) for event_id in pool),
        ))

    # 事件级隔离：留出集触及的全部事件，其所有行都进留出集（不能留在训练侧）。
    holdout = tuple(c for c in candidates if c.event_id in selected_events)
    train = tuple(c for c in candidates if c.event_id not in selected_events)

    def sort_key(c: Candidate) -> tuple[str, ...]:
        return (c.event_id, c.order_id, c.row_id)

    holdout = tuple(sorted(holdout, key=sort_key))
    train = tuple(sorted(train, key=sort_key))
    exclusion = Exclusion(
        event_ids=tuple(sorted(selected_events)),
        order_ids=tuple(sorted({c.order_id for c in holdout})),
    )
    split_payload = {
        "content_digest": digest,
        "holdout": [c.content() for c in holdout],
        "strata": [asdict(s) for s in strata],
    }
    split_digest = hashlib.sha256(
        json.dumps(split_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return Split(
        holdout=holdout, train=train, strata=tuple(strata), seed=seed,
        content_digest=digest, split_digest=split_digest, exclusion=exclusion,
    )


def excluded_source_ids(holdout: Split) -> Exclusion:
    """归纳时必须整体排除的事件与工单（来源隔离由调用方据此执行）。"""
    return holdout.exclusion
