"""诊断指引区块的确定性渲染（方案 4.1）。

把一次检索结果渲染成送入首个模型请求的独立文本块。同一版本、同一输入渲染出同一文本。

预算按最终渲染文本的字符数计：单异常目标 350、复合事件 600、整块上限 800，含标题、限制和省略标记。
短内容不补齐。超出预算时只按**完整条目**取舍，依次降级：去掉支持条件 → 每个候选只留第一项检查
（削弱条件仍保留，到只留候选名时才去掉）→ 只留候选名 → 减少候选行数并显式计数。竞争解释优先：前
三档都保证全部候选在场，连候选名都放不下才减少行数。每一步都记下降级原因；不在句子中间截断，不丢
否定词，不丢任何一个竞争解释而不说明。必需条件未知的缺口、图谱不可用、空匹配都在文本里明示，不暗
示已排除任何故障，也不预填本案已观察到的现象。

整块上限低于「标题＋限制＋省略计数」时无法满足：不截句子、不丢省略计数，照实输出这段最小文本并
标记 ``block_cap``、``fits=False``。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.services.jiangsu_fault_reason_graph.retrieve import Guidance, Index
from app.services.jiangsu_fault_reason_graph.shadow import BUDGET

TITLE = "诊断指引｜待核假设，不能作证"
LIMITS = "只列待核解释与下一项检查，不预填本案事实；指引不是证据，不能作引用。"
OMITTED = "另有{n}项未展示，可按需查询。"
GAPS = "待定解释：{gaps}。"
UNAVAILABLE = "诊断指引｜不可用：{issues}。按本案证据继续研判。"
NO_PATH = "诊断指引｜本轮线索未匹配到已发布的诊断路径；这不表示已排除任何故障。"

DROP_SUPPORTS = "dropped_supports"      # 去掉了支持条件（削弱条件保留）
CHECK_ONLY = "check_only"               # 每个候选只留名称与第一项检查
NAMES_ONLY = "names_only"               # 只留候选名与适用限制
FEWER_LINES = "fewer_lines"             # 候选行放不下：保留若干完整行，其余显式计数
CAP = "block_cap"                       # 整块封顶：只剩标题、限制与省略计数

_STAGES = ("full", "no_supports", "check", "name")
_STAGE_DROPPED = {"full": DROP_SUPPORTS, "no_supports": CHECK_ONLY, "check": NAMES_ONLY}
_SCOPE_TEXT = {"single_factor": "单因子", "multi_factor": "多因子", "station": "全站"}


@dataclass(frozen=True, slots=True)
class Block:
    """渲染结果。``text`` 是最终文本；其余字段进派发快照供复核。"""

    text: str
    chars: int
    budget_class: str
    limit: int
    fits: bool                       # 最终文本是否在本档预算内
    degraded: tuple[str, ...]        # 依次发生过的降级；空表示完整渲染
    included_causes: tuple[str, ...]
    omitted_causes: tuple[str, ...]   # 块里没放下的候选
    gaps: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text, "chars": self.chars, "budget_class": self.budget_class, "limit": self.limit,
            "fits": self.fits, "degraded": list(self.degraded), "included_causes": list(self.included_causes),
            "omitted_causes": list(self.omitted_causes), "gaps": list(self.gaps),
        }


def budget_class_for(phenomena: int) -> str:
    return "single" if phenomena <= 1 else "compound"


def applicability_text(index: Index, explain_edge_id: str) -> str:
    """入口关系适用限制的展示文本；无条件返回空串。详细文件与查询工具复用。"""
    return _applicability(index, explain_edge_id)


def _applicability(index: Index, explain_edge_id: str) -> str:
    """适用限制：入口关系上登记的因子、型号、范围。没有条件就不写。"""
    edge = index.edge(explain_edge_id)
    cond = edge.condition if edge else None
    if cond is None:
        return ""
    parts = []
    if cond.factors:
        parts.append("、".join(cond.factors))
    if cond.device_models:
        parts.append("、".join(cond.device_models))
    if cond.scope:
        parts.append(_SCOPE_TEXT.get(cond.scope, cond.scope))
    return f"（限{'／'.join(parts)}）" if parts else ""


def _candidate_lines(index: Index, path: dict[str, Any]) -> dict[str, str]:
    """一个候选的各档文本。削弱条件保留到「只留候选名」之前：它防止把候选当成结论。"""
    name = f"{path['cause_name']}{_applicability(index, path['may_explain_edge_id'])}"
    checks = [str(item.get("text") or "") for item in path.get("checks") or []]
    supports = [str(item.get("text") or "") for item in path.get("supported_by") or []]
    weakens = [str(item.get("text") or "") for item in path.get("weakened_by") or []]

    def line(check_text: str, *, with_supports: bool) -> str:
        text = f"{name}：查{check_text}" if check_text else name
        conditions = []
        if with_supports and supports:
            conditions.append(f"{'、'.join(supports)}则支持")
        if weakens:
            conditions.append(f"{'、'.join(weakens)}则削弱")
        return f"{text}（{'；'.join(conditions)}）" if conditions else text

    return {
        "full": line("、".join(checks), with_supports=True),
        "no_supports": line("、".join(checks), with_supports=False),
        "check": line(checks[0] if checks else "", with_supports=False),
        "name": name,
    }


def _compose(lines: list[str], *, gaps: tuple[str, ...], omitted: int) -> str:
    parts = [TITLE, *(f"- {line}" for line in lines), LIMITS]
    if omitted > 0:
        parts.append(OMITTED.format(n=omitted))
    if gaps:
        parts.append(GAPS.format(gaps="、".join(gaps)))
    return "\n".join(parts)


def render_block(result: Guidance, index: Index, *, phenomena: int, budgets: dict[str, int] | None = None) -> Block:
    """检索结果 → 指引块。``phenomena`` 是本轮线索涉及的现象数，决定预算档。"""
    limits = budgets or BUDGET
    kind = budget_class_for(phenomena)
    limit = min(limits[kind], limits["block"])
    gaps = tuple(result.gaps)
    if result.status == "failed":
        text = UNAVAILABLE.format(issues="；".join(result.issues) or "原因未记录")
        return Block(text, len(text), kind, limit, len(text) <= limits["block"], (), (), (), gaps)
    paths = result.render(index)["data"]["paths"]
    if not paths:
        text = NO_PATH + (GAPS.format(gaps="、".join(gaps)) if gaps else "")
        return Block(text, len(text), kind, limit, len(text) <= limits["block"], (), (), (), gaps)

    rendered = [_candidate_lines(index, path) for path in paths]
    causes = [str(path["cause_id"]) for path in paths]
    base_omitted = len(result.omitted)
    degraded: list[str] = []

    def compose(stage: str, keep: int) -> str:
        return _compose([item[stage] for item in rendered][:keep], gaps=gaps,
                        omitted=base_omitted + len(paths) - keep)

    # 竞争解释优先：四档文本都先保证全部候选在场，连候选名都放不下才减少行数。
    outcome: tuple[str, int, str] | None = None
    for stage in _STAGES:
        text = compose(stage, len(paths))
        if len(text) <= limit:
            outcome = (text, len(paths), stage)
            break
        if stage in _STAGE_DROPPED:
            degraded.append(_STAGE_DROPPED[stage])
    if outcome is None:
        degraded.append(FEWER_LINES)
        for keep in range(len(paths) - 1, 0, -1):
            text = compose("name", keep)
            if len(text) <= limit:
                outcome = (text, keep, "name")
                break
    if outcome is None:
        # 连一行候选名都放不下：只剩标题、限制与省略计数。
        outcome = (_compose([], gaps=gaps, omitted=base_omitted + len(paths)), 0, "none")
        degraded.append(CAP)
    text, shown, used_stage = outcome
    if len(text) > limits["block"]:
        # 只在缺口明细本身超长时发生（命中预算的文本不会超过整块上限）：去掉缺口明细。
        # 标题、限制与省略计数是下限，再放不下也不截，由 fits=False 与 block_cap 标出。
        text = _compose([item["name"] for item in rendered][:shown], gaps=(),
                        omitted=base_omitted + len(paths) - shown)
        if degraded[-1:] != [CAP]:
            degraded.append(CAP)
    return Block(text, len(text), kind, limit, len(text) <= limit, tuple(degraded),
                 tuple(causes[:shown]), tuple(causes[shown:]), gaps)
