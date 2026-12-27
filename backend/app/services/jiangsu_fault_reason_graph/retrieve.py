"""确定性检索。派发摘要与主动查询共用同一个只读函数。

检索只做三件事：按现象找候选原因边，核对适用条件，沿允许的关系展开到鉴别条件与检查方法。
同一版本、同一组规范化输入，返回的路径与顺序完全相同。工单频率、站点历史、模型置信度
不进入任何环节。本模块不持有可变全局状态，``Index`` 由调用方持有并传入。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.services.jiangsu_fault_reason_graph.model import (
    Edge,
    Graph,
    Node,
    NodeKind,
    RelationKind,
    ReviewStatus,
)
from app.services.jiangsu_fault_reason_graph.validate import blocking_issues, validate_graph

_TAIL_KINDS = (RelationKind.CHECK, RelationKind.SUPPORTED_BY, RelationKind.WEAKENED_BY)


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


@dataclass(frozen=True, slots=True)
class Path:
    """一条展开后的路径：现象 → 候选原因 → 鉴别条件与检查方法。"""

    phenomenon_id: str
    cause_id: str
    explain_edge_id: str
    specificity: int
    tail: tuple[Edge, ...]          # 候选原因上挂的全部已发布关系（已按条件过滤）

    @property
    def sort_key(self) -> tuple[int, str]:
        """先按适用条件具体程度（具体在前），再按稳定 ID。同一条件下无先后之分。"""
        return (-self.specificity, self.cause_id)

    @property
    def tail_by_kind(self) -> dict[RelationKind, tuple[Edge, ...]]:
        result: dict[RelationKind, list[Edge]] = {}
        for edge in self.tail:
            result.setdefault(edge.kind, []).append(edge)
        return {kind: tuple(edges) for kind, edges in result.items()}

    @property
    def edge_ids(self) -> tuple[str, ...]:
        return (self.explain_edge_id, *(e.id for e in self.tail))


@dataclass(frozen=True, slots=True)
class Guidance:
    """一次检索的结果。``status`` 遵循查询规范；``to_dict`` 输出五个核心字段。"""

    status: str                      # success / empty / partial / failed
    success: bool
    paths: tuple[Path, ...] = ()
    groups: tuple[dict[str, Any], ...] = ()
    omitted: tuple[str, ...] = ()    # 被省略的候选原因 ID（显式标记，禁止只留单一结论）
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


class Index:
    """加载后的索引：只收录已发布且未撤回、且位于完整路径上的关系。"""

    def __init__(self, graph: Graph) -> None:
        problems = blocking_issues(validate_graph(graph))
        if problems:
            raise ValueError("图谱资产未通过校验：" + "；".join(p.message for p in problems))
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
        # 候选原因上没有 MAY_EXPLAIN 入口的检查方法不构成路径，不收录。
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


def build_index(graph: Graph) -> Index:
    return Index(graph)


def match(edge: Edge, group: ClueGroup) -> tuple[bool, tuple[str, ...]]:
    """核对适用条件。返回（是否适用, 未知的必需条件名）。

    已知冲突 → 不适用；已知则必须命中可接受集合；未知 → 仍可作为通用路径出现，但返回缺口名。
    伴随线索不在本轮视为已知不适用（它是「同时出现」的正面条件，不是需要补查的缺口）。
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
            return False, ()
    if cond.scope:
        if group.scope is None:
            gaps.append("范围")
        elif group.scope != cond.scope:
            return False, ()
    if cond.accompanies:
        # 伴随线索是「同时出现」的正面条件：本轮已知没有 → 不适用。
        present = set(group.phenomena) | set(group.accompanies)
        if not all(a in present for a in cond.accompanies):
            return False, ()
    if cond.excludes:
        # 排除条件：被排除的现象在本轮以任何形式出现（主现象、伴随、已知冲突）→ 不适用。
        present = set(group.phenomena) | set(group.accompanies) | set(group.conflicts)
        if any(x in present for x in cond.excludes):
            return False, ()
    return True, tuple(gaps)


def retrieve_guidance(index: Index, groups: tuple[ClueGroup, ...], *, max_paths: int = 6) -> Guidance:
    """对每个线索组检索路径，再按线索组轮流合并。

    ``max_paths`` 是整个指引区块的路径上限。超出时按线索组轮流取，被省略的候选原因显式列出。
    """
    per_group: list[tuple[ClueGroup, list[Path], list[str]]] = []
    for group in groups:
        paths: list[Path] = []
        gaps: list[str] = []
        seen_causes: set[str] = set()
        for phen in group.phenomena:
            node = index.nodes.get(phen)
            if node is None or node.kind != NodeKind.PHENOMENON:
                gaps.append(f"现象 {phen} 未登记")
                continue
            for edge in index.explain.get(phen, ()):
                ok, missing = match(edge, group)
                if not ok or edge.target in seen_causes:
                    continue
                tail = [e for e in index.tail.get(edge.target, ()) if match(e, group)[0]]
                if not any(e.kind in _TAIL_KINDS for e in tail):
                    continue
                seen_causes.add(edge.target)
                for label in missing:
                    gaps.append(f"{index.name_of(edge.target)} 需要已知{label}")
                paths.append(Path(
                    phenomenon_id=phen, cause_id=edge.target, explain_edge_id=edge.id,
                    specificity=edge.condition.specificity, tail=tuple(tail),
                ))
        if not paths:
            gaps.append("无已发布的适用路径")
        paths.sort(key=lambda p: p.sort_key)
        per_group.append((group, paths, gaps))

    merged: list[Path] = []
    omitted: list[str] = []
    seen: set[str] = set()
    cursors = [0] * len(per_group)
    # 按线索组轮流取路径：每一轮从每个组各取一条，保留竞争解释，不让某个组独占。
    while len(merged) < max_paths:
        progressed = False
        for gi, (_, paths, _) in enumerate(per_group):
            while cursors[gi] < len(paths) and paths[cursors[gi]].cause_id in seen:
                cursors[gi] += 1
            if cursors[gi] >= len(paths):
                continue
            progressed = True
            path = paths[cursors[gi]]
            cursors[gi] += 1
            if len(merged) >= max_paths:
                if path.cause_id not in omitted:
                    omitted.append(path.cause_id)
                continue
            seen.add(path.cause_id)
            merged.append(path)
        if not progressed:
            break
    for gi, (_, paths, _) in enumerate(per_group):
        for path in paths[cursors[gi]:]:
            if path.cause_id not in seen and path.cause_id not in omitted:
                omitted.append(path.cause_id)

    all_gaps = list(dict.fromkeys(g for _, _, gaps in per_group for g in gaps))
    if not merged:
        status = "empty"
    elif omitted or all_gaps:
        status = "partial"
    else:
        status = "success"
    return Guidance(
        status=status, success=True, paths=tuple(merged),
        groups=tuple(group.to_dict() for group, _, _ in per_group),
        omitted=tuple(omitted), gaps=tuple(all_gaps),
        version=index.version, content_digest=index.content_digest,
    )


def failed(*issues: str) -> Guidance:
    """图谱不可用时的结果。调用方继续现有证据研判，不把失败解释为排除故障。"""
    return Guidance(status="failed", success=False, issues=tuple(issues))
