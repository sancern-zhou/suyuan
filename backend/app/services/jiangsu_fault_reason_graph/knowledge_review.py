"""离线审核视图：按关系 ID 附加项目证据，不改图谱、状态或生产索引。"""
from __future__ import annotations

from .model import Graph, ReviewStatus, SourceKind
from .retrieve import ClueGroup, Verdict, match
from .validate import validate_graph


ORIGINS = {"observation": "本地运行记录", "work_order_batch": "本地工单"}


def validate_local_package(graph: Graph, local: dict, *, project: str, repository: bool = False) -> None:
    """只校验结构与归属。现场须另核实绑定有效期、证据和脱敏。"""
    if not isinstance(local, dict) or set(local) != {"project", "model", "model_digest", "records"}:
        raise ValueError("本地包字段错误")
    if not project.strip() or local["project"] != project or not isinstance(local["records"], list):
        raise ValueError("项目或记录列表错误")
    if local["model_digest"] != graph.version.content_digest or graph.content_digest() != local["model_digest"]:
        raise ValueError("型号包版本变化，须重新核对本地关系")
    model = local["model"]
    if not isinstance(model, str) or not model.strip() or not graph.edges or any(
        edge.condition.device_models != (model,) for edge in graph.edges
    ):
        raise ValueError("须绑定单一匹配型号")
    ids = {edge.id for edge in graph.edges}
    seen = set()
    for item in local["records"]:
        fields = {"edge_id", "level", "kind", "ref", "status", "text"}
        if not isinstance(item, dict) or item.get("level") not in ("model", "device"):
            raise ValueError("仅允许型号或设备")
        if item["level"] == "device":
            if repository:
                raise ValueError("设备记录只留在现场")
            fields.add("device_id")
        if set(item) != fields or any(
            not isinstance(v, str) or not v.strip() or v != v.strip() for v in item.values()
        ):
            raise ValueError("本地记录字段错误或缺失")
        if item["edge_id"] not in ids or item["kind"] not in ORIGINS or item["status"] not in ("draft", "revoked"):
            raise ValueError("未知关系、来源或不允许的状态")
        key = (item["edge_id"], item.get("device_id"), item["ref"])
        if key in seen:
            raise ValueError("同一依据重复或状态冲突")
        seen.add(key)


def review_relations(graph: Graph, group: ClueGroup, *, project: str,
                     local: dict | None = None, device_id: str | None = None) -> list[dict]:
    """project 来自审核任务，device_id 为项目内唯一设备档案键，禁止使用站点或型号代替。"""
    if not isinstance(project, str) or not project.strip():
        raise ValueError("缺少审核项目")
    if validate_graph(graph) or graph.version.content_digest != graph.content_digest():
        raise ValueError("型号图谱校验失败")
    names = {n.id: n.name for n in graph.nodes}
    rows = {}
    for edge in graph.edges:
        if edge.status == ReviewStatus.REVOKED or match(edge, group)[0] != Verdict.APPLY:
            continue
        ref = edge.source_ref
        if not ref or ref.kind != SourceKind.MANUFACTURER_MANUAL or not ref.ref.strip():
            raise ValueError("型号包缺少手册定位")
        rows[edge.id] = {
            "id": edge.id, "source": edge.source, "target": edge.target,
            "relation": str(edge.kind), "name": names[edge.target],
            "sources": [{"level": "型号", "origin": "厂家手册", "ref": ref.ref,
                         "status": str(edge.status), "text": edge.note}],
        }
    # 只展示本次现象能到达的候选及其下游关系。
    causes = {r["target"] for r in rows.values()
              if r["relation"] == "may_explain" and r["source"] in group.phenomena}
    rows = {key: r for key, r in rows.items() if r["source"] in group.phenomena or r["source"] in causes}
    if local is None:
        return list(rows.values())
    if not isinstance(local, dict):
        raise ValueError("本地包格式错误")
    if local.get("project") != project or local.get("model") != group.device_model:
        return list(rows.values())
    validate_local_package(graph, local, project=project)
    for item in local["records"]:
        key = item["edge_id"]
        level = item["level"]
        if item["status"] == "revoked" or (level == "device" and item["device_id"] != device_id):
            continue
        if key in rows:
            rows[key]["sources"].append({
                "level": "设备" if level == "device" else "型号", "origin": ORIGINS[item["kind"]],
                "ref": item["ref"], "status": item["status"], "text": item["text"],
            })
    return list(rows.values())


def review_overview(rows: list[dict]) -> list[dict]:
    """仅对同一次 review_relations 的已隔离结果做摘要，按关系 ID 回看原文。"""
    overview = []
    for row in rows:
        if row["relation"] != "may_explain":
            continue
        checks = [r for r in rows if r["source"] == row["target"] and r["relation"] == "check"]
        overview.append({
            "phenomenon": row["source"],
            "candidate": row["name"],
            "id": row["id"],
            "manual": row["sources"][0],
            "checks": [r["id"] for r in checks],
            "local": [{"id": r["id"], **source} for r in [row, *checks]
                      for source in r["sources"][1:]],
        })
    return overview
