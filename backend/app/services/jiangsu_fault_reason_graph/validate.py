"""资产校验器。加载时检查重复 ID、悬空边、非法类型组合、条件冲突及来源缺失。

校验分两级：``blocking`` 问题让整份资产不能加载；``warning`` 只记录、不阻止加载。
已发布后被撤回的关系不是错误——保留下来以便追溯，只是不参与检索。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.services.jiangsu_fault_reason_graph.model import (
    VALID_ENDPOINTS,
    Edge,
    Graph,
    Node,
    NodeKind,
    RelationKind,
    ReviewStatus,
    SourceKind,
)


class IssueCode(StrEnum):
    DUPLICATE_NODE_ID = "duplicate_node_id"
    DUPLICATE_EDGE_ID = "duplicate_edge_id"
    DANGLING_EDGE = "dangling_edge"
    INVALID_ENDPOINT = "invalid_endpoint"          # 关系类型与两端节点类型不匹配
    CONDITION_CONFLICT = "condition_conflict"      # accompanies 与 excludes 含同一现象
    MISSING_SOURCE = "missing_source"              # 已发布的关系没有来源引用
    UNPUBLISHED_IN_PATH = "unpublished_in_path"    # 路径中有未发布或已撤回的关系
    EMPTY_NAME = "empty_name"
    UNKNOWN_PHENOMENON_IN_CONDITION = "unknown_phenomenon_in_condition"
    REVOKED_WITHOUT_REPLACEMENT = "revoked_without_replacement"  # warning：撤回后同一起终点没有替代关系
    SYNTHETIC_SOURCE = "synthetic_source"          # warning：合成来源，不得用于生产


@dataclass(frozen=True, slots=True)
class Issue:
    code: IssueCode
    message: str
    edge_id: str | None = None
    node_id: str | None = None

    @property
    def blocking(self) -> bool:
        return self.code not in _WARNING_CODES


_WARNING_CODES = frozenset({
    IssueCode.REVOKED_WITHOUT_REPLACEMENT,
    IssueCode.UNPUBLISHED_IN_PATH,
    IssueCode.SYNTHETIC_SOURCE,
})


def _has_source(edge: Edge) -> bool:
    return edge.source_ref is not None and bool(edge.source_ref.ref.strip())


def validate_graph(graph: Graph) -> list[Issue]:
    """返回全部问题。有 blocking 问题时调用方必须拒绝加载。"""
    issues: list[Issue] = []
    nodes: dict[str, Node] = {}
    for node in graph.nodes:
        if not (node.name or "").strip():
            issues.append(Issue(IssueCode.EMPTY_NAME, "节点名称为空", node_id=node.id))
        if node.id in nodes:
            issues.append(Issue(IssueCode.DUPLICATE_NODE_ID, f"节点 ID 重复：{node.id}", node_id=node.id))
            continue
        nodes[node.id] = node

    phenomena = {n.id for n in graph.nodes if n.kind == NodeKind.PHENOMENON}
    edge_ids: set[str] = set()
    for edge in graph.edges:
        if edge.id in edge_ids:
            issues.append(Issue(IssueCode.DUPLICATE_EDGE_ID, f"关系 ID 重复：{edge.id}", edge_id=edge.id))
            continue
        edge_ids.add(edge.id)

        source = nodes.get(edge.source)
        target = nodes.get(edge.target)
        if source is None or target is None:
            missing = [ref for ref, node in ((edge.source, source), (edge.target, target)) if node is None]
            issues.append(Issue(
                IssueCode.DANGLING_EDGE,
                f"关系 {edge.id} 指向不存在的节点：{'、'.join(missing)}", edge_id=edge.id,
            ))
            continue

        allowed = VALID_ENDPOINTS.get(edge.kind, frozenset())
        if (source.kind, target.kind) not in allowed:
            issues.append(Issue(
                IssueCode.INVALID_ENDPOINT,
                f"关系 {edge.id}（{edge.kind}）不允许 {source.kind} → {target.kind}",
                edge_id=edge.id,
            ))

        both = set(edge.condition.accompanies) & set(edge.condition.excludes)
        if both:
            issues.append(Issue(
                IssueCode.CONDITION_CONFLICT,
                f"关系 {edge.id} 的适用条件同时要求并排除：{'、'.join(sorted(both))}", edge_id=edge.id,
            ))
        for ref in (*edge.condition.accompanies, *edge.condition.excludes):
            if ref not in phenomena:
                issues.append(Issue(
                    IssueCode.UNKNOWN_PHENOMENON_IN_CONDITION,
                    f"关系 {edge.id} 的适用条件引用了非现象节点：{ref}", edge_id=edge.id,
                ))

        if edge.status == ReviewStatus.PUBLISHED and not _has_source(edge):
            issues.append(Issue(
                IssueCode.MISSING_SOURCE, f"已发布的关系 {edge.id} 缺少来源引用（或引用号为空）", edge_id=edge.id,
            ))
        elif edge.status in (ReviewStatus.PUBLISHED, ReviewStatus.APPROVED) and edge.source_ref.kind == SourceKind.SYNTHETIC:
            # 审核通过或已发布的关系不应来自合成数据；撤回的保留追溯，不再提示。
            issues.append(Issue(
                IssueCode.SYNTHETIC_SOURCE,
                f"关系 {edge.id} 的来源是合成数据，只可用于开发与测试，不得进入生产", edge_id=edge.id,
            ))

    # 已发布路径的完整性：从现象沿 MAY_EXPLAIN 出发，后续每一跳都必须是已发布关系。
    # 草稿或撤回关系夹在路径中间，会让检索拿到半截路径，这里显式报出来。
    published = {
        e.id for e in graph.edges
        if e.status == ReviewStatus.PUBLISHED and (e.source in nodes and e.target in nodes)
    }
    out: dict[str, list[Edge]] = {}
    for edge in graph.edges:
        if edge.source in nodes:
            out.setdefault(edge.source, []).append(edge)
    for edge in graph.edges:
        if edge.kind != RelationKind.MAY_EXPLAIN or edge.status != ReviewStatus.PUBLISHED:
            continue
        for nxt in out.get(edge.target, []):
            if nxt.id not in published and nxt.status != ReviewStatus.REVOKED:
                issues.append(Issue(
                    IssueCode.UNPUBLISHED_IN_PATH,
                    f"已发布路径 {edge.source} → {edge.target} 之后的 {nxt.id} 尚未发布（{nxt.status}）",
                    edge_id=nxt.id,
                ))

    # 撤回后同一起终点没有替代关系：提示复核，不阻止加载。
    for edge in graph.edges:
        if edge.status != ReviewStatus.REVOKED:
            continue
        has_replacement = any(
            other.status == ReviewStatus.PUBLISHED and other.source == edge.source
            and other.target == edge.target and other.kind == edge.kind and other.id != edge.id
            for other in graph.edges
        )
        if not has_replacement:
            issues.append(Issue(
                IssueCode.REVOKED_WITHOUT_REPLACEMENT,
                f"关系 {edge.id} 已撤回，且 {edge.source} → {edge.target} 没有其他已发布关系替代",
                edge_id=edge.id,
            ))
    return issues


def blocking_issues(issues: list[Issue]) -> list[Issue]:
    return [issue for issue in issues if issue.blocking]
