"""江苏智能事件故障诊断知识图谱。

阶段 A：离线资产、校验与确定性检索。回答「还应考虑哪些解释，查什么能区分它们」。
同一版本、同一组规范化输入返回相同的关系路径；工单频率、站点历史次数和模型置信度
不参与排序、裁剪或概率估计。资产由调用方读入后交给 :func:`build_index`，检索只依赖内存索引。

阶段 B：影子预检索。派发前按已登记字段分组并检索一次，只记录、不注入：结果写进派发快照的
独立块和影子目录，不进 TaskEvent 的 payload 与属性；由 ``fault_reason_graph_shadow_enabled``
开关控制，默认关闭。见 :mod:`.shadow`。

子模块 ``validate`` / ``retrieve`` / ``model`` 与导出函数不同名，``from pkg import validate``
拿到的是模块，``validate_graph`` / ``retrieve_guidance`` 才是函数。

生产用途的索引必须显式传 ``purpose=Purpose.PRODUCTION``：它拒绝合成来源、未发布版本和
缺审核记录的版本。默认的 ``Purpose.TEST`` 只做结构校验，供开发与测试使用。
"""
from __future__ import annotations

from app.services.jiangsu_fault_reason_graph.grouping import ClueNote, Grouping, build_groups
from app.services.jiangsu_fault_reason_graph.holdout import (
    PLANNED,
    Candidate,
    Exclusion,
    HoldoutError,
    Split,
    Stratum,
    ValidationTarget,
    excluded_source_ids,
    split,
)
from app.services.jiangsu_fault_reason_graph.mapping import (
    CANONICAL_FACTORS,
    MappingError,
    PhenomenonMap,
    Resolution,
    normalize_factor,
)
from app.services.jiangsu_fault_reason_graph.model import (
    Condition,
    Edge,
    Graph,
    GraphVersion,
    Node,
    NodeKind,
    ReleaseStatus,
    RelationKind,
    ReviewStatus,
    SourceKind,
    SourceRef,
    VALID_ENDPOINTS,
    edge_from_dict,
    graph_from_dict,
    graph_to_dict,
    node_from_dict,
)
from app.services.jiangsu_fault_reason_graph.retrieve import (
    ClueGroup,
    Guidance,
    Index,
    IndexReleaseError,
    Path,
    Purpose,
    Verdict,
    build_index,
    failed,
    match,
    retrieve_guidance,
)
from app.services.jiangsu_fault_reason_graph.validate import (
    Issue,
    IssueCode,
    blocking_issues,
    validate_graph,
)

__all__ = [
    "CANONICAL_FACTORS",
    "PLANNED",
    "Candidate",
    "ClueGroup",
    "ClueNote",
    "Condition",
    "Edge",
    "Exclusion",
    "Graph",
    "GraphVersion",
    "Grouping",
    "Guidance",
    "HoldoutError",
    "Index",
    "IndexReleaseError",
    "Issue",
    "IssueCode",
    "MappingError",
    "Node",
    "NodeKind",
    "Path",
    "PhenomenonMap",
    "Purpose",
    "RelationKind",
    "ReleaseStatus",
    "Resolution",
    "ReviewStatus",
    "SourceKind",
    "SourceRef",
    "Split",
    "Stratum",
    "VALID_ENDPOINTS",
    "ValidationTarget",
    "Verdict",
    "build_groups",
    "build_index",
    "blocking_issues",
    "edge_from_dict",
    "excluded_source_ids",
    "failed",
    "graph_from_dict",
    "graph_to_dict",
    "match",
    "node_from_dict",
    "normalize_factor",
    "retrieve_guidance",
    "split",
    "validate_graph",
]
