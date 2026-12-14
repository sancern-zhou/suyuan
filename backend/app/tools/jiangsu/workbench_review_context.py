"""工单审核版本的只读读取工具（工作台协作）。

按当前工单号读取正式审核结果、历史版本、版本差异与证据目录。工具只读：
不保存证据、不提交审核、不改变任何正式业务记录；历史版本只从审核记录的
不可变历史里取，缺失时明确说明，绝不用最新版本顶替。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from app.tools.base import LLMTool, ToolCategory
from app.utils.path_config import get_data_registry, is_path_within, resolve_agent_path

TASK_ID = "jiangsu_fault_work_order_review"
MAX_TEXT = 1200
MAX_ITEMS = 40
MAX_EVIDENCE_ROWS = 200

SOP_INDEX = {
    "SOP-01": {
        "title": "质控/校准/仪器测量链异常",
        "reference": "projects/jiangsu-ops/skills/fault-work-order-review/references/sop-01-qc.md",
    },
    "SOP-02": {
        "title": "监测数据与采样、供电、站房环境异常",
        "reference": "projects/jiangsu-ops/skills/fault-work-order-review/references/sop-02-env.md",
    },
    "SOP-03": {
        "title": "数据传输、平台离线与数据缺失",
        "reference": "projects/jiangsu-ops/skills/fault-work-order-review/references/sop-03-transmission.md",
    },
}


class ReviewContextConflict(ValueError):
    """请求的版本或对象与正式记录不一致。"""


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else f"{text[:limit]}…"


def _normalise_impact(items: Any) -> list[dict[str, Any]]:
    result = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        result.append({
            key: item.get(key)
            for key in ("pollutant", "decision", "start", "end", "basis")
            if item.get(key) not in (None, "")
        })
    return result[:MAX_ITEMS]


def _normalise_checks(items: Any) -> list[dict[str, Any]]:
    result = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        result.append({
            "name": item.get("name") or item.get("label") or item.get("key"),
            "result": item.get("result") or item.get("status"),
            "basis": _text(item.get("basis") or item.get("detail") or item.get("note")),
            "missing_evidence": item.get("missing_evidence") or [],
        })
    return result[:MAX_ITEMS]


def _normalise_sections(items: Any) -> list[dict[str, Any]]:
    result = []
    for section in items or []:
        if not isinstance(section, dict):
            continue
        fields = [
            {"key": field.get("key"), "label": field.get("label"), "value": _text(field.get("value"))}
            for field in section.get("fields") or []
            if isinstance(field, dict) and str(field.get("value") or "").strip()
        ]
        if fields:
            result.append({"title": section.get("title"), "fields": fields[:MAX_ITEMS]})
    return result[:12]


def _version_entry(record: dict[str, Any], *, is_current: bool) -> dict[str, Any]:
    human = record.get("human_decision") if isinstance(record.get("human_decision"), dict) else {}
    return {
        "version": record.get("version"),
        "is_current": is_current,
        "review_id": record.get("review_id"),
        "status": record.get("status"),
        "decision": record.get("decision"),
        "comment": _text(record.get("comment")),
        "updated_at": record.get("updated_at"),
        "review_basis": list(record.get("review_basis") or [])[:MAX_ITEMS],
        "data_impact": _normalise_impact(record.get("data_impact")),
        "human_decision": (
            {
                "action": human.get("action"),
                "verdict": human.get("verdict"),
                "scope": human.get("scope"),
                "comment": _text(human.get("comment")),
                "actor": (human.get("actor") or {}).get("username"),
                "occurred_at": human.get("occurred_at"),
            }
            if human else None
        ),
        "rerun": (
            {
                "event_id": human.get("rerun_event_id"),
                "error": human.get("rerun_error"),
            }
            if human.get("rerun_event_id") or human.get("rerun_error")
            else None
        ),
    }


def _version_records(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Current version plus its immutable history, newest first."""
    history = [item for item in record.get("history") or [] if isinstance(item, dict)]
    entries = [*(reversed(history)), record]
    return list(reversed(entries))


def _change(field: str, before: Any, after: Any, label: str | None = None) -> dict[str, Any] | None:
    if before == after:
        return None
    return {"field": field, "label": label or field, "from": before, "to": after}


def _resolve_sop(record: dict[str, Any]) -> dict[str, Any]:
    """Resolve the trusted SOP id from the review record; never infer one."""
    candidates = []
    for item in record.get("review_basis") or []:
        text = str(item or "").strip()
        if text in SOP_INDEX:
            candidates.append(text)
    for section in record.get("sections") or []:
        if not isinstance(section, dict):
            continue
        for field in section.get("fields") or []:
            if isinstance(field, dict) and field.get("key") == "sop_id":
                text = str(field.get("value") or "").strip()
                if text in SOP_INDEX:
                    candidates.append(text)
    resolved = candidates[0] if candidates else None
    if not resolved:
        return {
            "sop_id": None,
            "status": "missing",
            "note": "审核记录中没有可信 sop_id，不能猜测适用 SOP；请人工核对工单路由。",
        }
    return {"sop_id": resolved, "status": "matched", **SOP_INDEX[resolved]}


class JiangsuWorkOrderReviewContextTool(LLMTool):
    wants_context = True

    def __init__(self) -> None:
        super().__init__(
            name="jiangsu_fetch_work_order_review_context",
            description=(
                "按工单号读取正式审核结果、历史版本、版本差异、人工反馈与证据目录。"
                "只读：不保存证据、不提交审核、不改变任何正式业务记录。"
            ),
            category=ToolCategory.QUERY,
            function_schema={
                "name": "jiangsu_fetch_work_order_review_context",
                "description": (
                    "读取江苏故障工单审核事实：当前审核版本、指定历史版本、两版差异和证据目录。"
                    "用户问“上一版为什么退回”“这版改了什么”“依据哪些证据”“当前审核意见是什么”时调用。"
                    "工作台对话轮次默认取 work_item.subject_id；不要让用户提供工单号。"
                    "历史版本缺失、证据包不可定位或页面版本落后时，工具会明确返回，不会用最新版顶替。"
                    "只读，不提交审核、不改证据、不把工作台对话当作正式执行会话。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "working_order_code": {
                            "type": "string",
                            "description": "完整故障工单号；工作台内省略，默认取当前工作项",
                        },
                        "review_version": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "要读取的历史审核版本；省略时读当前版本",
                        },
                        "include_evidence": {
                            "type": "boolean",
                            "description": "是否返回证据目录（来源、状态、记录数、文件引用），默认 true",
                        },
                        "include_diff": {
                            "type": "boolean",
                            "description": "是否返回所选版本与上一版本的差异，默认在指定版本时为 true",
                        },
                        "evidence_source": {
                            "type": "string",
                            "description": "需要读取明细的证据来源名（如 work_order、station_hour、qc）",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 1000,
                            "description": "明细或差异列表的最大条数，默认 200",
                        },
                    },
                    "required": [],
                },
            },
        )

    async def execute(
        self,
        context=None,
        working_order_code: str | None = None,
        review_version: int | None = None,
        include_evidence: bool = True,
        include_diff: bool | None = None,
        evidence_source: str | None = None,
        limit: int = MAX_EVIDENCE_ROWS,
        **_: Any,
    ) -> dict[str, Any]:
        metadata = getattr(context, "runtime_metadata", {}) or {}
        work_item = metadata.get("work_item") or {}
        trusted_code = str(work_item.get("subject_id") or "").strip()
        code = str(working_order_code or trusted_code).strip()
        if not code:
            return _failed("需要工单号；工作台对话应随消息带上当前工作项。")
        if trusted_code and str(code) != trusted_code:
            return _failed(
                f"请求的工单 {code} 与当前工作项 {trusted_code} 不一致；"
                "切换对象后必须重新取证，不能沿用上一张工单的结论。"
            )

        from app.services import task_review
        from app.services import jiangsu_work_order_review as orders
        from app.services import jiangsu_work_order_review_workbench as workbench

        entry: dict[str, Any] = {}
        index: dict[str, Any] = {}
        package_available = False
        try:
            entry = await asyncio.to_thread(orders.get_order_entry, code)
            package_available = True
        except (KeyError, OSError, ValueError):
            entry = {}

        # Load current review by stable candidate ids even when the evidence
        # package is missing: "no review" and "no package" are different facts.
        candidate_ids = []
        if entry.get("review_id"):
            candidate_ids.append(entry["review_id"])
        candidate_ids.append(workbench.review_id_for(code))
        records = await asyncio.to_thread(
            task_review.load_reviews, list(dict.fromkeys(candidate_ids))
        )
        record = None
        for review_id in candidate_ids:
            candidate = records.get(review_id)
            if (
                candidate
                and candidate.get("subject_id") == code
                and candidate.get("category") == "工单审核"
            ):
                record = candidate
                break

        data: dict[str, Any] = {
            "working_order_code": code,
            "package_available": package_available,
            "review_available": record is not None,
            "current_version": (record or {}).get("version"),
            "review_id": (record or {}).get("review_id"),
            "versions": [],
            "selected_version": None,
            "selected": None,
            "sop": None,
            "evidence": None,
            "evidence_detail": None,
            "evidence_traceable": None,
            "page_version": None,
            "diff": None,
            "refresh_required": False,
            "notes": [],
        }

        if not package_available:
            data["notes"].append(
                "该工单尚无正式审核证据包。可以基于已有工作项问答，但不能控制证据视图，"
                "也不能把会话补查结果当作正式证据。"
            )
        if record is None:
            data["notes"].append(
                "该工单尚无正式审核结果；不能把历史对话或会话补查当作正式结论。"
            )
        else:
            versions = _version_records(record)
            data["versions"] = [
                _version_entry(item, is_current=item is record) for item in versions
            ]
            target = record
            if review_version is not None:
                target = next(
                    (item for item in versions if int(item.get("version") or 0) == int(review_version)),
                    None,
                )
                if target is None:
                    data["selected_version"] = review_version
                    data["notes"].append(
                        f"审核记录中没有版本 {review_version}；历史可能已截断。"
                        "没有用当前版本替代，请核对版本号。"
                    )
                    return _ok(code, data, "请求的历史版本不存在，未用当前版本替代。")
            data["selected_version"] = target.get("version")
            data["selected"] = _version_entry(target, is_current=target is record)
            data["selected"]["evidence_refs"] = [
                {"label": item.get("label"), "path": item.get("path")}
                for item in target.get("evidence") or []
                if isinstance(item, dict) and item.get("path")
            ][:MAX_ITEMS]
            data["sop"] = _resolve_sop(target)
            if data["sop"].get("status") != "matched" and data["sop"].get("note"):
                data["notes"].append(data["sop"]["note"])
            provide_diff = include_diff if include_diff is not None else review_version is not None
            if provide_diff:
                position = versions.index(target)
                previous = versions[position + 1] if position + 1 < len(versions) else None
                data["diff"] = _diff(target, previous)
                if previous is None:
                    data["notes"].append("所选版本没有更早的历史版本，无法列出差异。")

        # Page version vs server version: a stale page must refresh instead of
        # carrying an old draft/version into the current answer.  The trusted
        # view.version string is "<review_id>:<version>:<state>".
        trusted_review_id = str(work_item.get("review_id") or "")
        trusted_view = work_item.get("view") if isinstance(work_item.get("view"), dict) else {}
        version_parts = str(trusted_view.get("version") or "").split(":")
        page_review_id = page_version = None
        if len(version_parts) == 3 and version_parts[1].isdigit():
            page_review_id, page_version = version_parts[0], int(version_parts[1])
        if record:
            data["page_version"] = page_version
            data["current_version"] = record.get("version")
            stale_review = bool(
                trusted_review_id and str(record.get("review_id"))
                and trusted_review_id != str(record.get("review_id"))
            ) or bool(
                page_review_id and str(record.get("review_id"))
                and page_review_id != str(record.get("review_id"))
            )
            stale_version = bool(
                page_version and record.get("version") and page_version != record.get("version")
            )
            if stale_review or stale_version:
                data["refresh_required"] = True
                data["notes"].append(
                    "页面停留的审核版本落后于服务端当前版本；已暂停旧页面带入草稿，"
                    "请刷新工作台后再继续（历史版本仍可只读查看）。"
                )

        if include_evidence and package_available:
            data["evidence"] = await asyncio.to_thread(self._evidence_catalog, code)
            data["evidence"]["index_path"] = entry.get("index_path")
            data["evidence"]["status"] = entry.get("status")
            data["evidence"]["collected_at"] = entry.get("collected_at")
            if data.get("selected_version") is not None and record is not None:
                selected_is_current = data["selected_version"] == record.get("version")
                data["evidence"]["version_scope"] = {
                    "selected_version": data["selected_version"],
                    "is_current": selected_is_current,
                    "catalog": "current_version" if selected_is_current else "current_package",
                }
                if not selected_is_current:
                    data["notes"].append(
                        "证据目录与索引入口属当前正式包；所选历史版本以其记录登记的"
                        "不可变证据引用为准，缺失时如实返回缺口。"
                    )
        if evidence_source:
            limit_value = max(1, min(int(limit or 200), 1000))
            selected_is_current = bool(record) and target is record
            if selected_is_current and package_available:
                try:
                    detail = await asyncio.to_thread(orders.get_order_source, code, evidence_source)
                    data["evidence_detail"] = self._bounded_source(
                        str(evidence_source), detail.get("data"), limit_value
                    )
                    data["evidence_traceable"] = True
                except KeyError:
                    names = [item.get("name") for item in (data.get("evidence") or {}).get("sources") or []]
                    data["notes"].append(
                        f"证据来源 {evidence_source} 不存在；可用来源：{'、'.join(filter(None, names)) or '无'}。"
                    )
                except (OSError, ValueError) as exc:
                    data["notes"].append(f"读取证据来源失败：{exc}")
            elif record is not None:
                # 历史版本只按该版本记录里登记的不可变证据引用解析；
                # 不可定位时如实返回缺口，绝不静默使用当前证据包替代。
                data["evidence_detail"], data["evidence_traceable"] = (
                    await self._read_version_evidence(target, evidence_source, limit_value)
                )
                if data["evidence_traceable"] is False:
                    data["notes"].append(
                        f"所选版本 v{target.get('version')} 的原始证据 {evidence_source} 不可定位；"
                        "已如实返回缺口，不使用当前证据包替代。"
                    )
            else:
                data["notes"].append(
                    f"该工单尚无审核记录，无法按版本解析证据来源 {evidence_source}。"
                )

        summary = self._summary_text(data)
        return _ok(code, data, summary, success=True)

    @staticmethod
    def _evidence_catalog(code: str) -> dict[str, Any]:
        from app.services import jiangsu_work_order_review as orders

        doc = orders.get_order(code)
        index = doc.get("index") or {}
        sources = []
        for name, source in (index.get("sources") or {}).items():
            if not isinstance(source, dict):
                continue
            sources.append({
                "name": name,
                "status": source.get("status"),
                "record_count": source.get("record_count"),
                "summary": _text(source.get("summary"), 300),
            })
        return {
            "sources": sources,
            "mark_areas": index.get("mark_areas") or [],
            "window": index.get("window") or {},
            "station": index.get("station") or {},
            "judgment": {
                key: index.get("judgment", {}).get(key)
                for key in ("review_id", "version", "decision", "decision_label", "judged_at")
                if isinstance(index.get("judgment"), dict)
            },
        }

    @staticmethod
    def _bounded_source(name: str, data: Any, limit: int) -> dict[str, Any]:
        if isinstance(data, dict):
            bounded: dict[str, Any] = {}
            for key, value in data.items():
                if isinstance(value, list):
                    bounded[key] = value[:limit]
                    if len(value) > limit:
                        bounded[f"{key}_omitted"] = len(value) - limit
                else:
                    bounded[key] = value
            return {"source": name, "data": bounded, "bounded": True}
        if isinstance(data, list):
            return {"source": name, "data": data[:limit], "bounded": True}
        return {"source": name, "data": data, "bounded": False}

    @staticmethod
    async def _read_version_evidence(record: dict[str, Any], source_name: str, limit: int):
        """Resolve one evidence source from the record's own immutable refs."""
        ref_path = None
        for item in record.get("evidence") or []:
            if not isinstance(item, dict):
                continue
            candidate = str(item.get("path") or "")
            if candidate.endswith(f"{source_name}.json") or f"/{source_name}." in candidate:
                ref_path = candidate
                break
        if not ref_path:
            return None, False
        try:
            path = resolve_agent_path(ref_path)
        except (OSError, ValueError):
            return None, False
        if not is_path_within(path, [get_data_registry()]) or not path.is_file():
            return None, False

        def _load():
            return json.loads(path.read_text(encoding="utf-8"))

        try:
            payload = await asyncio.to_thread(_load)
        except (OSError, ValueError):
            return None, False
        data = payload.get("data") if isinstance(payload, dict) else None
        detail = JiangsuWorkOrderReviewContextTool._bounded_source(source_name, data or {}, limit)
        detail["from_version"] = record.get("version")
        detail["path"] = str(item.get("path") or ref_path)
        return detail, True

    @staticmethod
    def _summary_text(data: dict[str, Any]) -> str:
        if not data.get("review_available"):
            return f"工单 {data['working_order_code']} 暂无正式审核结果。"
        selected = data.get("selected") or {}
        parts = [f"已读取工单 {data['working_order_code']} 审核版本 v{selected.get('version')}"]
        if selected.get("decision"):
            parts.append(f"（{selected['decision']}）")
        if data.get("versions"):
            parts.append(f"，共 {len(data['versions'])} 个版本")
        if data.get("diff"):
            parts.append(f"，与上一版差异 {len(data['diff'].get('changes') or [])} 处")
        if data.get("evidence"):
            parts.append(f"，证据来源 {len(data['evidence'].get('sources') or [])} 个")
        if data.get("refresh_required"):
            parts.append("；页面版本已落后，需刷新后继续")
        return "".join(parts) + "。"


def _diff(current: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    if previous is None:
        return {"previous_version": None, "changes": [], "comparable": False}
    changes = [
        _change("decision", previous.get("decision"), current.get("decision"), "审核结论"),
        _change("comment", _text(previous.get("comment")), _text(current.get("comment")), "关键原因"),
        _change("status", previous.get("status"), current.get("status"), "审核状态"),
        _change(
            "data_impact",
            _normalise_impact(previous.get("data_impact")),
            _normalise_impact(current.get("data_impact")),
            "数据影响",
        ),
        _change(
            "checks",
            _normalise_checks(previous.get("checks")),
            _normalise_checks(current.get("checks")),
            "核验项",
        ),
        _change(
            "sections",
            _normalise_sections(previous.get("sections")),
            _normalise_sections(current.get("sections")),
            "时间线",
        ),
        _change(
            "human_decision",
            (previous.get("human_decision") or {}).get("action"),
            (current.get("human_decision") or {}).get("action"),
            "人工决定",
        ),
    ]
    return {
        "previous_version": previous.get("version"),
        "current_version": current.get("version"),
        "comparable": True,
        "changes": [item for item in changes if item],
    }


def _failed(reason: str) -> dict[str, Any]:
    return {"status": "failed", "success": False, "summary": reason}


def _ok(code: str, data: dict[str, Any], summary: str, *, success: bool = True) -> dict[str, Any]:
    return {
        "status": "success" if success else "failed",
        "success": success,
        "data": data,
        "summary": summary,
    }
