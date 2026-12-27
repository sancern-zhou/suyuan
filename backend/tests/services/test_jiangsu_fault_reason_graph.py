"""故障诊断知识图谱阶段 A：资产校验、确定性检索与反例验收。

对应方案第 1、2.1、3 节。合成样例只用于验证机制，不代表已发布知识。
"""
from __future__ import annotations

import itertools
import json
from dataclasses import replace

import pytest

from app.services.jiangsu_fault_reason_graph import (
    ClueGroup,
    Condition,
    Edge,
    Graph,
    GraphVersion,
    IndexReleaseError,
    Node,
    NodeKind,
    Purpose,
    ReleaseStatus,
    RelationKind,
    ReviewStatus,
    SourceKind,
    SourceRef,
    Verdict,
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

# 构造出来的最小图谱默认按「专家撰写」来源：它们代表合法的正式知识。
# 合成来源另有 SYN，并在「来源与发布闸门」一节单独验证。
REF = SourceRef(kind=SourceKind.EXPERT_AUTHORED, ref="review-1", cutoff="2026-12-27")
SYN = SourceRef(kind=SourceKind.SYNTHETIC, ref="t", cutoff="2026-12-27")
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


# ---------- 来源与发布闸门（整改 5）----------

def _released(graph: Graph) -> Graph:
    """把测试图谱标记为已发布：写上计算出的内容摘要与审核记录号。"""
    version = replace(
        graph.version, release_status=ReleaseStatus.PUBLISHED,
        content_digest=graph.content_digest(), review_ref="review-1",
    )
    return replace(graph, version=version)


def _synthetic(graph: Graph) -> Graph:
    return replace(graph, edges=tuple(replace(e, source_ref=SYN) for e in graph.edges))


def test_synthetic_source_is_a_warning_not_blocking():
    """合成来源可以加载、可以检索，但校验器逐条报出，索引上留有记录。"""
    graph = _synthetic(_minimal_graph())
    issues = validate_graph(graph)
    assert [i.code for i in issues] == [IssueCode.SYNTHETIC_SOURCE] * 2
    assert not blocking_issues(issues)
    index = build_index(graph)
    assert set(index.explain) == {"p"}
    assert {w.code for w in index.warnings} == {IssueCode.SYNTHETIC_SOURCE}


@pytest.mark.parametrize("status", [ReviewStatus.PUBLISHED, ReviewStatus.APPROVED])
def test_approved_or_published_synthetic_edge_is_flagged(status):
    graph = _minimal_graph()
    graph = replace(graph, edges=(replace(graph.edges[0], source_ref=SYN, status=status), graph.edges[1]))
    assert IssueCode.SYNTHETIC_SOURCE in {i.code for i in validate_graph(graph)}


def test_revoked_or_draft_synthetic_edge_is_not_flagged():
    graph = _minimal_graph()
    edges = (replace(graph.edges[0], source_ref=SYN, status=ReviewStatus.REVOKED),
             replace(graph.edges[1], source_ref=SYN, status=ReviewStatus.DRAFT))
    codes = {i.code for i in validate_graph(replace(graph, edges=edges))}
    assert IssueCode.SYNTHETIC_SOURCE not in codes


def test_production_rejects_synthetic_source():
    graph = _released(_synthetic(_minimal_graph()))
    with pytest.raises(IndexReleaseError, match="合成来源"):
        build_index(graph, purpose=Purpose.PRODUCTION)
    # 同一份资产在测试用途下可用：隔离闸门只拦生产。
    assert build_index(graph).purpose == Purpose.TEST


@pytest.mark.parametrize("status", [ReleaseStatus.DRAFT, ReleaseStatus.RETIRED])
def test_production_rejects_unreleased_version(status):
    graph = _released(_minimal_graph())
    graph = replace(graph, version=replace(graph.version, release_status=status))
    with pytest.raises(IndexReleaseError, match="未发布"):
        build_index(graph, purpose=Purpose.PRODUCTION)


def test_production_requires_review_ref():
    graph = replace(_released(_minimal_graph()), version=replace(_released(_minimal_graph()).version, review_ref=""))
    with pytest.raises(IndexReleaseError, match="review_ref"):
        build_index(graph, purpose=Purpose.PRODUCTION)


@pytest.mark.parametrize("digest, fragment", [("", "缺少内容摘要"), ("0" * 64, "不一致")])
def test_production_rejects_missing_or_stale_digest(digest, fragment):
    released = _released(_minimal_graph())
    graph = replace(released, version=replace(released.version, content_digest=digest))
    with pytest.raises(IndexReleaseError, match=fragment):
        build_index(graph, purpose=Purpose.PRODUCTION)


def test_production_lists_every_violation_at_once():
    """草稿版本 + 合成来源 + 缺审核记录：一次把三条原因都说出来。"""
    with pytest.raises(IndexReleaseError) as excinfo:
        build_index(_synthetic(_minimal_graph()), purpose=Purpose.PRODUCTION)
    message = str(excinfo.value)
    assert "未发布" in message and "review_ref" in message and "合成来源" in message


@pytest.mark.parametrize("kind", [SourceKind.EXPERT_AUTHORED, SourceKind.WORK_ORDER_BATCH])
def test_production_accepts_released_graph_with_formal_source(kind):
    # 先定稿内容（含来源引用），再发布：摘要覆盖来源引用，发布后换来源同样算内容漂移。
    graph = replace(
        _minimal_graph(),
        edges=tuple(replace(e, source_ref=SourceRef(kind=kind, ref="b-1", cutoff="2026-12-27")) for e in _minimal_graph().edges),
    )
    graph = _released(graph)
    index = build_index(graph, purpose=Purpose.PRODUCTION)
    assert index.purpose == Purpose.PRODUCTION
    assert index.warnings == ()
    assert index.content_digest == graph.content_digest()
    swapped = replace(graph, edges=tuple(replace(e, source_ref=replace(e.source_ref, kind=SourceKind.SYNTHETIC)) for e in graph.edges))
    with pytest.raises(IndexReleaseError, match="合成来源"):
        build_index(swapped, purpose=Purpose.PRODUCTION)


def test_default_purpose_is_test_not_production():
    assert build_index(_released(_minimal_graph())).purpose == Purpose.TEST


def test_draft_export_writes_computed_digest_and_roundtrips():
    data = graph_to_dict(_minimal_graph())
    assert data["version"]["release_status"] == "draft"
    assert data["version"]["content_digest"] == _minimal_graph().content_digest()
    graph = graph_from_dict(data)
    assert graph.version.content_digest == data["version"]["content_digest"]
    assert graph.version.release_status == ReleaseStatus.DRAFT


def test_published_version_roundtrip_keeps_release_identity():
    released = _released(_minimal_graph())
    data = graph_to_dict(released)
    again = graph_from_dict(data)
    assert again.version == released.version
    assert again.version.released


def test_published_export_refuses_to_rewrite_the_declared_digest():
    """发布后内容被改动：导出必须报错，不能悄悄把摘要改成新内容的值。"""
    released = _released(_minimal_graph())
    drifted = replace(released, edges=(replace(released.edges[0], note="发布后又改了"), released.edges[1]))
    with pytest.raises(ValueError, match="已发布版本"):
        graph_to_dict(drifted)
    assert graph_to_dict(released)["version"]["content_digest"] == released.version.content_digest


def test_published_export_refuses_a_version_without_digest():
    released = _released(_minimal_graph())
    blank = replace(released, version=replace(released.version, content_digest=""))
    with pytest.raises(ValueError, match="已发布版本"):
        graph_to_dict(blank)


def test_published_edge_with_blank_source_ref_is_blocking():
    graph = _minimal_graph()
    edges = (replace(graph.edges[0], source_ref=SourceRef(kind=SourceKind.EXPERT_AUTHORED, ref="  ", cutoff="2026-12-27")),
             graph.edges[1])
    issues = validate_graph(replace(graph, edges=edges))
    assert IssueCode.MISSING_SOURCE in {i.code for i in issues}
    assert blocking_issues(issues)


def test_published_load_rejects_stale_declared_digest():
    data = graph_to_dict(_released(_minimal_graph()))
    data["edges"][0]["note"] = "发布后又改了"
    with pytest.raises(ValueError, match="content_digest mismatch"):
        graph_from_dict(data)


def test_graph_from_dict_rejects_unknown_release_status():
    data = graph_to_dict(_minimal_graph())
    data["version"]["release_status"] = "final"
    with pytest.raises(ValueError):
        graph_from_dict(data)


def test_source_kind_is_coerced_and_unknown_kind_is_rejected():
    """直接在代码里构造来源也不能绕过枚举：字符串会转成枚举，未知取值当场报错。"""
    assert SourceRef(kind="work_order_batch", ref="b", cutoff="2026-12-27").kind is SourceKind.WORK_ORDER_BATCH
    with pytest.raises(ValueError):
        SourceRef(kind="guess", ref="b", cutoff="2026-12-27")
    with pytest.raises(ValueError):
        edge_from_dict({
            "id": "x", "source": "p", "kind": "may_explain", "target": "c",
            "source_ref": {"kind": "guess", "ref": "b", "cutoff": "2026-12-27"},
        })


def test_synthetic_asset_is_a_draft_that_never_loads_for_production():
    """仓库里的合成样例：版本是草稿、每条关系都是合成来源，只能走测试用途。"""
    from pathlib import Path

    asset = Path(__file__).resolve().parents[3] / "projects" / "jiangsu-ops" / "fault_reason_graph" / "synthetic_pm_high.json"
    graph = graph_from_dict(json.loads(asset.read_text(encoding="utf-8")))
    assert graph.version.release_status == ReleaseStatus.DRAFT
    assert {e.source_ref.kind for e in graph.edges} == {SourceKind.SYNTHETIC}
    index = build_index(graph)
    assert len(index.warnings) == sum(1 for e in graph.edges if e.status == ReviewStatus.PUBLISHED)
    assert {w.code for w in index.warnings} == {IssueCode.SYNTHETIC_SOURCE}
    with pytest.raises(IndexReleaseError):
        build_index(graph, purpose=Purpose.PRODUCTION)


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


def test_unknown_factor_excludes_specific_paths_and_reports_gap(pm_index):
    """因子未知：PM 专属的两条不命中，只有无条件通用的「仪器或传输异常」适用；缺口明确列出。"""
    group = ClueGroup(phenomena=("phenomenon.pm.high",))
    result = retrieve_guidance(pm_index, (group,))
    assert result.status == "partial"
    assert _causes(result, pm_index) == ["cause.instrument.or_transport"]
    assert sorted(result.gaps) == ["真实环境变化 需要已知因子", "采样异常 需要已知因子"]


def test_unknown_factor_in_summary_keeps_generic_path_and_names_the_gap(pm_index):
    rendered = retrieve_guidance(pm_index, (ClueGroup(phenomena=("phenomenon.pm.high",)),)).render(pm_index)
    assert rendered["status"] == "partial"
    causes = [p["cause_name"] for p in rendered["data"]["paths"]]
    assert causes == ["仪器或传输异常"]
    assert rendered["metadata"]["gaps"] == sorted(["真实环境变化 需要已知因子", "采样异常 需要已知因子"])
    assert "缺口：" in rendered["summary"]


def test_unregistered_phenomenon_is_empty(pm_index):
    result = retrieve_guidance(pm_index, (ClueGroup(phenomena=("phenomenon.nope",)),))
    assert result.status == "empty" and result.paths == ()
    assert "不表示已排除" in result.render(pm_index)["summary"]


def test_multi_clue_groups_share_the_quota_and_list_omissions(tmp_path):
    """两个线索组各有多个候选：两组都出现在结果里，省略项显式列出。"""
    nodes = [_node("p1", NodeKind.PHENOMENON, "现象一"), _node("p2", NodeKind.PHENOMENON, "现象二")]
    edges = []
    for p in ("p1", "p2"):
        for i in range(3):
            cause, check = f"{p}.c{i}", f"{p}.k{i}"
            nodes += [_node(cause, NodeKind.CAUSE), _node(check, NodeKind.CHECK)]
            edges += [_edge(f"{p}.e{i}", p, RelationKind.MAY_EXPLAIN, cause),
                      _edge(f"{p}.t{i}", cause, RelationKind.CHECK, check)]
    index = build_index(_graph(nodes, edges))
    g1 = ClueGroup(phenomena=("p1",), refs=("alarm-a",))
    g2 = ClueGroup(phenomena=("p2",), refs=("alarm-b",))
    result = retrieve_guidance(index, (g1, g2), max_paths=4)
    assert len(result.paths) == 4
    assert {p.phenomenon_id for p in result.paths} == {"p1", "p2"}
    assert result.status == "partial"
    assert len(result.omitted) == 2


def test_result_is_independent_of_group_order_even_with_truncation():
    """截断场景下，组的书写顺序也不能影响哪些路径被留下、哪些被省略。"""
    nodes = [_node("p1", NodeKind.PHENOMENON), _node("p2", NodeKind.PHENOMENON)]
    edges = []
    for p in ("p1", "p2"):
        for i in range(3):
            nodes += [_node(f"{p}.c{i}", NodeKind.CAUSE), _node(f"{p}.k{i}", NodeKind.CHECK)]
            edges += [_edge(f"{p}.e{i}", p, RelationKind.MAY_EXPLAIN, f"{p}.c{i}"),
                      _edge(f"{p}.t{i}", f"{p}.c{i}", RelationKind.CHECK, f"{p}.k{i}")]
    index = build_index(_graph(nodes, edges))
    g1 = ClueGroup(phenomena=("p1",), refs=("alarm-a",))
    g2 = ClueGroup(phenomena=("p2",), refs=("alarm-b",))
    a = retrieve_guidance(index, (g1, g2), max_paths=4)
    b = retrieve_guidance(index, (g2, g1), max_paths=4)
    assert [p.identity for p in a.paths] == [p.identity for p in b.paths]
    assert a.omitted == b.omitted and a.gaps == b.gaps and a.status == b.status


def test_truncation_is_independent_of_group_order_when_quota_is_not_a_multiple():
    """评审第 2 条的边界：3 组、名额 5（不是组数的整数倍）、各组路径数不等。

    轮流取若按书写顺序开始，最后一轮多出的名额会落到写在最前的组，截断结果随输入顺序变化。
    穷举全部 6 种排列：路径序列、省略项、缺口、状态、线索组、渲染输出逐项相同。
    """
    sizes = {"p1": 2, "p2": 2, "p3": 5}
    nodes, edges = [], []
    for p, n in sizes.items():
        nodes.append(_node(p, NodeKind.PHENOMENON))
        for i in range(n):
            nodes += [_node(f"{p}.c{i}", NodeKind.CAUSE), _node(f"{p}.k{i}", NodeKind.CHECK)]
            edges += [_edge(f"{p}.e{i}", p, RelationKind.MAY_EXPLAIN, f"{p}.c{i}"),
                      _edge(f"{p}.t{i}", f"{p}.c{i}", RelationKind.CHECK, f"{p}.k{i}")]
    index = build_index(_graph(nodes, edges))
    groups = [ClueGroup(phenomena=(p,), refs=(f"alarm-{p}",)) for p in sizes]
    results = [retrieve_guidance(index, perm, max_paths=5) for perm in itertools.permutations(groups)]
    first = results[0]
    assert len(first.paths) == 5 and len(first.omitted) == 4 and first.status == "partial"
    assert {p.phenomenon_id for p in first.paths} == set(sizes)  # 每组都出现，名额按组内容轮流派发
    for other in results[1:]:
        assert [p.identity for p in other.paths] == [p.identity for p in first.paths]
        assert (other.omitted, other.gaps, other.status, other.groups) == (first.omitted, first.gaps, first.status, first.groups)
        assert other.render(index) == first.render(index)


def test_same_cause_hit_by_two_groups_is_merged_when_path_is_identical(pm_index):
    """两个组命中同一原因、挂同样的检查、且都没有原线索引用：身份相同，合并成一条。"""
    g1 = ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM10")
    g2 = ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM2.5")
    result = retrieve_guidance(pm_index, (g1, g2))
    assert len(result.paths) == 3 and result.status == "success"


def test_same_cause_from_different_clues_keeps_both_paths_and_their_refs(pm_index):
    """两个组带不同原线索引用：即使原因与检查相同，也是两条路径，各自保留原线索。"""
    g1 = ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM10", refs=("alarm:A",))
    g2 = ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM2.5", refs=("alarm:B",))
    result = retrieve_guidance(pm_index, (g1, g2))
    sampling = [p for p in result.paths if p.cause_id == "cause.sampling.foreign"]
    assert len(sampling) == 2
    assert {p.group_refs for p in sampling} == {("alarm:A",), ("alarm:B",)}
    assert all(p.tail for p in sampling)  # 检查关系没有丢


def test_same_cause_with_different_tail_relations_keeps_both_paths():
    """评审第 2 条：同一原因从两条线索来、挂不同的检查关系，旧行为按 cause_id 去重会丢掉第二条的检查。"""
    nodes = [
        _node("p", NodeKind.PHENOMENON), _node("c", NodeKind.CAUSE),
        _node("k.pm10", NodeKind.CHECK, "查纸带打点"), _node("k.pm25", NodeKind.CHECK, "查β射线亮度"),
    ]
    edges = [
        _edge("e.pm10", "p", RelationKind.MAY_EXPLAIN, "c", condition=Condition(factors=("PM10",))),
        _edge("e.pm25", "p", RelationKind.MAY_EXPLAIN, "c", condition=Condition(factors=("PM2.5",))),
        _edge("t.pm10", "c", RelationKind.CHECK, "k.pm10", condition=Condition(factors=("PM10",))),
        _edge("t.pm25", "c", RelationKind.CHECK, "k.pm25", condition=Condition(factors=("PM2.5",))),
    ]
    index = build_index(_graph(nodes, edges))
    g1 = ClueGroup(phenomena=("p",), factor="PM10", refs=("alarm:A",))
    g2 = ClueGroup(phenomena=("p",), factor="PM2.5", refs=("alarm:B",))
    result = retrieve_guidance(index, (g1, g2))
    assert result.status == "success" and result.gaps == ()
    assert len(result.paths) == 2
    by_ref = {p.group_refs: {e.target for e in p.tail} for p in result.paths}
    assert by_ref == {("alarm:A",): {"k.pm10"}, ("alarm:B",): {"k.pm25"}}
    rendered = result.render(index)
    texts = {(d["group_refs"][0], c["text"]) for d in rendered["data"]["paths"] for c in d["checks"]}
    assert texts == {("alarm:A", "查纸带打点"), ("alarm:B", "查β射线亮度")}


def test_order_is_deterministic_and_group_order_does_not_change_anything(pm_index):
    """同一输入两次结果逐项相同；组的书写顺序打乱后，路径序列、缺口、省略项、状态全部相同。"""
    g1 = ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM10", refs=("alarm:A",))
    g2 = ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM2.5", refs=("alarm:B",))
    g3 = ClueGroup(phenomena=("phenomenon.qc.span_fail",), refs=("alarm:C",))
    a = retrieve_guidance(pm_index, (g1, g2, g3))
    b = retrieve_guidance(pm_index, (g1, g2, g3))
    c = retrieve_guidance(pm_index, (g3, g1, g2))
    assert [p.identity for p in a.paths] == [p.identity for p in b.paths]
    assert [p.identity for p in a.paths] == [p.identity for p in c.paths]
    assert (a.gaps, a.omitted, a.status, a.groups) == (c.gaps, c.omitted, c.status, c.groups)
    assert a.render(pm_index) == c.render(pm_index)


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


def test_unknown_device_model_excludes_model_specific_path_and_reports_gap():
    """缺型号：型号专属的路径不命中，只有通用路径适用，缺口明确列出。"""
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
    assert [p.cause_id for p in unknown.paths] == ["c.generic"]
    assert unknown.gaps == ("c.model 需要已知型号",)
    # 型号已知且匹配：专属路径正常出现，具体在前
    known = retrieve_guidance(index, (ClueGroup(phenomena=("p",), device_model="5014i"),))
    assert [p.cause_id for p in known.paths] == ["c.model", "c.generic"]
    assert known.status == "success" and known.gaps == ()
    # 型号已知但不匹配：专属路径不出现
    other = retrieve_guidance(index, (ClueGroup(phenomena=("p",), device_model="5030i"),))
    assert [p.cause_id for p in other.paths] == ["c.generic"]


def test_unknown_condition_on_downstream_relation_is_filtered_like_the_entry_edge():
    """评审第 1 条：下游关系的适用条件与入口边统一按三态校验。

    入口边无条件，原因下挂两条检查：一条通用、一条型号专属。型号未知时专属检查不进路径
    且报缺口；型号已知且匹配时进路径；型号已知不匹配时不进路径、不报缺口。
    """
    nodes = [
        _node("p", NodeKind.PHENOMENON), _node("c", NodeKind.CAUSE),
        _node("k.generic", NodeKind.CHECK), _node("k.model", NodeKind.CHECK),
    ]
    edges = [
        _edge("e1", "p", RelationKind.MAY_EXPLAIN, "c"),
        _edge("t.generic", "c", RelationKind.CHECK, "k.generic"),
        _edge("t.model", "c", RelationKind.CHECK, "k.model", condition=Condition(device_models=("5014i",))),
    ]
    index = build_index(_graph(nodes, edges))

    unknown = retrieve_guidance(index, (ClueGroup(phenomena=("p",)),))
    assert [e.id for e in unknown.paths[0].tail] == ["t.generic"]
    assert unknown.status == "partial" and unknown.gaps == ("k.model 需要已知型号",)

    matched = retrieve_guidance(index, (ClueGroup(phenomena=("p",), device_model="5014i"),))
    # 索引内按具体程度排序：带条件的 t.model 更具体，排在通用的 t.generic 前面
    assert [e.id for e in matched.paths[0].tail] == ["t.model", "t.generic"]
    assert matched.status == "success" and matched.gaps == ()

    mismatched = retrieve_guidance(index, (ClueGroup(phenomena=("p",), device_model="5030i"),))
    assert [e.id for e in mismatched.paths[0].tail] == ["t.generic"]
    assert mismatched.status == "success" and mismatched.gaps == ()


def test_path_dropped_when_all_downstream_relations_are_unknown():
    """入口边适用，但下游鉴别条件全部因条件未知而不命中：路径不完整，不展示，只报缺口。"""
    nodes = [
        _node("p", NodeKind.PHENOMENON), _node("c", NodeKind.CAUSE), _node("k.model", NodeKind.CHECK),
    ]
    edges = [
        _edge("e1", "p", RelationKind.MAY_EXPLAIN, "c"),
        _edge("t.model", "c", RelationKind.CHECK, "k.model", condition=Condition(device_models=("5014i",))),
    ]
    index = build_index(_graph(nodes, edges))
    result = retrieve_guidance(index, (ClueGroup(phenomena=("p",)),))
    assert result.status == "empty" and result.paths == ()
    assert "k.model 需要已知型号" in result.gaps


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


def test_match_is_three_valued():
    edge = Edge(id="x", source="p", kind=RelationKind.MAY_EXPLAIN, target="c",
                condition=Condition(factors=("PM10", "PM2.5"), scope="single_factor"))
    assert match(edge, ClueGroup(phenomena=("p",), factor="PM10", scope="single_factor")) == (Verdict.APPLY, ())
    assert match(edge, ClueGroup(phenomena=("p",), factor="SO2", scope="single_factor")) == (Verdict.REJECT, ())
    assert match(edge, ClueGroup(phenomena=("p",), factor="PM10", scope="station")) == (Verdict.REJECT, ())
    # 必需条件未知：不是 APPLY，带缺口名
    assert match(edge, ClueGroup(phenomena=("p",), factor="PM10")) == (Verdict.UNKNOWN, ("范围",))
    assert match(edge, ClueGroup(phenomena=("p",))) == (Verdict.UNKNOWN, ("因子", "范围"))
    # 已知冲突优先于未知：因子已知不匹配时直接 REJECT，不再报范围未知
    assert match(edge, ClueGroup(phenomena=("p",), factor="SO2")) == (Verdict.REJECT, ())
    # 无条件关系永远适用
    generic = Edge(id="g", source="p", kind=RelationKind.MAY_EXPLAIN, target="c")
    assert match(generic, ClueGroup(phenomena=("p",))) == (Verdict.APPLY, ())
