"""确定性检索。派发摘要与主动查询共用同一个只读函数。

检索只做三件事：按现象找候选原因边，核对适用条件，沿允许的关系展开到鉴别条件与检查方法。
同一版本、同一组规范化输入，返回的路径与顺序完全相同。工单频率、站点历史、模型置信度
不进入任何环节。本模块不持有可变全局状态，``Index`` 由调用方持有并传入。

适用条件是三态的（见 :class:`Verdict`）：已知冲突排除；必需条件未知时关系**不命中**，
只记录缺口；只有已知且命中的关系才适用。无条件的通用关系在任何输入下都适用。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from app.services.jiangsu_fault_reason_graph.model import (
    Edge,
    Graph,
    Node,
    NodeKind,
    ReleaseStatus,
    RelationKind,
    ReviewStatus,
    SourceKind,
)
from app.services.jiangsu_fault_reason_graph.validate import Issue, blocking_issues, validate_graph

_TAIL_KINDS = (RelationKind.CHECK, RelationKind.SUPPORTED_BY, RelationKind.WEAKENED_BY)


class Verdict(StrEnum):
    """适用条件的核对结果。"""

    APPLY = "apply"        # 已知且命中，或无条件
    REJECT = "reject"      # 已知冲突
    UNKNOWN = "unknown"    # 必需条件未知：不命中，只记缺口


@dataclass(frozen=True, slots=True)
class ClueGroup:
    """一个线索组：调用方按对象、范围、时间分组后，把已登记的结构化字段填进来。

    ``phenomena`` 是规范现象 ID（由平台枚举映射而来，保留原线索引用 ``refs``）。
    ``factor`` / ``device_model`` / ``scope`` 缺省表示未知。``accompanies`` / ``conflicts``
    是同时出现的其他现象 ID 与已知冲突的现象 ID。全部字段都来自已登记的结构化字段，
    不从告警正文按关键词猜。
    """

    phenomena: tuple[str, ...]
    refs: tuple[str, ...] = ()
    factor: str | None = None
    device_model: str | None = None
    scope: str | None = None
    accompanies: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "phenomena": list(self.phenomena), "refs": list(self.refs),
            "factor": self.factor, "device_model": self.device_model, "scope": self.scope,
            "accompanies": list(self.accompanies), "conflicts": list(self.conflicts),
        }

    @property
    def subject(self) -> dict[str, str | None]:
        """适用对象：这组线索已知的因子、型号与范围。"""
        return {"factor": self.factor, "device_model": self.device_model, "scope": self.scope}


@dataclass(frozen=True, slots=True)
class Path:
    """一条展开后的路径：线索组 → 现象 → 候选原因 → 鉴别条件与检查方法。

    路径的身份是 ``(group_refs, phenomenon_id, explain_edge_id, tail_edge_ids)``：同一原因
    从不同线索命中、或挂有不同的检查关系，是不同的路径，都要保留；完全相同的路径才合并。
    """

    phenomenon_id: str
    cause_id: str
    explain_edge_id: str
    specificity: int
    tail: tuple[Edge, ...]              # 候选原因上已命中的关系（已按三态过滤）
    group_refs: tuple[str, ...] = ()    # 命中这组路径的原线索引用
    subject: dict[str, str | None] | None = None   # 适用对象（因子 / 型号 / 范围）

    @property
    def sort_key(self) -> tuple[int, str, str]:
        """先按适用条件具体程度（具体在前），再按稳定 ID。同一条件下无先后之分。"""
        return (-self.specificity, self.explain_edge_id, self.cause_id)

    @property
    def tail_by_kind(self) -> dict[RelationKind, list[Edge]]:
        result: dict[RelationKind, list[Edge]] = {}
        for edge in self.tail:
            result.setdefault(edge.kind, []).append(edge)
        return result

    @property
    def edge_ids(self) -> tuple[str, ...]:
        return (self.explain_edge_id, *(e.id for e in self.tail))

    @property
    def identity(self) -> tuple[tuple[str, ...], str, str, tuple[str, ...]]:
        """去重用的身份：原线索 + 现象 + 入口边 + 下游关系集合。"""
        return (self.group_refs, self.phenomenon_id, self.explain_edge_id, tuple(sorted(e.id for e in self.tail)))

    @property
    def label(self) -> str:
        """给摘要和省略项用的稳定标签：原线索 → 原因。"""
        src = "/".join(self.group_refs) if self.group_refs else self.phenomenon_id
        return f"{src}→{self.cause_id}"


@dataclass(frozen=True, slots=True)
class Guidance:
    """一次检索的结果。``status`` 遵循查询规范；``render`` 输出五个核心字段。"""

    status: str                      # success / empty / partial / failed
    success: bool
    paths: tuple[Path, ...] = ()
    groups: tuple[dict[str, Any], ...] = ()
    omitted: tuple[str, ...] = ()    # 被省略的路径标签（显式标记，禁止只留单一结论）
    gaps: tuple[str, ...] = ()       # 必需条件未知的缺口
    version: str = ""
    content_digest: str = ""
    issues: tuple[str, ...] = ()     # 图谱不可用等原因

    def render(self, index: Index) -> dict[str, Any]:
        """按查询规范输出。``summary`` 是模型可见的稳定文本。"""
        name = index.name_of
        data_paths = []
        for path in self.paths:
            by_kind = path.tail_by_kind

            def names(kind: RelationKind) -> list[dict[str, Any]]:
                return [{"edge_id": e.id, "text": name(e.target)} for e in by_kind.get(kind, ())]

            data_paths.append({
                "group_refs": list(path.group_refs),
                "subject": dict(path.subject or {}),
                "phenomenon_id": path.phenomenon_id,
                "phenomenon_name": name(path.phenomenon_id),
                "cause_id": path.cause_id,
                "cause_name": name(path.cause_id),
                "definition": index.definition_of(path.cause_id),
                "may_explain_edge_id": path.explain_edge_id,
                "specificity": path.specificity,
                "supported_by": names(RelationKind.SUPPORTED_BY),
                "weakened_by": names(RelationKind.WEAKENED_BY),
                "checks": names(RelationKind.CHECK),
                "involves": names(RelationKind.INVOLVES),
                "affects": names(RelationKind.AFFECTS),
            })
        hit_edges = sorted({eid for p in self.paths for eid in p.edge_ids})
        return {
            "status": self.status,
            "success": self.success,
            "data": {"paths": data_paths, "groups": list(self.groups)},
            "metadata": {
                "tool_name": "jiangsu_fault_reason_graph",
                "omitted": list(self.omitted),
                "gaps": list(self.gaps),
                "version": self.version,
                "content_digest": self.content_digest,
                "hit_edge_ids": hit_edges,
                "path_count": len(self.paths),
            },
            "summary": self.summary(index),
        }

    def summary(self, index: Index, *, check_chars: int = 40) -> str:
        """给摘要渲染用的稳定文本。只列候选名称与下一项检查，不写处置结论。"""
        if self.status == "failed":
            return "诊断图谱不可用，按本案证据继续研判：" + "；".join(self.issues)
        if self.status == "empty":
            return "本轮线索未匹配到已发布的诊断路径，按本案证据继续研判；这不表示已排除任何故障。"
        parts = []
        for path in self.paths:
            checks = [index.name_of(e.target) for e in path.tail_by_kind.get(RelationKind.CHECK, ())]
            check_text = next((c for c in checks if len(c) <= check_chars), "")
            parts.append(f"{index.name_of(path.cause_id)}：{check_text}" if check_text else index.name_of(path.cause_id))
        text = "待核假设，不能作证：" + "；".join(parts) + "。"
        if self.omitted:
            text += f"另有 {len(self.omitted)} 项未展示，可按需查询。"
        if self.gaps:
            text += "缺口：" + "、".join(self.gaps) + "。"
        return text


class Purpose(StrEnum):
    """索引用途。生产用途有额外的来源与版本门槛，防止合成样例或未发布版本进入线上检索。"""

    TEST = "test"              # 开发与测试：只做结构校验
    PRODUCTION = "production"  # 生产：另要求版本已发布、来源非合成、版本带审核记录


class IndexReleaseError(ValueError):
    """图谱不满足生产用途的来源或版本要求。"""


class Index:
    """加载后的索引：只收录已发布且未撤回、且位于完整路径上的关系。"""

    def __init__(self, graph: Graph, *, purpose: Purpose = Purpose.TEST) -> None:
        issues = validate_graph(graph)
        problems = blocking_issues(issues)
        if problems:
            raise ValueError("图谱资产未通过校验：" + "；".join(p.message for p in problems))
        if purpose == Purpose.PRODUCTION:
            _enforce_release(graph)
        self.purpose = purpose
        # 非阻断问题（如合成来源、路径中夹着草稿）原样留给调用方，供影子运行记录日志。
        self.warnings: tuple[Issue, ...] = tuple(i for i in issues if not i.blocking)
        self.nodes: dict[str, Node] = {n.id: n for n in graph.nodes}
        self.version = graph.version.version
        self.content_digest = graph.version.content_digest or graph.content_digest()

        published = {e.id for e in graph.edges if e.status == ReviewStatus.PUBLISHED}
        by_source: dict[str, list[Edge]] = {}
        for edge in graph.edges:
            if edge.id in published:
                by_source.setdefault(edge.source, []).append(edge)

        self.edges: dict[str, Edge] = {e.id: e for e in graph.edges if e.id in published}
        self.explain: dict[str, list[Edge]] = {}
        self.tail: dict[str, list[Edge]] = {}
        for edge in graph.edges:
            if edge.kind != RelationKind.MAY_EXPLAIN or edge.id not in published:
                continue
            tail = by_source.get(edge.target, [])
            # 路径完整性：候选原因至少要有一条鉴别条件或检查方法，否则模型只拿到一个名字。
            if not any(e.kind in _TAIL_KINDS for e in tail):
                continue
            self.explain.setdefault(edge.source, []).append(edge)
            self.tail.setdefault(edge.target, []).extend(tail)
        for edges in self.explain.values():
            edges.sort(key=lambda e: (-e.condition.specificity, e.id))
        for edges in self.tail.values():
            edges.sort(key=lambda e: (-e.condition.specificity, e.id))

    def name_of(self, node_id: str) -> str:
        return self.nodes[node_id].name if node_id in self.nodes else node_id

    def definition_of(self, node_id: str) -> str:
        return self.nodes[node_id].definition if node_id in self.nodes else ""

    def edge(self, edge_id: str) -> Edge | None:
        return self.edges.get(edge_id)

    def phenomena(self) -> tuple[str, ...]:
        return tuple(sorted(n.id for n in self.nodes.values() if n.kind == NodeKind.PHENOMENON))


def _enforce_release(graph: Graph) -> None:
    """生产用途门槛。违反任一条即拒绝建索引，并把原因说全。"""
    reasons: list[str] = []
    version = graph.version
    if version.release_status != ReleaseStatus.PUBLISHED:
        reasons.append(f"版本 {version.version!r} 未发布（{version.release_status}）")
    if not version.review_ref:
        reasons.append("版本缺少审核记录号 review_ref")
    if not version.content_digest:
        reasons.append("版本缺少内容摘要 content_digest")
    elif version.content_digest != graph.content_digest():
        reasons.append("版本内容与声明的 content_digest 不一致")
    synthetic = sorted(e.id for e in graph.edges if e.source_ref and e.source_ref.kind == SourceKind.SYNTHETIC)
    if synthetic:
        reasons.append(f"含 {len(synthetic)} 条合成来源的关系，例如 {synthetic[:3]}")
    if any(e.source_ref and e.source_ref.kind == SourceKind.MANUFACTURER_MANUAL for e in graph.edges):
        from .flow_pilot import RELEASE_DIGEST, VERSION
        if not (version.version == VERSION and version.content_digest == RELEASE_DIGEST
                and version.published_at.strip() and version.review_ref.strip()):
            reasons.append("厂家手册仅供离线审核，正式使用须匹配已审核的流量试点版本")
    if reasons:
        raise IndexReleaseError("图谱不满足生产用途：" + "；".join(reasons))


def build_index(graph: Graph, *, purpose: Purpose = Purpose.TEST) -> Index:
    return Index(graph, purpose=purpose)


def match(edge: Edge, group: ClueGroup) -> tuple[Verdict, tuple[str, ...]]:
    """核对适用条件。返回（判定, 未知的必需条件名）。

    入口边和下游关系都走这一个函数：
    - 已知冲突 → REJECT；
    - 必需条件未知 → UNKNOWN，附缺口名。调用方对入口边和下游关系统一按「不命中」处理，
      只有通用（无条件）关系在输入不全时仍然适用；
    - 已知且命中，或无条件 → APPLY。

    伴随线索是「同时出现」的正面条件：线索组里没有 → REJECT。``ClueGroup`` 只收已登记的结构化
    字段，表达不了「是否出现未知」；调用方构造线索组时须保证未列入的伴随线索确实是本轮未观察到。
    """
    cond = edge.condition
    gaps: list[str] = []
    for label, accepted, known in (
        ("因子", cond.factors, group.factor), ("型号", cond.device_models, group.device_model),
    ):
        if not accepted:
            continue
        if known is None:
            gaps.append(label)
        elif known not in accepted:
            return Verdict.REJECT, ()
    if cond.scope:
        if group.scope is None:
            gaps.append("范围")
        elif group.scope != cond.scope:
            return Verdict.REJECT, ()
    if gaps:
        return Verdict.UNKNOWN, tuple(gaps)
    if cond.accompanies:
        present = set(group.phenomena) | set(group.accompanies)
        if not all(a in present for a in cond.accompanies):
            return Verdict.REJECT, ()
    if cond.excludes:
        present = set(group.phenomena) | set(group.accompanies) | set(group.conflicts)
        if any(x in present for x in cond.excludes):
            return Verdict.REJECT, ()
    return Verdict.APPLY, ()


def _tail_for(cause_id: str, group: ClueGroup, index: Index) -> tuple[list[Edge], list[str]]:
    """下游关系统一按三态过滤。返回（命中的关系, 缺口文字）。"""
    tail: list[Edge] = []
    gaps: list[str] = []
    for edge in index.tail.get(cause_id, ()):
        verdict, missing = match(edge, group)
        if verdict == Verdict.APPLY:
            tail.append(edge)
        elif verdict == Verdict.UNKNOWN:
            gaps.append(f"{index.name_of(edge.target)} 需要已知{'/'.join(missing)}")
    return tail, gaps


def retrieve_guidance(index: Index, groups: tuple[ClueGroup, ...], *, max_paths: int = 6) -> Guidance:
    """对每个线索组检索路径，再按线索组轮流合并。

    ``max_paths`` 是整个指引区块的路径上限。超出时按线索组轮流取，被省略的路径显式列出。
    结果与 ``groups`` 的书写顺序无关：合并前按路径身份排序。
    """
    per_group: list[tuple[ClueGroup, list[Path], list[str]]] = []
    for group in groups:
        paths: list[Path] = []
        gaps: list[str] = []
        seen: set[tuple] = set()
        for phen in group.phenomena:
            node = index.nodes.get(phen)
            if node is None or node.kind != NodeKind.PHENOMENON:
                gaps.append(f"现象 {phen} 未登记")
                continue
            for edge in index.explain.get(phen, ()):
                verdict, missing = match(edge, group)
                if verdict == Verdict.REJECT:
                    continue
                if verdict == Verdict.UNKNOWN:
                    # 必需条件未知：专属关系不命中，只记缺口；通用关系照常适用。
                    gaps.append(f"{index.name_of(edge.target)} 需要已知{'/'.join(missing)}")
                    continue
                tail, tail_gaps = _tail_for(edge.target, group, index)
                if not any(e.kind in _TAIL_KINDS for e in tail):
                    # 入口边适用，但下游鉴别条件全部因条件未知而不命中：这条路径不完整，不展示。
                    gaps.extend(tail_gaps or [f"{index.name_of(edge.target)} 没有适用的鉴别条件"])
                    continue
                gaps.extend(tail_gaps)
                path = Path(
                    phenomenon_id=phen, cause_id=edge.target, explain_edge_id=edge.id,
                    specificity=edge.condition.specificity, tail=tuple(tail),
                    group_refs=tuple(sorted(set(group.refs))), subject=group.subject,
                )
                if path.identity in seen:
                    continue
                seen.add(path.identity)
                paths.append(path)
        if not paths:
            gaps.append("无已发布的适用路径")
        paths.sort(key=lambda p: p.sort_key)
        per_group.append((group, paths, gaps))

    # 轮流取的次序由线索组内容决定，而不是书写顺序：否则 max_paths 不是组数的整数倍时，
    # 最后一轮多出的名额会落到「写在前面」的组，截断结果就随输入顺序变化。
    per_group.sort(key=lambda item: _group_sort_key(item[0]))

    # 合并：先按路径身份去重，再按线索组轮流取。与 groups 的书写顺序无关。
    merged: list[Path] = []
    omitted: list[str] = []
    seen: set[tuple] = set()
    cursors = [0] * len(per_group)
    while len(merged) < max_paths:
        progressed = False
        for gi, (_, paths, _) in enumerate(per_group):
            while cursors[gi] < len(paths) and paths[cursors[gi]].identity in seen:
                cursors[gi] += 1
            if cursors[gi] >= len(paths):
                continue
            progressed = True
            path = paths[cursors[gi]]
            cursors[gi] += 1
            if len(merged) >= max_paths:
                if path.label not in omitted:
                    omitted.append(path.label)
                continue
            seen.add(path.identity)
            merged.append(path)
        if not progressed:
            break
    for gi, (_, paths, _) in enumerate(per_group):
        for path in paths[cursors[gi]:]:
            if path.identity not in seen and path.label not in omitted:
                omitted.append(path.label)
    # 组内已排序、组间按书写顺序轮流；最后统一按稳定键排序，消除 groups 书写顺序的影响。
    merged.sort(key=lambda p: (p.sort_key, p.group_refs))

    all_gaps = list(dict.fromkeys(g for _, _, gaps in per_group for g in gaps))
    all_gaps.sort()
    if not merged:
        status = "empty"
    elif omitted or all_gaps:
        status = "partial"
    else:
        status = "success"
    groups_sorted = tuple(sorted((g.to_dict() for g, _, _ in per_group), key=_dict_group_sort_key))
    return Guidance(
        status=status, success=True, paths=tuple(merged),
        groups=groups_sorted,
        omitted=tuple(sorted(omitted)), gaps=tuple(all_gaps),
        version=index.version, content_digest=index.content_digest,
    )


def _group_sort_key(group: ClueGroup) -> tuple:
    """线索组的内容键：原线索、现象、适用对象。只用于让处理次序与书写顺序无关。"""
    return (
        tuple(sorted(set(group.refs))), tuple(sorted(group.phenomena)),
        group.factor or "", group.device_model or "", group.scope or "",
    )


def _dict_group_sort_key(data: dict[str, Any]) -> tuple:
    return (tuple(data["refs"]), tuple(data["phenomena"]), data["factor"] or "",
            data["device_model"] or "", data["scope"] or "")


def failed(*issues: str) -> Guidance:
    """图谱不可用时的结果。调用方继续现有证据研判，不把失败解释为排除故障。"""
    return Guidance(status="failed", success=False, issues=tuple(issues))
