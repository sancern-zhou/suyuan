"""节点、关系与版本的数据结构。资产在磁盘上是 JSON/YAML，读入后构造成这些类型。"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class NodeKind(StrEnum):
    """节点类型。覆盖现象、因子、设备、部件、候选原因、鉴别证据、检查方法、数据影响条件。"""

    PHENOMENON = "phenomenon"          # 现象：颗粒物高值、质控不合格、断数……
    FACTOR = "factor"                  # 因子：PM10、PM2.5、SO2、NO2、O3、CO
    DEVICE = "device"                  # 设备：颗粒物分析仪、数采仪、工控机
    COMPONENT = "component"            # 部件：采样口、纸带、内置泵、切割器
    CAUSE = "cause"                    # 候选原因：采样口异物、真实环境变化、供电中断
    EVIDENCE = "evidence"              # 鉴别证据：现场发现堵塞、邻站同步变化
    CHECK = "check"                    # 检查方法：比对邻站与气象、核对采样口
    IMPACT_CONDITION = "impact_condition"  # 数据影响条件：仅提示需核查的事实，不给处置结论


class RelationKind(StrEnum):
    """关系类型。方向固定为「起点类型 → 终点类型」，由 VALID_ENDPOINTS 约束。"""

    MAY_EXPLAIN = "may_explain"            # 现象 → 候选原因
    INVOLVES = "involves"                  # 候选原因 → 部件 / 设备 / 因子
    SUPPORTED_BY = "supported_by"          # 候选原因 → 鉴别证据
    WEAKENED_BY = "weakened_by"            # 候选原因 → 鉴别证据
    CHECK = "check"                        # 候选原因 → 检查方法
    AFFECTS = "affects"                    # 候选原因 → 数据影响条件


class ReviewStatus(StrEnum):
    """关系级审核状态。只有 PUBLISHED 且未撤回的完整路径参与正式检索。"""

    DRAFT = "draft"          # 草稿：专家尚未审核
    APPROVED = "approved"    # 审核通过但尚未发布到某个版本
    PUBLISHED = "published"  # 已审核发布，可参与检索
    REVOKED = "revoked"      # 发布后被撤回，来源失效；不再参与检索，保留以便追溯


# 每种关系允许的（起点类型，终点类型）组合。校验器据此拒绝非法类型组合；
# 检索器据此只沿允许的方向展开，缺失观测不能沿反向关系推断事实。
VALID_ENDPOINTS: dict[RelationKind, frozenset[tuple[NodeKind, NodeKind]]] = {
    RelationKind.MAY_EXPLAIN: frozenset({(NodeKind.PHENOMENON, NodeKind.CAUSE)}),
    RelationKind.INVOLVES: frozenset({
        (NodeKind.CAUSE, NodeKind.COMPONENT),
        (NodeKind.CAUSE, NodeKind.DEVICE),
        (NodeKind.CAUSE, NodeKind.FACTOR),
    }),
    RelationKind.SUPPORTED_BY: frozenset({(NodeKind.CAUSE, NodeKind.EVIDENCE)}),
    RelationKind.WEAKENED_BY: frozenset({(NodeKind.CAUSE, NodeKind.EVIDENCE)}),
    RelationKind.CHECK: frozenset({
        (NodeKind.CAUSE, NodeKind.CHECK),
        (NodeKind.PHENOMENON, NodeKind.CHECK),
    }),
    RelationKind.AFFECTS: frozenset({(NodeKind.CAUSE, NodeKind.IMPACT_CONDITION)}),
}


@dataclass(frozen=True, slots=True)
class Node:
    """稳定 ID、类型、名称、定义。ID 在一个版本内唯一且不可变。"""

    id: str
    kind: NodeKind
    name: str
    definition: str = ""
    # 适用限定：因子 / 仪器原理或型号。缺省表示不限。
    factor: str | None = None
    device_model: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "kind": str(self.kind), "name": self.name}
        if self.definition:
            data["definition"] = self.definition
        if self.factor:
            data["factor"] = self.factor
        if self.device_model:
            data["device_model"] = self.device_model
        return data


@dataclass(frozen=True, slots=True)
class Condition:
    """关系的适用条件。全部字段为空表示通用路径。

    条件是三态的（见 retrieve.match）：已知冲突 → 关系不适用；必需条件未知 → 关系**不命中**，
    只记录缺口；已知且命中 → 适用。无条件的通用关系在任何输入下都适用。条件不参与排序打分，
    只影响是否适用与具体程度。

    ``factors`` 是可接受因子的集合（如颗粒物知识同时适用于 PM10 与 PM2.5）。因子之间没有
    隐含的层级关系：PM10 专属的知识必须显式写 ``["PM10"]``，不能只写一个类别名让调用方去猜。
    """

    factors: tuple[str, ...] = ()           # 可接受因子；空表示不限
    device_models: tuple[str, ...] = ()     # 可接受仪器原理或型号；空表示不限
    scope: str | None = None                # 异常范围：single_factor / multi_factor / station
    accompanies: tuple[str, ...] = ()        # 伴随线索的规范现象 ID
    excludes: tuple[str, ...] = ()          # 已知冲突的线索 ID

    @property
    def specificity(self) -> int:
        """具体程度：限定的维度越多越具体。只用于「先具体后通用」的稳定排序。"""
        return sum(1 for value in (self.factors, self.device_models, self.scope) if value) + len(self.accompanies)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.factors:
            data["factors"] = list(self.factors)
        if self.device_models:
            data["device_models"] = list(self.device_models)
        if self.scope:
            data["scope"] = self.scope
        if self.accompanies:
            data["accompanies"] = list(self.accompanies)
        if self.excludes:
            data["excludes"] = list(self.excludes)
        return data


class SourceKind(StrEnum):
    """来源类型。厂家资料、专家撰写与工单归纳分别追溯；合成数据只用于开发与测试。"""

    MANUFACTURER_MANUAL = "manufacturer_manual"  # 厂家手册，引用文档版本和页码
    EXPERT_AUTHORED = "expert_authored"   # 专家撰写，带审核记录号
    WORK_ORDER_BATCH = "work_order_batch"  # 从工单批次归纳，经专家审核发布
    SYNTHETIC = "synthetic"                # 合成样例，禁止进入生产


class ReleaseStatus(StrEnum):
    """版本级发布状态。与关系级 ReviewStatus 独立：关系发布不等于版本发布。"""

    DRAFT = "draft"          # 编辑中，不能用于生产
    PUBLISHED = "published"  # 已审核发布，可用于生产
    RETIRED = "retired"      # 已下线，被新版本替代；历史快照仍可引用


@dataclass(frozen=True, slots=True)
class SourceRef:
    """来源引用。原始记录留在 data registry，这里只放可追溯的键，不放工单原文。"""

    kind: SourceKind
    ref: str                  # 批次号或审核记录号
    cutoff: str               # 来源截止时间（ISO 日期）

    def __post_init__(self) -> None:
        # 调用方可能直接传字符串；在这里统一成枚举，未知取值当场报错，
        # 不让「既不是专家撰写也不是工单批次」的来源混过生产闸门。
        object.__setattr__(self, "kind", SourceKind(self.kind))

    def to_dict(self) -> dict[str, Any]:
        return {"kind": str(self.kind), "ref": self.ref, "cutoff": self.cutoff}


@dataclass(frozen=True, slots=True)
class Edge:
    """关系：稳定 ID、起点、类型、终点、适用条件、来源引用、审核状态。方向显式保存。"""

    id: str
    source: str
    kind: RelationKind
    target: str
    condition: Condition = field(default_factory=Condition)
    source_ref: SourceRef | None = None
    status: ReviewStatus = ReviewStatus.DRAFT
    note: str = ""

    @property
    def published(self) -> bool:
        return self.status == ReviewStatus.PUBLISHED

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id, "source": self.source, "kind": str(self.kind), "target": self.target,
            "status": str(self.status),
        }
        data.update(self.condition.to_dict())
        if self.source_ref:
            data["source_ref"] = self.source_ref.to_dict()
        if self.note:
            data["note"] = self.note
        return data


@dataclass(frozen=True, slots=True)
class GraphVersion:
    """不可变版本：版本号、发布状态、内容摘要、发布时间、来源截止时间、审核记录。"""

    version: str
    release_status: ReleaseStatus = ReleaseStatus.DRAFT
    content_digest: str = ""
    published_at: str = ""
    source_cutoff: str = ""
    review_ref: str = ""
    supersedes: str | None = None

    @property
    def released(self) -> bool:
        return self.release_status == ReleaseStatus.PUBLISHED

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version, "release_status": str(self.release_status),
            "content_digest": self.content_digest,
            "published_at": self.published_at, "source_cutoff": self.source_cutoff,
            "review_ref": self.review_ref, "supersedes": self.supersedes,
        }


@dataclass(frozen=True, slots=True)
class Graph:
    """一个版本的完整图谱：节点表 + 关系表 + 版本信息。"""

    version: GraphVersion
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]

    def content_digest(self) -> str:
        """对规范化后的内容算摘要；节点与关系的书写顺序不影响摘要。"""
        payload = {
            "nodes": [n.to_dict() for n in sorted(self.nodes, key=lambda n: n.id)],
            "edges": [e.to_dict() for e in sorted(self.edges, key=lambda e: e.id)],
        }
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version.to_dict(),
            "nodes": [n.to_dict() for n in self.nodes],
            "edges": [e.to_dict() for e in self.edges],
        }


def node_from_dict(data: dict[str, Any]) -> Node:
    return Node(
        id=str(data["id"]), kind=NodeKind(data["kind"]), name=str(data["name"]),
        definition=str(data.get("definition") or ""),
        factor=data.get("factor"), device_model=data.get("device_model"),
    )


def edge_from_dict(data: dict[str, Any]) -> Edge:
    ref = data.get("source_ref")
    factors = data.get("factors")
    if factors is None and data.get("factor"):
        # 兼容单数写法；调用方按规范写成列表。
        factors = [data["factor"]]
    models = data.get("device_models")
    if models is None and data.get("device_model"):
        models = [data["device_model"]]
    return Edge(
        id=str(data["id"]), source=str(data["source"]), kind=RelationKind(data["kind"]),
        target=str(data["target"]),
        condition=Condition(
            factors=tuple(factors or ()), device_models=tuple(models or ()), scope=data.get("scope"),
            accompanies=tuple(data.get("accompanies") or ()), excludes=tuple(data.get("excludes") or ()),
        ),
        source_ref=SourceRef(kind=ref["kind"], ref=str(ref["ref"]), cutoff=str(ref["cutoff"])) if ref else None,
        status=ReviewStatus(data.get("status") or ReviewStatus.DRAFT),
        note=str(data.get("note") or ""),
    )


def graph_from_dict(data: dict[str, Any]) -> Graph:
    version = data.get("version") or {}
    digest = str(version.get("content_digest") or "")
    graph = Graph(
        version=GraphVersion(
            version=str(version.get("version") or ""),
            release_status=ReleaseStatus(version.get("release_status") or ReleaseStatus.DRAFT),
            content_digest="",
            published_at=str(version.get("published_at") or ""),
            source_cutoff=str(version.get("source_cutoff") or ""),
            review_ref=str(version.get("review_ref") or ""),
            supersedes=version.get("supersedes"),
        ),
        nodes=tuple(node_from_dict(n) for n in data.get("nodes") or ()),
        edges=tuple(edge_from_dict(e) for e in data.get("edges") or ()),
    )
    computed = graph.content_digest()
    if digest and digest != computed:
        raise ValueError(f"content_digest mismatch: declared {digest[:12]}… computed {computed[:12]}…")
    from dataclasses import replace

    return replace(graph, version=replace(graph.version, content_digest=computed))


def graph_to_dict(graph: Graph) -> dict[str, Any]:
    """导出为可序列化字典。

    草稿版本把当前计算出的内容摘要写回；已发布或已下线的版本保留声明的摘要不动——
    版本一旦发布，内容摘要就是它的身份，导出不能悄悄改写它，也不能没有它。
    """
    from dataclasses import replace

    if graph.version.release_status == ReleaseStatus.DRAFT:
        graph = replace(graph, version=replace(graph.version, content_digest=graph.content_digest()))
    elif graph.version.content_digest != graph.content_digest():
        raise ValueError("已发布版本的内容与声明的 content_digest 不一致（或未声明）")
    return graph.to_dict()
