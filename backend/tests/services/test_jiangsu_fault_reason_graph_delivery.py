"""诊断图谱阶段 C：指引区块渲染（C1）、详细文件（C2）、主动查询工具（C3）。

合成样例只用于验证机制，不代表已发布知识。
"""
from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

import pytest

from app.services.jiangsu_fault_reason_graph import (
    Condition,
    Edge,
    Graph,
    GraphVersion,
    Node,
    NodeKind,
    RelationKind,
    ReviewStatus,
    SourceKind,
    SourceRef,
    build_index,
    failed,
    retrieve_guidance,
)
from app.services.jiangsu_fault_reason_graph.render import (
    CAP,
    CHECK_ONLY,
    DROP_SUPPORTS,
    FEWER_LINES,
    LIMITS,
    NAMES_ONLY,
    OMITTED,
    TITLE,
    budget_class_for,
    render_block,
)

REF = SourceRef(kind=SourceKind.EXPERT_AUTHORED, ref="review-1", cutoff="2026-12-28")
PUB = ReviewStatus.PUBLISHED
ASSET = Path(__file__).resolve().parents[3] / "projects" / "jiangsu-ops" / "fault_reason_graph" / "synthetic_pm_high.json"


def _node(node_id: str, kind: NodeKind, name: str | None = None) -> Node:
    return Node(id=node_id, kind=kind, name=name or node_id)


def _edge(edge_id: str, source: str, kind: RelationKind, target: str, **kw) -> Edge:
    return Edge(id=edge_id, source=source, kind=kind, target=target, source_ref=REF, status=PUB, **kw)


@pytest.fixture(scope="module")
def pm_index():
    return build_index(__import__("app.services.jiangsu_fault_reason_graph", fromlist=["graph_from_dict"]).graph_from_dict(
        json.loads(ASSET.read_text(encoding="utf-8"))))


@pytest.fixture(scope="module")
def pm_result(pm_index):
    from app.services.jiangsu_fault_reason_graph import ClueGroup

    return retrieve_guidance(pm_index, (ClueGroup(phenomena=("phenomenon.pm.high",), factor="PM10",
                                                  accompanies=("phenomenon.comm.alarm",), refs=("alarm:1",)),))


def _many_candidates_index(count: int):
    nodes = [_node("p", NodeKind.PHENOMENON, "现象"), _node("k", NodeKind.CHECK, "核对现场记录与仪器状态")]
    edges = []
    for i in range(count):
        cause = f"c{i:02d}"
        nodes.append(_node(cause, NodeKind.CAUSE, f"候选原因{cause}"))
        edges.append(_edge(f"e{i}", "p", RelationKind.MAY_EXPLAIN, cause))
        edges.append(_edge(f"t{i}", cause, RelationKind.CHECK, "k"))
    return build_index(Graph(version=GraphVersion(version="t-many"), nodes=tuple(nodes), edges=tuple(edges)))


def _two_check_index():
    """三个候选，各两项检查、一条削弱证据：三档文本互不相同。"""
    nodes = [_node("p", NodeKind.PHENOMENON), _node("k1", NodeKind.CHECK, "核对现场记录与仪器状态"),
             _node("k2", NodeKind.CHECK, "查比对邻站同因子"), _node("w", NodeKind.EVIDENCE, "邻站同步变化")]
    edges = []
    for i in range(3):
        cause = f"c{i}"
        nodes.append(_node(cause, NodeKind.CAUSE, f"候选原因{cause}"))
        edges += [_edge(f"e{i}", "p", RelationKind.MAY_EXPLAIN, cause),
                  _edge(f"t{i}a", cause, RelationKind.CHECK, "k1"),
                  _edge(f"t{i}b", cause, RelationKind.CHECK, "k2"),
                  _edge(f"w{i}", cause, RelationKind.WEAKENED_BY, "w")]
    return build_index(Graph(version=GraphVersion(version="t-two-checks"), nodes=tuple(nodes), edges=tuple(edges)))


# ---------- C1：区块渲染 ----------

def test_section1_example_renders_complete_within_the_single_budget(pm_result, pm_index):
    block = render_block(pm_result, pm_index, phenomena=1)
    assert block.fits and block.degraded == () and block.budget_class == "single" and block.limit == 350
    assert block.chars == len(block.text) <= 350
    lines = block.text.split("\n")
    assert lines[0] == TITLE and lines[-1] == "只列待核解释与下一项检查，不预填本案事实；指引不是证据，不能作引用。"
    assert [line.split("：")[0] for line in lines[1:-1]] == [
        "- 真实环境变化（限PM10、PM2.5）", "- 采样异常（限PM10、PM2.5）", "- 仪器或传输异常"]
    # 每个候选：下一项检查 + 支持条件 + 削弱条件
    assert "查比对邻站同因子、风向与周边施工（邻站同因子同步变化则支持；邻站平稳则削弱）" in block.text
    assert "本地与平台读数一致则削弱" in block.text
    # 不预填已观察到的现象，不写处置结论
    assert "通信告警" not in block.text and "剔除" not in block.text and "无效" not in block.text
    assert block.included_causes == ("cause.env_change", "cause.sampling.foreign", "cause.instrument.or_transport")
    assert block.to_dict()["chars"] == block.chars


def test_budget_class_follows_the_number_of_phenomena():
    assert budget_class_for(0) == budget_class_for(1) == "single"
    assert budget_class_for(2) == "compound"
    assert render_block(failed("x"), build_index(Graph(version=GraphVersion(version="t"), nodes=(), edges=())),
                        phenomena=3).budget_class == "compound"


def test_tight_budget_drops_supports_first_and_keeps_every_candidate_with_weakening_conditions(pm_result, pm_index):
    block = render_block(pm_result, pm_index, phenomena=1, budgets={"single": 200, "compound": 600, "block": 800})
    assert block.fits and block.degraded == (DROP_SUPPORTS,)
    assert len(block.included_causes) == 3 and block.omitted_causes == ()
    assert "则支持" not in block.text and block.text.count("则削弱") == 3   # 削弱条件一个不丢
    assert "查比对邻站同因子、风向与周边施工" in block.text                 # 检查项完整，没被截断


def test_tighter_budgets_degrade_monotonically_and_never_lose_a_candidate(pm_result, pm_index):
    """预算从宽到紧：降级只增不减、顺序固定；三个候选放得下时一个不少，且不超预算。"""
    seen = []
    for budget in range(350, 89, -1):
        block = render_block(pm_result, pm_index, phenomena=1, budgets={"single": budget, "compound": 600, "block": 800})
        if block.fits:
            assert block.chars <= budget
            assert len(block.included_causes) + len(block.omitted_causes) == 3   # 候选要么在场，要么被计数
            if not seen or seen[-1] != block.degraded:
                seen.append(block.degraded)
    # 本样例每个候选只有一项检查，「只留第一项检查」与上一档文本相同，不会单独出现；
    # 三个候选名都放得下时不减行，放不下才减行并计数
    assert seen == [(), (DROP_SUPPORTS,), (DROP_SUPPORTS, CHECK_ONLY, NAMES_ONLY),
                    (DROP_SUPPORTS, CHECK_ONLY, NAMES_ONLY, FEWER_LINES)]
    for earlier, later in zip(seen, seen[1:]):   # 只增不减：每一项都是前一项的延长
        assert later[:len(earlier)] == earlier and len(later) > len(earlier)
    squeezed = render_block(pm_result, pm_index, phenomena=1, budgets={"single": 90, "compound": 600, "block": 800})
    assert squeezed.fits and squeezed.degraded[-1] == FEWER_LINES
    assert len(squeezed.included_causes) == 1 and len(squeezed.omitted_causes) == 2
    assert "另有2项未展示，可按需查询。" in squeezed.text
    names_only = render_block(pm_result, pm_index, phenomena=1, budgets={"single": 125, "compound": 600, "block": 800})
    assert names_only.degraded == (DROP_SUPPORTS, CHECK_ONLY, NAMES_ONLY) and "：查" not in names_only.text
    assert "（限PM10、PM2.5）" in names_only.text   # 适用限制保留
    assert all(name in names_only.text for name in ("真实环境变化", "采样异常", "仪器或传输异常"))


def test_check_only_stage_keeps_the_first_check_and_the_weakening_conditions():
    """候选有两项以上检查时「只留第一项检查」才单独出现：检查只留第一项，削弱条件仍在。"""
    index = _two_check_index()
    from app.services.jiangsu_fault_reason_graph import ClueGroup

    result = retrieve_guidance(index, (ClueGroup(phenomena=("p",)),))
    full = render_block(result, index, phenomena=1)
    assert full.fits and full.degraded == () and "查比对邻站同因子" in full.text
    check_only = render_block(result, index, phenomena=1,
                              budgets={"single": full.chars - 1, "compound": 600, "block": 800})
    assert check_only.fits and check_only.degraded == (DROP_SUPPORTS, CHECK_ONLY)
    assert len(check_only.included_causes) == 3 and check_only.omitted_causes == ()
    assert check_only.text.count("：查核对现场记录与仪器状态（邻站同步变化则削弱）") == 3
    assert "查比对邻站" not in check_only.text and "则支持" not in check_only.text
    names_only = render_block(result, index, phenomena=1,
                              budgets={"single": check_only.chars - 1, "compound": 600, "block": 800})
    assert names_only.fits and names_only.degraded == (DROP_SUPPORTS, CHECK_ONLY, NAMES_ONLY)
    assert "：查" not in names_only.text and "则削弱" not in names_only.text
    assert all(f"候选原因c{i}" in names_only.text for i in range(3))


def test_too_many_candidates_are_counted_explicitly_instead_of_dropped_silently():
    index = _many_candidates_index(12)
    from app.services.jiangsu_fault_reason_graph import ClueGroup

    result = retrieve_guidance(index, (ClueGroup(phenomena=("p",)),), max_paths=12)
    assert len(result.paths) == 12
    block = render_block(result, index, phenomena=1, budgets={"single": 150, "compound": 600, "block": 800})
    assert block.fits and block.degraded[-1] == FEWER_LINES
    assert 0 < len(block.included_causes) < 12 and len(block.included_causes) + len(block.omitted_causes) == 12
    assert f"另有{len(block.omitted_causes)}项未展示" in block.text
    assert all(cause not in block.text for cause in block.omitted_causes)
    assert all(index.name_of(cause) in block.text for cause in block.included_causes)


def test_block_never_exceeds_the_block_cap_and_says_so():
    index = _many_candidates_index(40)
    from app.services.jiangsu_fault_reason_graph import ClueGroup

    result = retrieve_guidance(index, (ClueGroup(phenomena=("p",)),), max_paths=40)
    # 一行候选名都放不下：只剩标题、限制与省略计数，整块不超过上限，并说明是封顶
    capped = render_block(result, index, phenomena=1, budgets={"single": 40, "compound": 40, "block": 70})
    assert capped.chars <= 70 and CAP == capped.degraded[-1] and FEWER_LINES in capped.degraded and not capped.fits
    assert capped.text == f"{TITLE}\n{LIMITS}\n{OMITTED.format(n=40)}"
    assert capped.included_causes == () and len(capped.omitted_causes) == 40
    # 上限连这段最小文本都放不下：不截句子、不丢省略计数，照实标出
    absurd = render_block(result, index, phenomena=1, budgets={"single": 10, "compound": 10, "block": 10})
    assert absurd.text == capped.text and absurd.degraded == capped.degraded and not absurd.fits


def test_failed_and_empty_results_are_explicit_and_never_imply_exclusion(pm_index):
    from app.services.jiangsu_fault_reason_graph import ClueGroup

    failed_block = render_block(failed("索引未加载"), pm_index, phenomena=1)
    assert failed_block.text.startswith("诊断指引｜不可用：索引未加载。按本案证据继续研判。")
    assert failed_block.fits and failed_block.degraded == ()
    empty = retrieve_guidance(pm_index, (ClueGroup(phenomena=("phenomenon.nope",)),))
    empty_block = render_block(empty, pm_index, phenomena=1)
    assert "不表示已排除任何故障" in empty_block.text and "现象 phenomenon.nope 未登记" in empty_block.text


def test_unknown_condition_gaps_stay_visible_in_the_block(pm_index):
    from app.services.jiangsu_fault_reason_graph import ClueGroup

    unknown = retrieve_guidance(pm_index, (ClueGroup(phenomena=("phenomenon.pm.high",)),))
    block = render_block(unknown, pm_index, phenomena=1)
    assert "待定解释：真实环境变化 需要已知因子、采样异常 需要已知因子。" in block.text   # 缺口按稳定顺序
    assert len(block.included_causes) == 1      # 专属路径没有命中，只给通用路径


def test_render_is_deterministic(pm_result, pm_index):
    first = render_block(pm_result, pm_index, phenomena=2)
    assert first.text == render_block(pm_result, pm_index, phenomena=2).text
    assert first.limit == 600 and first.budget_class == "compound"


def test_applicability_text_covers_model_and_scope_conditions():
    nodes = [
        _node("p", NodeKind.PHENOMENON), _node("c", NodeKind.CAUSE, "候选"), _node("k", NodeKind.CHECK, "检查"),
    ]
    edges = [
        _edge("e", "p", RelationKind.MAY_EXPLAIN, "c",
              condition=Condition(device_models=("5014i",), scope="station")),
        _edge("t", "c", RelationKind.CHECK, "k"),
    ]
    index = build_index(Graph(version=GraphVersion(version="t"), nodes=tuple(nodes), edges=tuple(edges)))
    from app.services.jiangsu_fault_reason_graph import ClueGroup

    result = retrieve_guidance(index, (ClueGroup(phenomena=("p",), device_model="5014i", scope="station"),))
    block = render_block(result, index, phenomena=1)
    assert "- 候选（限5014i／全站）：查检查" in block.text
