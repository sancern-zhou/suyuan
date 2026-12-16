"""故障工单审核证据包持久化。

参照智能事件证据包的存储模式（jiangsu_smart_event_store）：每个工单一个内容寻址
证据目录（index.json + sources/<name>.json），manifest 只保存轻量索引行，避免把
全部证据塞进单个大 JSON。AI 研判结论（task_reviews）与人工操作（反馈/归档/退回）
回写到证据包并更新状态。
"""
from __future__ import annotations

import fcntl
import asyncio
import hashlib
import json
import re
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import structlog

from app.utils.path_config import format_agent_path, resolve_agent_path

logger = structlog.get_logger(__name__)

SCHEMA = "jiangsu_work_order_reviews/v1"
EVIDENCE_INDEX_NAME = "index.json"
SOURCE_NAME_PATTERN = re.compile(r"^[0-9A-Za-z_.-]{1,64}$")

# 工单填报"无剔除"类申报的识别模式（运维在 submitRemark 等自由文本字段声明
# 不需要剔除监测数据）。approve + 建议剔除 与此类声明同现属于结论性不一致。
_NO_EXCLUSION_DECLARATION_RE = re.compile(
    r"无异常数据剔除|无数据剔除|无需(?:数据)?剔除|不需要剔除|不用剔除|无剔除"
)

_SOURCE_ORDER = (
    "work_order", "station_hour", "station_5minute", "band", "weather",
    "alarms", "env_power", "qc", "door", "video",
)

_DECISION_STATUS = {
    "pass": "待归档",
    "approve": "待归档",
    "confirm": "待归档",
    "needs_evidence": "待补证",
    "reject": "待人工反馈",
}
_DECISION_LABELS = {
    "approve": "建议通过",
    "pass": "通过",
    "confirm": "通过",
    "reject": "建议退回",
    "needs_evidence": "需要补证",
    "needs_action": "需要处置",
}
# 人工决策已收敛为 confirm（确认归档）/ reject（退回工单）两个动作；
# complete/archive 是旧别名（服务端归一化为 confirm），仅保留兼容历史操作记录。
_HUMAN_ACTION_STATUS = {
    "confirm": "已归档",
    "complete": "已归档",
    "reject": "已退回",
    "archive": "已归档",
}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _orders_root():
    from app.utils.path_config import get_data_registry

    return (get_data_registry() / "jiangsu_work_order_reviews").resolve()


def _order_hash(code: str) -> str:
    return hashlib.sha256(str(code).encode("utf-8")).hexdigest()[:24]


def _store_path() -> Any:
    return _orders_root() / "store.json"


@contextmanager
def _store_lock():
    root = _orders_root()
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / ".store.lock"
    with open(lock_path, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


# store.json 的进程内读缓存，存 (路径, 文件版本, 清单)。清单只经 atomic_json 原子替换，
# 文件版本（inode + 大小 + mtime_ns）不变则内容不变：命中直接返回，读请求不再逐个
# 抢文件锁、重复解析几百 KB 的 JSON——工作台打开一张工单会并发读索引、8 个证据分文件
# 和若干附件，此前每个请求都排一次独占锁。
_store_cache: dict[str, tuple[Any, tuple[int, int, int], dict[str, Any]] | None] = {"entry": None}
_store_cache_guard = threading.Lock()


def _store_revision(path) -> tuple[int, int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_ino, stat.st_size, stat.st_mtime_ns)


def _read_store(path) -> dict[str, Any]:
    """读取并解析磁盘上的清单；不加锁、不读写缓存（写路径持锁时用）。"""
    if not path.exists():
        return {"schema_version": SCHEMA, "orders": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema_version": SCHEMA, "orders": {}}
    if not isinstance(payload, dict) or not isinstance(payload.get("orders"), dict):
        return {"schema_version": SCHEMA, "orders": {}}
    return payload


def _cached_store(path) -> dict[str, Any] | None:
    """缓存里存着该路径当前文件版本的清单时返回它，否则返回 None。"""
    cached = _store_cache["entry"]
    revision = _store_revision(path)
    if (cached is not None and cached[0] == path and revision is not None
            and cached[1] == revision):
        return cached[2]
    return None


def _load_store() -> dict[str, Any]:
    """读路径取清单；返回值是缓存共享的，调用方只读、不得修改。"""
    path = _store_path()
    store = _cached_store(path)
    if store is not None:
        return store
    with _store_cache_guard:
        # 同一进程里只放一个线程去读；排在后面的等它刷新完直接命中缓存，不去抢文件锁
        store = _cached_store(path)
        if store is not None:
            return store
        with _store_lock():
            store = _read_store(path)
            revision = _store_revision(path)
        # 空结果不进缓存（读失败时 _read_store 也返回空清单，不能让它顶掉好数据）
        if revision is not None and store.get("orders"):
            _store_cache["entry"] = (path, revision, store)
        return store


def _save_store(store: dict[str, Any]) -> None:
    from app.services.jiangsu_smart_event_store import atomic_json

    atomic_json(_store_path(), store)
    _store_cache["entry"] = None


def _normalise_sources(sources: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    normalised: dict[str, dict[str, Any]] = {}
    for name, payload in (sources or {}).items():
        key = str(name or "").strip()
        if not key or not SOURCE_NAME_PATTERN.match(key) or not isinstance(payload, dict):
            continue
        entry = {k: v for k, v in payload.items() if k != "data"}
        entry["record_count"] = int(payload.get("record_count") or 0)
        if "data" in payload:
            entry["data"] = payload["data"]
        normalised[key] = entry
    for name in _SOURCE_ORDER:
        normalised.setdefault(name, {"status": "skipped", "record_count": 0, "summary": "未采集"})
    return normalised


def _entry_from_package(package: dict[str, Any], index_path: Any) -> dict[str, Any]:
    sources = package.get("sources") if isinstance(package.get("sources"), dict) else {}
    return {
        "working_order_code": package.get("working_order_code"),
        "title": package.get("title"),
        "site_name": package.get("site_name"),
        "site_id": package.get("site_id"),
        "pollutant": package.get("pollutant"),
        "window_start": package.get("window", {}).get("start_time") if isinstance(package.get("window"), dict) else None,
        "window_end": package.get("window", {}).get("end_time") if isinstance(package.get("window"), dict) else None,
        "status": package.get("status") or "待审核",
        "decision": package.get("judgment", {}).get("decision") if isinstance(package.get("judgment"), dict) else None,
        "review_id": package.get("judgment", {}).get("review_id") if isinstance(package.get("judgment"), dict) else None,
        "collected_at": package.get("collected_at"),
        "updated_at": package.get("updated_at") or _now(),
        "source_counts": {
            name: int((source or {}).get("record_count") or 0)
            for name, source in sources.items()
        },
        "operations_count": len(package.get("operations") or []),
        "index_path": format_agent_path(index_path),
    }


def _write_package(package: dict[str, Any]) -> dict[str, Any]:
    """内容寻址落盘证据包，返回 (manifest 行, index 路径, 各 source 文件路径)。"""
    from app.services.jiangsu_smart_event_store import write_package_dir

    folder = _orders_root() / "orders" / _order_hash(str(package.get("working_order_code")))
    index_path = write_package_dir(folder, package)
    sources_dir = index_path.parent / "sources"
    source_files = {
        name: format_agent_path(sources_dir / f"{name}.json")
        for name in (package.get("sources") or {})
        if (sources_dir / f"{name}.json").exists()
    }
    entry = _entry_from_package(package, index_path)
    entry["source_files"] = source_files
    return entry


def _read_package(entry: dict[str, Any]) -> dict[str, Any]:
    from app.services.jiangsu_smart_event_store import read_package_file

    index_path = resolve_agent_path(entry.get("index_path"))
    if not index_path.exists():
        return {}
    return read_package_file(index_path)


def save_evidence(package: dict[str, Any]) -> dict[str, Any]:
    """采集完成后保存证据包；已有人工状态时不回退状态。"""
    code = str(package.get("working_order_code") or "").strip()
    if not code:
        raise ValueError("证据包缺少 working_order_code")
    package = dict(package)
    package["working_order_code"] = code
    package["schema_version"] = SCHEMA
    supplied_sources = package.get("sources") or {}
    minute_source_supplied = "station_5minute" in supplied_sources
    package["sources"] = _normalise_sources(supplied_sources)
    package.setdefault("collected_at", _now())
    package.setdefault("operations", [])
    with _store_lock():
        # 写路径持锁读磁盘上的最新清单，不走读缓存（缓存可能落后于其他进程的写入）
        store = _read_store(_store_path())
        previous = store["orders"].get(code) or {}
        previous_package = _read_package(previous) if previous else {}
        # 重新采集保留既有 AI/人工状态与操作记录（存于上一个证据包），只刷新证据数据。
        if previous_package:
            # 小时补查工具不采集分钟源；未提供与明确采集失败是不同状态。
            previous_minute = (previous_package.get("sources") or {}).get("station_5minute")
            if not minute_source_supplied and previous_minute is not None:
                package["sources"]["station_5minute"] = previous_minute
            for key in ("judgment", "operations"):
                if previous_package.get(key) is not None:
                    package[key] = previous_package[key]
        previous_status = previous.get("status")
        if previous_status:
            package["status"] = previous_status
        if not package.get("status"):
            package["status"] = "待审核"
        package["updated_at"] = _now()
        entry = _write_package(package)
        _retain_review_pointer(previous, entry)
        store["orders"][code] = entry
        _save_store(store)
    return entry


def _retain_review_pointer(previous: dict[str, Any], entry: dict[str, Any]) -> None:
    if previous.get("review_id"):
        entry.update(review_id=previous["review_id"], decision=previous.get("decision"))


def link_review(code: str, record: dict[str, Any]) -> None:
    """Publish the current review pointer without rewriting any evidence."""
    with _store_lock():
        store = _read_store(_store_path())
        entry = store["orders"][code]
        binding = {"review_id": record["review_id"], "decision": record["decision"], "status": "待人工反馈"}
        if any(entry.get(key) != value for key, value in binding.items()):
            entry.update(binding, updated_at=_now())
            _save_store(store)


def _persist_package_update(code: str, mutate, *, replace_review: bool = False) -> dict[str, Any]:
    with _store_lock():
        store = _read_store(_store_path())
        entry = store["orders"].get(code)
        if not entry:
            raise KeyError(code)
        package = _read_package(entry)
        if not package:
            raise KeyError(code)
        mutate(package)
        package["updated_at"] = _now()
        new_entry = _write_package(package)
        if not replace_review:
            _retain_review_pointer(entry, new_entry)
        store["orders"][code] = new_entry
        _save_store(store)
        return new_entry


def update_evidence_source(code: str, name: str, source: dict[str, Any]) -> dict[str, Any]:
    """只升级一个证据分文件，保留当前研判、人工状态和其余来源。"""
    if not SOURCE_NAME_PATTERN.match(str(name or "")):
        raise ValueError("无效的证据来源名称")
    if not isinstance(source, dict):
        raise ValueError("证据来源必须为对象")

    def mutate(package: dict[str, Any]) -> None:
        package.setdefault("sources", {})[name] = source

    return _persist_package_update(str(code or "").strip(), mutate)


def attach_judgment(code: str, review: dict[str, Any]) -> dict[str, Any]:
    """AI 研判提交（submit_task_review）后回写证据包。"""

    def mutate(package: dict[str, Any]) -> None:
        submission = review.get("submission") if isinstance(review.get("submission"), dict) else review
        package["judgment"] = {
            "review_id": review.get("review_id"),
            "version": review.get("version"),
            "decision": submission.get("decision"),
            "decision_label": submission.get("decision_label"),
            "comment": submission.get("comment"),
            "data_impact": submission.get("data_impact") or [],
            "checks": submission.get("checks") or [],
            # sections 是 AI 的时间线结论梳理（站点与设备/故障事实/处置/恢复与复测/质控…），
            # 工单审核工作台据此渲染"事件脉络"卡片；标题由模型生成，前端按关键词模糊对应证据节。
            "sections": submission.get("sections") or [],
            "review_basis": submission.get("review_basis") or [],
            "title": review.get("title"),
            "summary": review.get("summary"),
            "judged_at": review.get("updated_at") or _now(),
        }
        decision = str(submission.get("decision") or "").lower()
        package["status"] = _DECISION_STATUS.get(decision, "待归档")
        package["judgment"]["decision_label"] = (submission.get("decision_label")
                                                 or _DECISION_LABELS.get(decision))
        # 剔除建议 → 图表标注区间：工单审核工作台的时序图按 mark_areas 高亮。
        package["mark_areas"] = _mark_areas_from_data_impact(submission.get("data_impact"))

    return _persist_package_update(code, mutate, replace_review=True)


def _mark_areas_from_data_impact(data_impact: Any) -> list[dict[str, Any]]:
    """剔除类数据影响（partial_exclude/exclude 且带区间）→ 图表标注区间。"""
    areas: list[dict[str, Any]] = []
    for item in data_impact or []:
        if not isinstance(item, dict):
            continue
        decision = str(item.get("decision") or "").lower()
        if decision not in {"partial_exclude", "exclude"}:
            continue
        start, end = item.get("start"), item.get("end")
        if not start or not end:
            continue
        pollutant = str(item.get("pollutant") or "").strip().upper()
        area = {
            "name": f"{pollutant}剔除区间" if pollutant else "剔除区间",
            "start": _compact_time_text(start),
            "end": _compact_time_text(end),
        }
        # pollutant 供工作台按污染物曲线颜色着色标注、并按 extra_points 补画曲线
        if pollutant:
            area["pollutant"] = pollutant
        areas.append(area)
    return areas


def _compact_time_text(value: Any) -> str:
    text = str(value)
    return text.replace("T", " ")[:19] if len(text) >= 19 else text


def has_order(code: str) -> bool:
    """工作台是否已有该工单的证据包条目（submit_task_review 决定是否发 ui_command）。"""
    key = str(code or "").strip()
    if not key:
        return False
    return key in _load_store()["orders"]


def apply_human_decision(review: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    """人工审核决策（task_reviews.decide_review）后回写证据包。"""
    code = str(review.get("subject_id") or "").strip()
    action = str(decision.get("action") or "").lower()

    def mutate(package: dict[str, Any]) -> None:
        package["status"] = _HUMAN_ACTION_STATUS.get(action, package.get("status") or "待审核")
        package.setdefault("operations", []).append({
            "action": action,
            "label": {"confirm": "归档", "reject": "退回"}.get(action, action),
            "comment": decision.get("comment") or "",
            "actor": decision.get("actor"),
            "at": _now(),
            "source": "task_review_decision",
        })

    entry = _persist_package_update(code, mutate) if code else {}
    _sync_platform_decision(code, action, decision)
    return entry


def _sync_platform_decision(code: str, action: str, decision: dict[str, Any]) -> None:
    """把人工决策同步到运维平台工单流转；结果回写证据包操作记录，失败不阻断。

    confirm/complete → 平台审核节点通过（工单闭环）；reject → 平台打回上一节点。
    start_disposal 无对应平台动作，仅本地状态。
    """
    if not code or action not in {"confirm", "complete", "reject"}:
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        logger.warning("platform_writeback_skipped_in_running_loop",
                       work_order_code=code, action=action)
        return
    from app.tools.jiangsu.platform_workflow import (
        platform_sync_result_operation,
        submit_review_decision,
    )

    async def _run() -> dict[str, Any]:
        return await submit_review_decision(
            code, action=action, approved=action != "reject",
            comment=str(decision.get("comment") or ""),
        )

    try:
        result = asyncio.run(_run())
    except Exception as exc:
        logger.warning("platform_writeback_hook_failed", work_order_code=code,
                       action=action, error=str(exc))
        return
    operation = platform_sync_result_operation(result)
    if operation is None:
        return

    def record_sync(package: dict[str, Any]) -> None:
        package.setdefault("operations", []).append(operation)

    try:
        _persist_package_update(code, record_sync)
    except KeyError:
        logger.debug("work_order_review_package_missing_for_platform_sync", work_order_code=code)


def record_operation(code: str, action: str, comment: str = "", actor: dict[str, Any] | None = None,
                     *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """记录用户在审核工作台执行的操作（反馈/归档/退回等）。"""
    action = str(action or "").strip().lower()
    if action not in {"feedback", "archive", "reject", "reopen"}:
        raise ValueError(f"不支持的操作：{action}")

    def mutate(package: dict[str, Any]) -> None:
        package.setdefault("operations", []).append({
            "action": action,
            "label": {"feedback": "反馈", "archive": "归档", "reject": "退回", "reopen": "重新打开"}[action],
            "comment": str(comment or "")[:2000],
            "actor": actor or {},
            "at": _now(),
            "source": "review_workspace",
            **(extra or {}),
        })
        if action in _HUMAN_ACTION_STATUS:
            package["status"] = _HUMAN_ACTION_STATUS[action]
        elif action == "feedback" and not package.get("judgment"):
            package["status"] = "待审核"

    return _persist_package_update(code, mutate)


def list_orders(limit: int | None = 50, offset: int = 0, status: str | None = None,
                keyword: str | None = None, start_date: str | None = None,
                end_date: str | None = None) -> dict[str, Any]:
    entries = list(_load_store()["orders"].values())
    keyword_text = str(keyword or "").strip().casefold()
    start_day = str(start_date or "").strip() or None
    end_day = str(end_date or "").strip() or None
    rows = []
    for entry in entries:
        if status and entry.get("status") != status:
            continue
        if keyword_text:
            haystack = " ".join(str(entry.get(key) or "") for key in
                                ("working_order_code", "title", "site_name", "pollutant")).casefold()
            if keyword_text not in haystack:
                continue
        if start_day or end_day:
            # 按故障日期过滤：取故障窗口开始时间的本地日期（YYYY-MM-DD），
            # 缺窗口的工单回退到取证时间；无任何时间信息的工单不命中日期筛选。
            reference_day = str(entry.get("window_start") or entry.get("collected_at") or "")[:10]
            if not reference_day:
                continue
            if start_day and reference_day < start_day:
                continue
            if end_day and reference_day > end_day:
                continue
        rows.append(entry)
    rows.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    total = len(rows)
    end = None if limit is None else offset + limit
    return {"orders": rows[offset:end], "total": total,
            "statuses": sorted({str(entry.get("status") or "") for entry in entries if entry.get("status")})}


def get_order_entry(code: str) -> dict[str, Any]:
    entry = _load_store()["orders"].get(str(code or "").strip())
    if not entry:
        raise KeyError(code)
    return dict(entry)


def get_order(code: str) -> dict[str, Any]:
    entry = get_order_entry(code)
    index_path = resolve_agent_path(entry.get("index_path"))
    # 详情只返回索引（来源明细由 sources 接口按需读取），只读 index.json：
    # 此前经 _read_package 把 8 个分文件全部读进来再丢掉 data，质控分文件单个可达 MB 级。
    package = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    index = {k: v for k, v in package.items() if k != "sources"}
    index["sources"] = {
        name: {k: v for k, v in (source or {}).items() if k != "data"}
        for name, source in (package.get("sources") or {}).items()
    }
    return {"entry": {k: v for k, v in entry.items() if k != "source_files"}, "index": index}


def get_order_source(code: str, name: str) -> dict[str, Any]:
    name = str(name or "").strip()
    if not SOURCE_NAME_PATTERN.match(name):
        raise ValueError("无效的来源名称")
    entry = _load_store()["orders"].get(str(code or "").strip())
    if not entry:
        raise KeyError(code)
    source_path = resolve_agent_path(entry.get("index_path")).parent / "sources" / f"{name}.json"
    if not source_path.exists():
        raise KeyError(f"{code}/{name}")
    payload = json.loads(source_path.read_text(encoding="utf-8"))
    return {"source": name, "data": payload.get("data"),
            "meta": {k: v for k, v in payload.items() if k != "data"}}


def validate_removal_declaration_consistency(
    submission: dict[str, Any], *, work_order: dict[str, Any] | None = None,
) -> None:
    """工单审核结论语义硬约束：通过=工单整体成立，含剔除申报一致。

    工单填报"无异常数据剔除/无需剔除"类声明、而 AI 结论同时建议剔除
    （partial_exclude/exclude）时，剔除申报与核定数据处置结论性不一致，
    拒绝以 approve 提交，必须改为 reject 退回运维修正申报后重报。
    证据包尚未采集或读取失败时不拦截（交由 SOP 语义约束与人工确认闸门）。
    """
    if str(submission.get("decision") or "") != "approve":
        return
    if not any(item.get("decision") in {"partial_exclude", "exclude"}
               for item in submission.get("data_impact") or []):
        return
    code = str(submission.get("subject_id") or "").strip()
    if not code:
        return
    if work_order is None:
        try:
            work_order = get_order_source(code, "work_order").get("data") or {}
        except KeyError:
            return
        except (OSError, ValueError) as exc:
            logger.debug("removal_declaration_check_skipped", work_order_code=code, error=str(exc))
            return
    hits: list[str] = []

    def _collect(value: Any) -> None:
        if isinstance(value, dict):
            for child in value.values():
                _collect(child)
        elif isinstance(value, list):
            for child in value:
                _collect(child)
        elif isinstance(value, str) and _NO_EXCLUSION_DECLARATION_RE.search(value):
            hits.append(value)

    _collect(work_order)
    if hits:
        raise ValueError(
            "工单填报了「无异常数据剔除/无需剔除」类申报，而本次结论建议剔除监测数据："
            "剔除申报与核定数据处置不一致，不得建议通过归档。"
            "请将 decision 改为 reject（退回运维修正剔除申报），"
            "并在 comment 中写明工单申报与核定剔除区间的对照。"
        )


def sync_review_record(review: dict[str, Any], decision: dict[str, Any] | None = None) -> None:
    """task_review 生命周期钩子：AI 提交或人工决策后同步审核包。

    由 task_review.submit_review / decide_review 调用；异常由调用方隔离，
    不阻断审核主流程。
    """
    code = str(review.get("subject_id") or "").strip()
    if not code:
        return
    if decision is None:
        attach_judgment(code, review)
    else:
        apply_human_decision(review, decision)
