"""故障诊断知识图谱阶段 A：资产校验、确定性检索与反例验收。

对应方案第 1、2.1、3 节。合成样例只用于验证机制，不代表已发布知识。
"""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from app.services.jiangsu_fault_reason_graph import (
    ClueGroup,
    Condition,
    Edge,
    Graph,
    GraphVersion,
    Node,
    NodeKind,
    RelationKind,
    ReviewStatus,
    SourceRef,
    build_index,
    edge_from_dict,
    failed,
    graph_from_dict,
    graph_to_dict,
    match,
    retrieve_guidance,
    validate_graph,
)
from app.services.jiangsu_fault_reason_graph.validate import IssueCode, blocking_issues

REF = SourceRef(kind="synthetic", ref="t", cutoff="2026-12-27")
PUB = ReviewStatus.PUBLISHED


def _node(node_id: str, kind: NodeKind, name: str | None = None) -> Node:
    return Node(id=node_id, kind=kind, name=name or node_id)


def _edge(edge_id: str, source: str, kind: RelationKind, target: str, **kw) -> Edge:
    return Edge(id=edge_id, source=source, kind=kind, target=target, source_ref=REF, status=PUB, **kw)


def _graph(nodes, edges) -> Graph:
    return Graph(version=GraphVersion(version="t-0"), nodes=tuple(nodes), edges=tuple(edges))


def _minimal_graph() -> Graph:
    """现象 → 原因 → 一条检查。最小的完整路径。"""
    return _graph(
        [_node("p", NodeKind.PHENOMENON), _node("c", NodeKind.CAUSE), _node("k", NodeKind.CHECK)],
        [_edge("e1", "p", RelationKind.MAY_EXPLAIN, "c"), _edge("e2", "c", RelationKind.CHECK, "k")],
    )


# ---------- 校验器 ----------

def test_valid_graph_has_no_issues():
    assert validate_graph(_minimal_graph()) == []


def test_duplicate_node_id_is_blocking():
    graph = _minimal_graph()
    graph = replace(graph, nodes=(*graph.nodes, _node("p", NodeKind.PHENOMENON)))
    codes = {i.code for i in validate_graph(graph)}
    assert IssueCode.DUPLICATE_NODE_ID in codes
    assert blocking_issues(validate_graph(graph))


def test_duplicate_edge_id_is_blocking():
    graph = _minimal_graph()
    dup = _edge("e1", "p", RelationKind.MAY_EXPLAIN, "c")
    graph = replace(graph, edges=(*graph.edges, dup))
    assert IssueCode.DUPLICATE_EDGE_ID in {i.code for i in validate_graph(graph)}


def test_dangling_edge_is_blocking():
    graph = _minimal_graph()
    graph = replace(graph, edges=(*graph.edges, _edge("e9", "p", RelationKind.MAY_EXPLAIN, "ghost")))
    assert IssueCode.DANGLING_EDGE in {i.code for i in validate_graph(graph)}


@pytest.mark.parametrize("source_kind,kind,target_kind", [
    (NodeKind.CAUSE, RelationKind.MAY_EXPLAIN, NodeKind.PHENOMENON),   # 方向反了
    (NodeKind.PHENOMENON, RelationKind.WEAKENED_BY, NodeKind.EVIDENCE),  # 削弱条件只能挂在原因上
    (NodeKind.CAUSE, RelationKind.MAY_EXPLAIN, NodeKind.CAUSE),
    (NodeKind.CHECK, RelationKind.INVOLVES, NodeKind.COMPONENT),
])
def test_invalid_endpoint_combination_is_blocking(source_kind, kind, target_kind):
    graph = _graph(
        [_node("a", source_kind), _node("b", target_kind)],
        [_edge("x", "a", kind, "b")],
    )
    assert IssueCode.INVALID_ENDPOINT in {i.code for i in validate_graph(graph)}


def test_condition_conflict_is_blocking():
    graph = _graph(
        [_node("p", NodeKind.PHENOMENON), _node("q", NodeKind.PHENOMENON), _node("c", NodeKind.CAUSE), _node("k", NodeKind.CHECK)],
        [
            _edge("e1", "p", RelationKind.MAY_EXPLAIN, "c", condition=Condition(accompanies=("q",), excludes=("q",))),
            _edge("e2", "c", RelationKind.CHECK, "k"),
        ],
    )
    assert IssueCode.CONDITION_CONFLICT in {i.code for i in validate_graph(graph)}


def test_published_edge_without_source_is_blocking():
    graph = _minimal_graph()
    edges = list(graph.edges)
    edges[0] = replace(edges[0], source_ref=None)
    graph = replace(graph, edges=tuple(edges))
    assert IssueCode.MISSING_SOURCE in {i.code for i in validate_graph(graph)}


def test_draft_edge_in_published_path_is_warning_not_blocking():
    """已发布路径后面挂着草稿：报出来但不阻止加载，检索时整条路径不收录。"""
    graph = _minimal_graph()
    edges = list(graph.edges)
    edges[1] = replace(edges[1], status=ReviewStatus.DRAFT)
    graph = replace(graph, edges=tuple(edges))
    issues = validate_graph(graph)
    assert IssueCode.UNPUBLISHED_IN_PATH in {i.code for i in issues}
    assert not blocking_issues(issues)
    assert build_index(graph).explain == {}


def test_revoked_edge_is_not_an_error_and_is_not_indexed():
    graph = _minimal_graph()
    edges = list(graph.edges)
    edges[0] = replace(edges[0], status=ReviewStatus.REVOKED)
    graph = replace(graph, edges=tuple(edges))
    issues = validate_graph(graph)
    assert not blocking_issues(issues)
    assert IssueCode.REVOKED_WITHOUT_REPLACEMENT in {i.code for i in issues}
    index = build_index(graph)
    assert index.explain == {}
    assert retrieve_guidance(index, (ClueGroup(phenomena=("p",)),)).status == "empty"


def test_revoked_edge_with_replacement_has_no_warning():
    graph = _minimal_graph()
    edges = (*graph.edges, _edge("e1b", "p", RelationKind.MAY_EXPLAIN, "c"))
    edges = (replace(edges[0], status=ReviewStatus.REVOKED), *edges[1:])
    graph = replace(graph, edges=edges)
    assert IssueCode.REVOKED_WITHOUT_REPLACEMENT not in {i.code for i in validate_graph(graph)}
    assert [e.id for e in build_index(graph).explain["p"]] == ["e1b"]


def test_cause_without_check_or_evidence_is_not_a_path():
    """只有名字、没有鉴别条件或检查方法的候选原因不构成路径。"""
    graph = _graph(
        [_node("p", NodeKind.PHENOMENON), _node("c", NodeKind.CAUSE), _node("i", NodeKind.IMPACT_CONDITION)],
        [_edge("e1", "p", RelationKind.MAY_EXPLAIN, "c"), _edge("e2", "c", RelationKind.AFFECTS, "i")],
    )
    assert validate_graph(graph) == []
    assert build_index(graph).explain == {}


# ---------- 内容摘要与序列化 ----------

def test_content_digest_is_order_independent():
    nodes = [_node("p", NodeKind.PHENOMENON), _node("c", NodeKind.CAUSE), _node("k", NodeKind.CHECK)]
    edges = [_edge("e1", "p", RelationKind.MAY_EXPLAIN, "c"), _edge("e2", "c", RelationKind.CHECK, "k")]
    forward = _graph(nodes, edges)
    backward = _graph(list(reversed(nodes)), list(reversed(edges)))
    assert forward.content_digest() == backward.content_digest()


def test_content_digest_changes_when_edge_changes():
    graph = _minimal_graph()
    changed = replace(graph, edges=(replace(graph.edges[0], note="改了"), *graph.edges[1:]))
    assert graph.content_digest() != changed.content_digest()


def test_roundtrip_preserves_digest_and_rejects_mismatch(tmp_path):
    graph = _minimal_graph()
    data = graph_to_dict(graph)
    assert graph_from_dict(data).content_digest() == graph.content_digest()
    data["version"]["content_digest"] = "0" * 64
    with pytest.raises(ValueError, match="content_digest mismatch"):
        graph_from_dict(data)


def test_edge_from_dict_accepts_singular_factor_for_compatibility():
    edge = edge_from_dict({"id": "x", "source": "p", "kind": "may_explain", "target": "c", "factor": "PM10"})
    assert edge.condition.factors == ("PM10",)


# ---------- 检索：方案第 1 节的例子 ----------

@pytest.fixture(scope="module")
def pm_index():
    from pathlib import Path

    asset = Path(__file__).resolve().parents[3] / "projects" / "jiangsu-ops" / "fault_reason_graph" / "synthetic_pm_high.json"
    return build_index(graph_from_dict(json.loads(asset.read_text(encoding="utf-8"))))


def _causes(result, index) -> list[str]:
    return [p.cause_id for p in result.paths]


def test_section1_example_returns_three_competing_explanations(pm_index):
    """PM10 突升伴通信告警：三个竞争解释都要在，具体条件在前、通用在后。"""
    group = ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM10", accompanies=("phenomenon.comm.alarm",))
    result = retrieve_guidance(pm_index, (group,))
    assert result.status == "success"
    assert _causes(result, pm_index) == ["cause.env_change", "cause.sampling.foreign", "cause.instrument.or_transport"]
    rendered = result.render(pm_index)
    assert rendered["summary"].startswith("待核假设，不能作证：")
    assert "剔除" not in rendered["summary"] and "无效" not in rendered["summary"]
    assert "通信告警" not in rendered["summary"]  # 不预填已观察到的现象


def test_wrong_factor_excludes_pm_specific_paths(pm_index):
    """不能把 PM10 专属知识套给 SO2。"""
    group = ClueGroup(phenomena=("phenomenon.pm.high",), factor="SO2")
    result = retrieve_guidance(pm_index, (group,))
    assert _causes(result, pm_index) == ["cause.instrument.or_transport"]


def test_unknown_factor_keeps_generic_paths_and_reports_gap(pm_index):
    group = ClueGroup(phenomena=("phenomenon.pm.high",))
    result = retrieve_guidance(pm_index, (group,))
    assert result.status == "partial"
    assert len(result.paths) == 3
    assert any("需要已知因子" in g for g in result.gaps)


def test_unregistered_phenomenon_is_empty(pm_index):
    result = retrieve_guidance(pm_index, (ClueGroup(phenomena=("phenomenon.nope",)),))
    assert result.status == "empty" and result.paths == ()
    assert "不表示已排除" in result.render(pm_index)["summary"]


def test_multi_clue_groups_merge_round_robin(tmp_path):
    """两个线索组各有多个候选：轮流取路径，不让某一组独占；省略项显式列出。"""
    nodes = [_node("p1", NodeKind.PHENOMENON, "现象一"), _node("p2", NodeKind.PHENOMENON, "现象二")]
    edges = []
    for p in ("p1", "p2"):
        for i in range(3):
            cause, check = f"{p}.c{i}", f"{p}.k{i}"
            nodes += [_node(cause, NodeKind.CAUSE), _node(check, NodeKind.CHECK)]
            edges += [_edge(f"{p}.e{i}", p, RelationKind.MAY_EXPLAIN, cause),
                      _edge(f"{p}.t{i}", cause, RelationKind.CHECK, check)]
    index = build_index(_graph(nodes, edges))
    g1 = ClueGroup(phenomena=("p1",))
    g2 = ClueGroup(phenomena=("p2",))
    # 上限 4：两组轮流 → p1.c0, p2.c0, p1.c1, p2.c1；p1.c2 / p2.c2 被省略且显式列出
    result = retrieve_guidance(index, (g1, g2), max_paths=4)
    assert [p.cause_id for p in result.paths] == ["p1.c0", "p2.c0", "p1.c1", "p2.c1"]
    assert result.status == "partial"
    assert sorted(result.omitted) == ["p1.c2", "p2.c2"]


def test_same_cause_hit_by_two_groups_is_deduplicated(pm_index):
    """同一异常对象被分进两个组时，候选原因不重复展示。"""
    g1 = ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM10")
    g2 = ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM2.5")
    result = retrieve_guidance(pm_index, (g1, g2))
    assert len(result.paths) == 3 and result.status == "success"


def test_order_is_deterministic_and_group_order_does_not_change_the_set(pm_index):
    g1 = ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM10")
    g2 = ClueGroup(phenomena=("phenomenon.qc.span_fail",))
    a = retrieve_guidance(pm_index, (g1, g2)).render(pm_index)["metadata"]["hit_edge_ids"]
    b = retrieve_guidance(pm_index, (g1, g2)).render(pm_index)["metadata"]["hit_edge_ids"]
    c = retrieve_guidance(pm_index, (g2, g1)).render(pm_index)["metadata"]["hit_edge_ids"]
    assert a == b
    assert set(a) == set(c)


def test_same_specificity_has_no_ranking_by_frequency(pm_index):
    """同一具体程度的两条路径之间，顺序只由稳定 ID 决定。"""
    group = ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM10")
    paths = retrieve_guidance(pm_index, (group,)).paths
    specific = [p for p in paths if p.specificity == 1]
    assert [p.cause_id for p in specific] == sorted(p.cause_id for p in specific)


def test_summary_and_render_follow_udf_contract(pm_index):
    group = ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM10")
    rendered = retrieve_guidance(pm_index, (group,)).render(pm_index)
    assert set(rendered) == {"status", "success", "data", "metadata", "summary"}
    assert rendered["success"] is True
    assert rendered["metadata"]["tool_name"] == "jiangsu_fault_reason_graph"
    assert rendered["metadata"]["version"] and rendered["metadata"]["content_digest"]
    assert rendered["metadata"]["hit_edge_ids"] == sorted(set(rendered["metadata"]["hit_edge_ids"]))
    for path in rendered["data"]["paths"]:
        assert path["checks"], "每条路径至少要有一个下一项检查"


def test_failed_result_is_explicit(pm_index):
    result = failed("索引未加载")
    rendered = result.render(pm_index)
    assert rendered["status"] == "failed" and rendered["success"] is False
    assert "按本案证据继续研判" in rendered["summary"]


def test_unknown_device_model_keeps_generic_path_and_reports_gap():
    """缺型号：型号专属的路径不出现，通用路径保留，缺口明确列出。"""
    nodes = [
        _node("p", NodeKind.PHENOMENON), _node("c.model", NodeKind.CAUSE), _node("k.model", NodeKind.CHECK),
        _node("c.generic", NodeKind.CAUSE), _node("k.generic", NodeKind.CHECK),
    ]
    edges = [
        _edge("e1", "p", RelationKind.MAY_EXPLAIN, "c.model", condition=Condition(device_models=("5014i",))),
        _edge("t1", "c.model", RelationKind.CHECK, "k.model"),
        _edge("e2", "p", RelationKind.MAY_EXPLAIN, "c.generic"),
        _edge("t2", "c.generic", RelationKind.CHECK, "k.generic"),
    ]
    index = build_index(_graph(nodes, edges))
    unknown = retrieve_guidance(index, (ClueGroup(phenomena=("p",)),))
    assert unknown.status == "partial"
    assert {p.cause_id for p in unknown.paths} == {"c.model", "c.generic"}
    assert any("需要已知型号" in g for g in unknown.gaps)
    # 型号已知且匹配：专属路径正常出现，具体在前
    known = retrieve_guidance(index, (ClueGroup(phenomena=("p",), device_model="5014i"),))
    assert [p.cause_id for p in known.paths] == ["c.model", "c.generic"]
    assert known.status == "success" and known.gaps == ()
    # 型号已知但不匹配：专属路径不出现
    other = retrieve_guidance(index, (ClueGroup(phenomena=("p",), device_model="5030i"),))
    assert [p.cause_id for p in other.paths] == ["c.generic"]


def test_condition_excludes_known_conflicting_clue():
    nodes = [
        _node("p", NodeKind.PHENOMENON), _node("q", NodeKind.PHENOMENON),
        _node("c", NodeKind.CAUSE), _node("k", NodeKind.CHECK),
    ]
    edges = [
        _edge("e1", "p", RelationKind.MAY_EXPLAIN, "c", condition=Condition(excludes=("q",))),
        _edge("t1", "c", RelationKind.CHECK, "k"),
    ]
    index = build_index(_graph(nodes, edges))
    assert retrieve_guidance(index, (ClueGroup(phenomena=("p",)),)).status == "success"
    # 已知冲突：q 在本轮出现，该路径不适用
    assert retrieve_guidance(index, (ClueGroup(phenomena=("p",), conflicts=("q",)),)).status == "empty"


def test_match_semantics():
    edge = Edge(id="x", source="p", kind=RelationKind.MAY_EXPLAIN, target="c",
                condition=Condition(factors=("PM10", "PM2.5"), scope="single_factor"))
    assert match(edge, ClueGroup(phenomena=("p",), factor="PM10", scope="single_factor")) == (True, ())
    assert match(edge, ClueGroup(phenomena=("p",), factor="SO2", scope="single_factor")) == (False, ())
    assert match(edge, ClueGroup(phenomena=("p",), factor="PM10", scope="station")) == (False, ())
    ok, gaps = match(edge, ClueGroup(phenomena=("p",), factor="PM10"))
    assert ok and gaps == ("范围",)
