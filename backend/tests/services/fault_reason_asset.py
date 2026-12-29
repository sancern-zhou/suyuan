"""诊断图谱测试共用的合成知识资产。

合成样例只用于验证机制（发布闸门、冻结、检索），不代表任何已发布知识。
阴影测试与派发链测试共用同一份构造，保证"真实资产加载 + 派发快照"的用例走同一实现。
"""
from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

from app.services.jiangsu_fault_reason_graph import (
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
    graph_to_dict,
)

REF = SourceRef(kind=SourceKind.EXPERT_AUTHORED, ref="review-1", cutoff="2026-12-28")
SYN = SourceRef(kind=SourceKind.SYNTHETIC, ref="t", cutoff="2026-12-28")
PUB = ReviewStatus.PUBLISHED

ASSET_NAME = "kg.json"

MAPPING = {
    "version": "map-test",
    "status": "draft",
    "rules": [
        {"rule": "监测数据实时报警", "call_type": "RealTimeAlarm", "factors": ["PM10", "PM2.5"],
         "phenomenon": "phenomenon.pm.high"},
        {"rule": "断数报警", "call_type": "BreakNumber", "phenomenon": "phenomenon.data.offline"},
        {"rule": "偏差报警", "phenomenon": None},
    ],
}


def node(node_id: str, kind: NodeKind, name: str | None = None) -> Node:
    return Node(id=node_id, kind=kind, name=name or node_id)


def edge(edge_id: str, source: str, kind: RelationKind, target: str, ref=REF, **kw) -> Edge:
    return Edge(id=edge_id, source=source, kind=kind, target=target, source_ref=ref, status=PUB, **kw)


def asset_graph(*, released: bool = False, instrument_name: str = "仪器或传输异常") -> Graph:
    """一图两因一检查：PM10 高值可由环境变化或仪器异常解释；``released`` 决定是否过发布闸门。"""
    graph = Graph(
        version=GraphVersion(version="t-1"),
        nodes=(
            node("phenomenon.pm.high", NodeKind.PHENOMENON, "颗粒物高值"),
            node("phenomenon.data.offline", NodeKind.PHENOMENON, "断数"),
            node("cause.env_change", NodeKind.CAUSE, "真实环境变化"),
            node("cause.instrument", NodeKind.CAUSE, instrument_name),
            node("check.neighbors", NodeKind.CHECK, "比对邻站"),
            node("check.local", NodeKind.CHECK, "比对本地与平台读数"),
        ),
        edges=(
            edge("e.env", "phenomenon.pm.high", RelationKind.MAY_EXPLAIN, "cause.env_change",
                 condition=Condition(factors=("PM10", "PM2.5"))),
            edge("e.env.check", "cause.env_change", RelationKind.CHECK, "check.neighbors"),
            edge("e.inst", "phenomenon.pm.high", RelationKind.MAY_EXPLAIN, "cause.instrument"),
            edge("e.inst.check", "cause.instrument", RelationKind.CHECK, "check.local"),
        ),
    )
    if not released:
        return graph
    return replace(graph, version=replace(
        graph.version, release_status=ReleaseStatus.PUBLISHED,
        content_digest=graph.content_digest(), review_ref="review-1"))


def graph_folder(project_root: Path) -> Path:
    return Path(project_root) / "projects" / "jiangsu-ops" / "fault_reason_graph"


def write_asset(project_root: Path, *, released: bool = False, mapping: dict | None = None,
                name: str = ASSET_NAME, instrument_name: str = "仪器或传输异常") -> Path:
    """把合成资产与映射表写进临时项目根；``project_root`` 随后传给 load_asset / run_shadow。"""
    folder = graph_folder(project_root)
    folder.mkdir(parents=True)
    (folder / name).write_text(
        json.dumps(graph_to_dict(asset_graph(released=released, instrument_name=instrument_name)),
                   ensure_ascii=False), encoding="utf-8")
    from app.services.jiangsu_fault_reason_graph import shadow as sh

    (folder / sh.MAPPING_FILE).write_text(json.dumps(mapping or MAPPING, ensure_ascii=False), encoding="utf-8")
    return folder


def publish_v2(project_root: Path, *, name: str = ASSET_NAME) -> str:
    """把临时资产换成另一版**已发布**资产（候选名改变 → 内容摘要变化），返回新摘要。

    进程内索引缓存按（路径、mtime、大小）命中：改写后把 mtime 拨快一秒，确保重新加载。
    """
    path = graph_folder(project_root) / name
    graph = asset_graph(released=True, instrument_name="仪器异常（新版）")
    path.write_text(json.dumps(graph_to_dict(graph), ensure_ascii=False), encoding="utf-8")
    stamp = path.stat().st_mtime_ns + 10 ** 9
    os.utime(path, ns=(stamp, stamp))
    return graph.version.content_digest
