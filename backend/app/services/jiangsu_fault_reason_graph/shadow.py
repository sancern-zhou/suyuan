"""阶段 B 影子预检索：派发前算一次，只记录，不注入。

影子结果写两处——派发快照里的独立块（``diagnostic_guidance``）和影子目录下的一次一文件。
两者都不进 TaskEvent 的 payload 与属性，模型看不到；关闭开关后派发行为与原来逐字节相同。
任何失败只记录原因，不拦派发。

资产加载与文件读写都是同步 IO，异步入口统一经 ``asyncio.to_thread``。索引按
（资产路径、修改时间、大小、是否允许未发布）缓存在进程内：Index 不可变，可跨协程共享。
影子默认只接受已发布版本；开发期要对草稿或合成样例跑影子，必须显式打开
``fault_reason_graph_shadow_allow_unreleased``，此时每条记录都带 ``asset.released=false``。
"""
from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from app.services.jiangsu_fault_reason_graph.grouping import build_groups
from app.services.jiangsu_fault_reason_graph.mapping import PhenomenonMap
from app.services.jiangsu_fault_reason_graph.model import graph_from_dict
from app.services.jiangsu_fault_reason_graph.retrieve import (
    Index,
    IndexReleaseError,
    Purpose,
    build_index,
    retrieve_guidance,
)
from app.utils.path_config import PROJECT_ROOT, format_agent_path

SHADOW_SCHEMA = "jiangsu_fault_reason_shadow/v1"
ENABLED_KEY = "fault_reason_graph_shadow_enabled"
ASSET_KEY = "fault_reason_graph_asset"
ALLOW_UNRELEASED_KEY = "fault_reason_graph_shadow_allow_unreleased"
# 阶段 C 的三个交付开关（方案第 5 节）：直接注入首轮请求、每轮详细文件、主动查询工具。
# 前两者只改派发内容，必须先开启影子（预检索）才有意义；查询工具读已冻结的记录，可独立开启。
DIRECT_INJECT_KEY = "fault_reason_graph_direct_inject_enabled"
DETAIL_FILE_KEY = "fault_reason_graph_detail_file_enabled"
QUERY_TOOL_KEY = "fault_reason_graph_query_tool_enabled"
GRAPH_DIRNAME = Path("projects") / "jiangsu-ops" / "fault_reason_graph"
MAPPING_FILE = "phenomenon_map.json"
SHADOW_DIRNAME = Path("jiangsu_smart_events") / "shadow_guidance"
DETAIL_DIRNAME = Path("jiangsu_smart_events") / "diagnostic_guidance"
# 方案 4.1：单异常目标 350、复合事件 600、整个指引区块 800 字符。
BUDGET = {"single": 350, "compound": 600, "block": 800}


class ShadowAssetError(ValueError):
    """影子资产不可用：路径越界、文件缺失、未通过校验，或未发布而未获允许。

    ``code`` 是机器可读的失败类别，派发链据此写 ``delivery_blocked``（不靠匹配消息文本）：
    ``unreleased_asset``（未过发布闸门）或 ``asset_unavailable``（缺失、损坏、越界等）。
    """

    def __init__(self, message: str, *, code: str = "asset_unavailable"):
        super().__init__(message)
        self.code = code


# ---------- 配置 ----------

@dataclass(frozen=True, slots=True)
class ShadowSettings:
    enabled: bool
    asset: str
    allow_unreleased: bool
    direct_inject: bool = False
    detail_file: bool = False
    query_tool: bool = False

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> "ShadowSettings":
        config = config or {}
        return cls(
            enabled=config.get(ENABLED_KEY) is True,
            asset=str(config.get(ASSET_KEY) or "").strip(),
            allow_unreleased=config.get(ALLOW_UNRELEASED_KEY) is True,
            direct_inject=config.get(DIRECT_INJECT_KEY) is True,
            detail_file=config.get(DETAIL_FILE_KEY) is True,
            query_tool=config.get(QUERY_TOOL_KEY) is True,
        )

    def errors(self) -> list[str]:
        problems: list[str] = []
        from .flow_pilot import PILOT
        if Path(self.asset).name == PILOT and (self.detail_file or self.query_tool):
            problems.append("流量试点仅允许影子或摘要交付")
        if self.asset:
            problems.extend(_asset_path_errors(self.asset))
        if self.allow_unreleased and not self.asset:
            problems.append(f"{ALLOW_UNRELEASED_KEY} 需要先配置 {ASSET_KEY}")
        if (self.direct_inject or self.detail_file) and not self.enabled:
            problems.append(f"{DIRECT_INJECT_KEY} / {DETAIL_FILE_KEY} 需要先开启 {ENABLED_KEY}（预检索是注入内容的来源）")
        # 发布隔离（评审 10.1 P0）：允许未发布资产只用于隔离影子，不得与任何正式交付通道同时开启。
        if self.allow_unreleased and (self.direct_inject or self.detail_file or self.query_tool):
            problems.append(
                f"{ALLOW_UNRELEASED_KEY} 只允许隔离影子，不能与正式交付开关同时开启"
                f"（{DIRECT_INJECT_KEY} / {DETAIL_FILE_KEY} / {QUERY_TOOL_KEY}）")
        return problems


def _asset_path_errors(ref: str) -> list[str]:
    candidate = Path(ref)
    if candidate.is_absolute() or candidate.drive or candidate.root or ".." in candidate.parts:
        return [f"{ASSET_KEY} 必须是知识目录内的相对文件名：{ref!r}"]
    if candidate.suffix.lower() not in {".json", ".yaml", ".yml"}:
        return [f"{ASSET_KEY} 只接受 .json / .yaml 文件：{ref!r}"]
    return []


def validate_settings(config: dict[str, Any]) -> None:
    """保存配置前的类型校验（由 ``save_config`` 调用）。"""
    for key in (ENABLED_KEY, ALLOW_UNRELEASED_KEY, DIRECT_INJECT_KEY, DETAIL_FILE_KEY, QUERY_TOOL_KEY):
        value = (config or {}).get(key, False)
        if not isinstance(value, bool):
            raise ValueError(f"{key} must be boolean")
    asset = (config or {}).get(ASSET_KEY, "")
    if not isinstance(asset, str):
        raise ValueError(f"{ASSET_KEY} must be a file name string")
    problems = ShadowSettings.from_config(config).errors()
    if problems:
        raise ValueError("；".join(problems))


# ---------- 资产加载 ----------

@dataclass(frozen=True, slots=True)
class LoadedAsset:
    graph: Any
    index: Index
    mapping: PhenomenonMap
    ref: str
    released: bool
    release_notes: tuple[str, ...]     # 未发布的具体原因（允许未发布时才有）
    mapping_issues: tuple[str, ...]    # 映射到的现象不在知识资产里


def asset_path(ref: str, *, project_root: Path = PROJECT_ROOT) -> Path:
    """资产只能落在项目的知识目录内；不给外部路径留口子。"""
    problems = _asset_path_errors(ref)
    if problems:
        raise ShadowAssetError("；".join(problems))
    root = (project_root / GRAPH_DIRNAME).resolve()
    path = (root / ref).resolve()
    if not path.is_relative_to(root):
        raise ShadowAssetError(f"知识资产越出项目目录：{ref!r}")
    return path


_CACHE: dict[tuple, LoadedAsset] = {}
_CACHE_LOCK = threading.Lock()


def _stat(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def load_asset(ref: str, *, allow_unreleased: bool, project_root: Path = PROJECT_ROOT) -> LoadedAsset:
    """同步读取知识资产与映射表并建索引。带进程内缓存，文件没变就不重复解析。"""
    path = asset_path(ref, project_root=project_root)
    mapping_file = path.parent / MAPPING_FILE
    key = (str(path), bool(allow_unreleased), _stat(path), _stat(mapping_file))
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
    if cached is not None:
        return cached
    loaded = _load_asset(path, mapping_file, allow_unreleased=allow_unreleased)
    with _CACHE_LOCK:
        if len(_CACHE) > 16:
            _CACHE.clear()
        _CACHE[key] = loaded
    return loaded


def _load_asset(path: Path, mapping_file: Path, *, allow_unreleased: bool) -> LoadedAsset:
    import json

    ref = path.name
    if not path.is_file():
        raise ShadowAssetError(f"知识资产不存在：{ref}")
    if not mapping_file.is_file():
        raise ShadowAssetError(f"映射表不存在：{MAPPING_FILE}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        mapping = PhenomenonMap.from_dict(json.loads(mapping_file.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise ShadowAssetError(f"知识资产或映射表无法解析：{type(exc).__name__}: {str(exc)[:160]}") from exc
    try:
        graph = graph_from_dict(raw)
    except ValueError as exc:
        raise ShadowAssetError(f"知识资产内容与声明的内容摘要不一致或结构非法：{str(exc)[:160]}") from exc
    from .flow_pilot import PILOT, VERSION, RELEASE_DIGEST
    if (graph.version.version == VERSION or graph.content_digest() == RELEASE_DIGEST) and ref != PILOT:
        raise ShadowAssetError("流量试点文件名不匹配")
    if ref == PILOT and graph.version.version != VERSION:
        raise ShadowAssetError("流量试点版本不匹配")
    release_notes: tuple[str, ...] = ()
    try:
        index = build_index(graph, purpose=Purpose.PRODUCTION)
        released = True
    except IndexReleaseError as exc:
        if not allow_unreleased:
            raise ShadowAssetError(f"知识资产未发布，且未允许影子使用未发布版本：{exc}", code="unreleased_asset") from exc
        index = build_index(graph)
        released = False
        release_notes = tuple(str(exc).split("：", 1)[-1].split("；"))
    except ValueError as exc:
        raise ShadowAssetError(f"知识资产未通过校验：{exc}") from exc
    return LoadedAsset(graph=graph, index=index, mapping=mapping, ref=ref, released=released,
                       release_notes=release_notes, mapping_issues=tuple(mapping.check_against(index)))


# ---------- 预检索 ----------

def _path_detail(index: "Index", rendered_paths: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """命中路径的可读明细：候选名、适用限制、检查、支持与削弱条件。只重排已渲染内容。"""
    from app.services.jiangsu_fault_reason_graph.render import applicability_text

    def texts(paths: list[dict[str, Any]]) -> list[str]:
        return [value for value in (str(item.get("text") or "") for item in paths or []) if value]

    detail = []
    for path in rendered_paths:
        detail.append({
            "cause_id": path["cause_id"], "cause_name": path["cause_name"],
            "phenomenon_id": path["phenomenon_id"], "subject": dict(path["subject"] or {}),
            "applicability": applicability_text(index, path["may_explain_edge_id"]),
            "checks": texts(path["checks"]), "supports": texts(path["supported_by"]),
            "weakens": texts(path["weakened_by"]),
            "may_explain_edge_id": path["may_explain_edge_id"],
            "tail_edge_ids": sorted(
                [item["edge_id"] for key in ("supported_by", "weakened_by", "checks", "involves", "affects")
                 for item in path[key]]),
        })
    return detail


def shadow_guidance(
    event: dict[str, Any], package: dict[str, Any] | None, *, card: dict[str, Any],
    asset: LoadedAsset, factor_hint=None,
) -> dict[str, Any]:
    """一次影子预检索的完整记录。纯函数；不抛业务异常以外的错误。"""
    started = time.perf_counter()
    groups = build_groups(event, asset.mapping, factor_hint=factor_hint)
    grouped = time.perf_counter()
    result = retrieve_guidance(asset.index, groups.groups)
    rendered = result.render(asset.index)
    retrieved = time.perf_counter()
    summary = str(rendered["summary"])
    phenomena = {phenomenon for group in groups.groups for phenomenon in group.phenomena}
    budget_class = "single" if len(phenomena) <= 1 else "compound"
    limit = BUDGET[budget_class]
    now = datetime.now().astimezone()
    record: dict[str, Any] = {
        "schema_version": SHADOW_SCHEMA,
        "mode": "shadow",
        "recorded_at": now.isoformat(timespec="milliseconds"),
        "task_id": card.get("task_id"),
        "event_id": str(event.get("event_id") or card.get("event_id") or ""),
        "dispatch_token": card.get("dispatch_token"),
        "dispatched_at": card.get("dispatched_at"),
        "continuity_mode": (card.get("continuity") or {}).get("mode") if isinstance(card.get("continuity"), dict) else None,
        "judgment_attempt": int(card.get("automatic_attempts") or 1),
        "asset": {
            "ref": asset.ref, "version": asset.index.version, "content_digest": asset.index.content_digest,
            "release_status": str(asset.graph.version.release_status), "released": asset.released,
            "synthetic_edges": sum(1 for e in asset.graph.edges if e.source_ref and str(e.source_ref.kind) == "synthetic"),
            "release_notes": list(asset.release_notes),
            "mapping_version": asset.mapping.version, "mapping_digest": asset.mapping.digest,
            "mapping_issues": list(asset.mapping_issues),
        },
        "grouping": groups.to_dict(),
        "retrieval": {
            "status": rendered["status"], "success": rendered["success"],
            "path_count": len(result.paths),
            "hit_edge_ids": rendered["metadata"]["hit_edge_ids"],
            "paths": [{
                "group_refs": path["group_refs"], "subject": path["subject"],
                "phenomenon_id": path["phenomenon_id"], "cause_id": path["cause_id"],
                "specificity": path["specificity"],
                "tail_edge_ids": sorted(
                    [item["edge_id"] for key in ("supported_by", "weakened_by", "checks", "involves", "affects")
                     for item in path[key]]),
            } for path in rendered["data"]["paths"]],
            "gaps": list(result.gaps), "omitted": list(result.omitted),
        },
        "summary": summary,
        "budget": {
            "class": budget_class, "limit": limit, "summary_chars": len(summary),
            "over_budget": len(summary) > limit, "block_over_800": len(summary) > BUDGET["block"],
            "truncated": bool(result.omitted),
        },
        "timing": {
            "grouping_ms": round((grouped - started) * 1000, 3),
            "retrieval_ms": round((retrieved - grouped) * 1000, 3),
            "total_ms": round((time.perf_counter() - started) * 1000, 3),
        },
        "error": None,
    }
    # 阶段 C1/C2 的交付内容：只要有可用路径（success 或 partial）就保留鉴别方法与可读明细。
    # partial 表示部分组有路径、部分组有缺口：路径照常呈现，缺口由区块的缺口行与 detail.gaps 标明。
    # 空匹配与加载失败不产出区块；渲染失败只记录，不影响记录其余部分。
    if result.paths:
        try:
            from app.services.jiangsu_fault_reason_graph.render import render_block  # 延迟导入：render 反向引用本模块的 BUDGET

            record["block"] = render_block(result, asset.index, phenomena=len(phenomena)).to_dict()
            record["detail"] = {"paths": _path_detail(asset.index, rendered["data"]["paths"]),
                                "gaps": list(result.gaps), "omitted": list(result.omitted)}
        except Exception as exc:  # noqa: BLE001 - 渲染失败不算检索失败
            record["block"] = None
            record["render_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    from .flow_pilot import PILOT, assess, pilot_text
    if asset.ref == PILOT:
        audit = record["flow_evidence"] = assess(event, package)
        record["pilot_text"] = pilot_text(audit, asset.index, record["retrieval"]["hit_edge_ids"])
    return record


def production_asset_digest(asset_ref: str, *, project_root: Path = PROJECT_ROOT) -> tuple[str | None, str | None]:
    """运行时复核：当前配置的资产按生产闸门加载，返回 ``(content_digest, 错误原因)``。

    C2 读取护栏与 C3 查询在放行前调用：资产未发布、已撤回（retired 过不了闸门）、
    文件缺失或校验失败都返回错误原因，调用方据此停止引用本轮冻结结果（禁止静默换版）。
    """
    if not asset_ref:
        return None, f"未配置 {ASSET_KEY}"
    try:
        asset = load_asset(asset_ref, allow_unreleased=False, project_root=project_root)
    except ShadowAssetError as exc:
        return None, str(exc)
    return asset.index.content_digest, None


# 失败类别（写进 failed 记录的 error.code；派发链原样作为 delivery_blocked）。
UNRELEASED_ASSET = "unreleased_asset"            # 当前资产未过发布闸门
ASSET_UNAVAILABLE = "asset_unavailable"          # 资产缺失、损坏、越界、校验失败
INVALID_SETTINGS = "invalid_settings"            # 配置组合不合法或未配置资产
RETRIEVAL_FAILED = "retrieval_failed"            # 检索或渲染过程抛错
FROZEN_UNAVAILABLE = "frozen_record_unavailable"  # 已冻结的记录不可用（评审 12.1）
ASSET_CHANGED = "asset_changed"                  # 冻结后当前资产换版
GUIDANCE_FAILED = "guidance_failed"              # 兜底类别（旧记录没有 code）


def failed_record(
    event: dict[str, Any], *, card: dict[str, Any], settings: ShadowSettings, problems: list[str],
    code: str = GUIDANCE_FAILED,
) -> dict[str, Any]:
    """失败记录：状态 failed，``error.code`` 是类别、``error.message`` 写全原因。

    图谱失败不解释为排除任何故障；派发链按 ``code`` 决定三条通道都不交付并写明原因。
    """
    return {
        "schema_version": SHADOW_SCHEMA, "mode": "shadow",
        "recorded_at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "task_id": card.get("task_id"),
        "event_id": str(event.get("event_id") or card.get("event_id") or ""),
        "dispatch_token": card.get("dispatch_token"), "dispatched_at": card.get("dispatched_at"),
        "continuity_mode": (card.get("continuity") or {}).get("mode") if isinstance(card.get("continuity"), dict) else None,
        "judgment_attempt": int(card.get("automatic_attempts") or 1),
        "asset": {"ref": settings.asset, "released": False, "release_notes": list(problems)},
        "grouping": None, "retrieval": {"status": "failed", "success": False, "path_count": 0,
                                        "hit_edge_ids": [], "paths": [], "gaps": [], "omitted": []},
        "summary": "", "budget": None, "timing": None,
        "error": {"type": "ShadowAssetError", "code": code, "message": "；".join(problems)},
    }


def _frozen_delivery_problems(record: dict[str, Any]) -> list[str]:
    """核对冻结记录的检索状态、命中数与交付内容，区分合法省略与损坏（评审 14.1 P2）。

    合法形状就是 shadow_guidance 可能产出的全部组合：
    - 空命中：status=empty、path_count=0、没有区块与明细；
    - 命中（success / partial）：path_count≥1，retrieval.paths 与 detail.paths 逐项同序同数，
      明细的缺口与省略清单和检索结果一致；区块的在场与未展示候选恰好覆盖全部路径原因
      （预算裁剪只移动 included/omitted 的分界，并记下 fewer_lines / block_cap 降级）；
    - partial 必须带缺口或省略，success 两者皆空。

    其余组合（缺少明细、类型错误、数量对不上、渲染失败）一律视为损坏，停止引用，不重新检索。
    """
    if record.get("error") is not None:
        return ["冻结记录是失败记录，不能复用"]
    retrieval = record.get("retrieval")
    if not isinstance(retrieval, dict):
        return ["冻结记录损坏：缺少检索结果（retrieval）"]
    problems: list[str] = []
    status = retrieval.get("status")
    if status not in {"empty", "success", "partial"} or retrieval.get("success") is not True:
        problems.append(f"冻结记录损坏：检索状态异常（{status!r}）")
    count = retrieval.get("path_count")
    paths = retrieval.get("paths")
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        return problems + ["冻结记录损坏：命中数（path_count）缺失或类型错误"]
    if not isinstance(paths, list) or len(paths) != count:
        got = len(paths) if isinstance(paths, list) else "非列表"
        return problems + [f"冻结记录损坏：命中数 {count} 与路径列表数 {got} 不符"]
    causes: list[str] = []
    for index, item in enumerate(paths):
        if not isinstance(item, dict) or not isinstance(item.get("cause_id"), str) or not item["cause_id"]:
            return problems + [f"冻结记录损坏：第 {index + 1} 条检索路径类型错误"]
        causes.append(item["cause_id"])
    gaps, omitted = retrieval.get("gaps"), retrieval.get("omitted")
    if not isinstance(gaps, list) or not isinstance(omitted, list):
        return problems + ["冻结记录损坏：检索结果的缺口或省略清单类型错误"]
    if status == "success" and (gaps or omitted):
        problems.append("冻结记录损坏：状态为 success 但仍有缺口或省略")
    if status == "partial" and not (gaps or omitted):
        problems.append("冻结记录损坏：状态为 partial 但没有缺口或省略")
    if status == "empty" and count != 0:
        return problems + [f"冻结记录损坏：空命中状态与命中数 {count} 矛盾"]
    block, detail = record.get("block"), record.get("detail")
    if count == 0:
        if block is not None or detail is not None:
            problems.append("冻结记录损坏：空命中却带有交付区块或明细")
        return problems
    if status == "empty":
        problems.append(f"冻结记录损坏：空命中状态与命中数 {count} 矛盾")
        return problems
    if record.get("render_error") is not None:
        return problems + [f"冻结记录渲染失败，没有可复用的交付内容（{str(record.get('render_error'))[:80]}）"]
    if detail is None:
        return problems + ["冻结记录损坏：缺少交付明细（detail）"]
    if not isinstance(detail, dict):
        return problems + ["冻结记录损坏：交付明细（detail）类型错误"]
    detail_paths = detail.get("paths")
    if not isinstance(detail_paths, list):
        return problems + ["冻结记录损坏：交付明细缺少路径列表（detail.paths）"]
    if len(detail_paths) != count:
        problems.append(f"冻结记录损坏：命中数 {count} 与交付明细路径数 {len(detail_paths)} 不符")
    else:
        for index, (item, cause) in enumerate(zip(detail_paths, causes)):
            if not isinstance(item, dict):
                problems.append(f"冻结记录损坏：第 {index + 1} 条交付明细类型错误")
                break
            if item.get("cause_id") != cause:
                problems.append(f"冻结记录损坏：第 {index + 1} 条交付明细与检索路径的原因不一致")
                break
            if not isinstance(item.get("tail_edge_ids"), list) or not all(
                    isinstance(edge, str) for edge in item["tail_edge_ids"]):
                problems.append(f"冻结记录损坏：第 {index + 1} 条交付明细缺少关系编号")
                break
            if not all(isinstance(item.get(key), list) for key in ("checks", "supports", "weakens")):
                problems.append(f"冻结记录损坏：第 {index + 1} 条交付明细的条件类型错误")
                break
    if detail.get("gaps") != gaps:
        problems.append("冻结记录损坏：交付明细的缺口与检索结果不一致")
    if detail.get("omitted") != omitted:
        problems.append("冻结记录损坏：交付明细的省略清单与检索结果不一致")
    if block is None:
        return problems + ["冻结记录损坏：缺少交付区块（block）"]
    if not isinstance(block, dict):
        return problems + ["冻结记录损坏：交付区块（block）类型错误"]
    text = block.get("text")
    if not isinstance(text, str) or not text.strip():
        problems.append("冻结记录损坏：交付区块缺少正文")
    elif block.get("chars") != len(text):
        problems.append("冻结记录损坏：交付区块字数与正文长度不符")
    limit = block.get("limit")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        problems.append("冻结记录损坏：交付区块预算类型错误")
    elif isinstance(text, str) and block.get("fits") is not (len(text) <= limit):
        problems.append("冻结记录损坏：交付区块的预算结论与正文长度不符")
    included = block.get("included_causes")
    omitted_causes = block.get("omitted_causes")
    degraded = block.get("degraded")
    if not isinstance(included, list) or not isinstance(omitted_causes, list) or not isinstance(degraded, list):
        problems.append("冻结记录损坏：交付区块的候选清单或降级记录类型错误")
    else:
        if included + omitted_causes != causes:
            problems.append("冻结记录损坏：交付区块在场与未展示的候选合计与检索路径不符")
        if omitted_causes and not ({"fewer_lines", "block_cap"} & set(degraded)):
            problems.append("冻结记录损坏：交付区块省略了候选却没有对应的降级记录")
        if causes and not included and "block_cap" not in degraded:
            problems.append("冻结记录损坏：交付区块没有候选却没有封顶记录")
    if block.get("gaps") != gaps:
        problems.append("冻结记录损坏：交付区块的缺口与检索结果不一致")
    return problems


def _read_frozen(freeze: dict[str, Any], event: dict[str, Any], card: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """读取并核对冻结记录文件，返回 ``(记录, 问题列表)``。

    引用缺失、文件不可读、JSON 损坏、记录与本事件/本卡任务不符、记录与卡上登记的资产摘要不符，
    都列为问题——调用方据此停止引用，而不是把"冻结不可用"当成"没有冻结"去重新检索。
    """
    import json

    from app.utils.path_config import resolve_agent_path

    ref = str(freeze.get("record_ref") or "").strip()
    if not ref:
        return None, ["冻结记录引用缺失（卡上已登记冻结但没有记录文件引用）"]
    try:
        path = resolve_agent_path(ref)
    except (OSError, ValueError) as exc:
        return None, [f"冻结记录引用无法解析：{type(exc).__name__}"]
    try:
        frozen = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return None, [f"冻结记录文件不可读：{type(exc).__name__}"]
    except ValueError as exc:
        return None, [f"冻结记录损坏（JSON 无法解析：{type(exc).__name__}）"]
    if not isinstance(frozen, dict):
        return None, ["冻结记录损坏（内容不是记录对象）"]
    problems: list[str] = []
    if frozen.get("event_id") != str(event.get("event_id") or ""):
        problems.append("冻结记录与本事件不符")
    if frozen.get("task_id") != card.get("task_id"):
        problems.append("冻结记录与本卡任务不符")
    if freeze.get("task_id") and freeze.get("task_id") != card.get("task_id"):
        problems.append("冻结登记与本卡任务不符")
    registered = freeze.get("asset") if isinstance(freeze.get("asset"), dict) else {}
    file_asset = frozen.get("asset") if isinstance(frozen.get("asset"), dict) else {}
    if (not registered.get("content_digest") or file_asset.get("content_digest") != registered.get("content_digest")
            or file_asset.get("released") is not True):
        problems.append("冻结文件与本卡登记的资产摘要不符")
    return (None if problems else frozen), problems


def _reuse_frozen(freeze: dict[str, Any], event: dict[str, Any], card: dict[str, Any],
                  settings: ShadowSettings, project_root: Path) -> dict[str, Any]:
    """同轮（同卡）重试复用冻结记录（评审 10.1 P1 冻结与重试、12.1 停止引用）。

    对已建立冻结的卡总是返回记录：冻结文件缺失、不可读、损坏、事件或任务不符、与卡上登记的
    资产摘要不符，或当前资产已换版/不可用，都返回带明确原因的 failed 记录——原冻结保留在卡上，
    不重新检索（禁止静默换版）；只有从未建立冻结的卡才由调用方首次检索。
    """
    frozen, problems = _read_frozen(freeze, event, card)
    if frozen is not None:
        delivery = _frozen_delivery_problems(frozen)
        if delivery:
            problems.extend(delivery)
            frozen = None
    code = FROZEN_UNAVAILABLE if problems else GUIDANCE_FAILED
    # 仍须复核当前发布状态及版本：与卡上登记的摘要比，不依赖冻结文件是否可读。
    registered = freeze.get("asset") if isinstance(freeze.get("asset"), dict) else {}
    if settings.asset:
        try:
            asset = load_asset(settings.asset, allow_unreleased=settings.allow_unreleased, project_root=project_root)
        except ShadowAssetError as exc:
            code = code if problems else exc.code
            problems.append(f"当前知识资产不可用：{exc}")
        else:
            file_asset = frozen.get("asset") if isinstance(frozen, dict) and isinstance(frozen.get("asset"), dict) else {}
            frozen_version = file_asset.get("version") or registered.get("version") or "?"
            if asset.index.content_digest != registered.get("content_digest") or (
                    registered.get("ref") and registered.get("ref") != settings.asset):
                code = code if problems else ASSET_CHANGED
                problems.append(
                    f"本轮冻结的知识版本已变化（{frozen_version} → 当前资产），停止引用冻结结果；新轮次重新检索")
    else:
        code = code if problems else INVALID_SETTINGS
        problems.append(f"未配置 {ASSET_KEY}")
    if problems or not frozen:
        return failed_record(event, card=card, settings=settings, code=code,
                             problems=problems or ["冻结记录不可用"])
    reused = dict(frozen)
    reused["frozen_reuse"] = True
    reused["record_ref"] = str(freeze.get("record_ref"))
    return reused


def run_shadow_sync(
    settings: ShadowSettings, event: dict[str, Any], card: dict[str, Any], package: dict[str, Any] | None,
    root: Path, factor_hint, project_root: Path,
) -> dict[str, Any]:
    record: dict[str, Any]
    if isinstance(card, dict) and "guidance_freeze" in card:
        # 评审 14.1 P1：卡上出现过这枚键就是已进入冻结阶段——空对象、异常类型同样是登记损坏，
        # 不能按真假值当成"从未冻结"去重新检索；原登记原样留在卡上（派发链不会覆盖）。
        freeze = card.get("guidance_freeze")
        if not isinstance(freeze, dict) or not freeze:
            problem = ("冻结登记损坏：空对象" if isinstance(freeze, dict)
                       else f"冻结登记损坏：类型异常（{type(freeze).__name__}）")
            return failed_record(event, card=card, settings=settings, code=FROZEN_UNAVAILABLE,
                                 problems=[problem])
        # 已建立冻结的卡：只复用冻结记录或停止引用，绝不重新检索（评审 12.1）。
        return _reuse_frozen(freeze, event, card, settings, project_root)
    problems = settings.errors()
    if not problems and not settings.asset:
        problems.append(f"未配置 {ASSET_KEY}")
    if problems:
        # 允许未发布模式下的任何配置问题都归为发布隔离问题（旧配置绕过保存校验时的运行时拦截）。
        record = failed_record(event, card=card, settings=settings, problems=problems,
                               code=UNRELEASED_ASSET if settings.allow_unreleased else INVALID_SETTINGS)
    else:
        try:
            asset = load_asset(settings.asset, allow_unreleased=settings.allow_unreleased, project_root=project_root)
        except ShadowAssetError as exc:
            record = failed_record(event, card=card, settings=settings, problems=[str(exc)], code=exc.code)
        else:
            try:
                record = shadow_guidance(event, package, card=card, asset=asset, factor_hint=factor_hint)
            except Exception as exc:  # noqa: BLE001 - 影子失败只记录
                record = failed_record(
                    event, card=card, settings=settings, code=RETRIEVAL_FAILED,
                    problems=[f"{type(exc).__name__}: {str(exc)[:160]}"])
    try:
        path = write_record(root, record)
        record["record_ref"] = format_agent_path(path)
    except Exception as exc:  # noqa: BLE001 - 写不下也要把记录交回快照
        record["write_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    return record


async def run_shadow(
    config: dict[str, Any], event: dict[str, Any], card: dict[str, Any], package: dict[str, Any] | None, *,
    root: Path, factor_hint=None, project_root: Path = PROJECT_ROOT,
) -> dict[str, Any] | None:
    """派发前调用的异步入口。开关关闭返回 None；开启时返回记录（失败也是一条记录），不抛异常。"""
    settings = ShadowSettings.from_config(config)
    if not settings.enabled:
        return None
    try:
        return await asyncio.to_thread(
            run_shadow_sync, settings, event, card, package, Path(root), factor_hint, Path(project_root))
    except Exception as exc:  # noqa: BLE001 - 影子任何失败都不拦派发
        return failed_record(event, card=card, settings=settings, problems=[f"{type(exc).__name__}: {str(exc)[:160]}"])


# ---------- 落盘与读取 ----------

def _shadow_file(root: Path, event_id: str, token: str, dirname: Path = SHADOW_DIRNAME) -> Path:
    # 与派发快照同一做法：不把外部标识拼进路径。
    key = hashlib.sha256(f"{event_id}|{token}".encode("utf-8")).hexdigest()
    return root.resolve() / dirname / key[:2] / f"{key}.json"


def write_record(root: Path, record: dict[str, Any]) -> Path:
    from app.services.jiangsu_smart_event_store import atomic_json

    path = _shadow_file(Path(root), str(record.get("event_id") or ""), str(record.get("dispatch_token") or ""))
    atomic_json(path, record, readable=True, only_missing=True)
    return path


def write_detail_file(root: Path, record: dict[str, Any]) -> Path:
    """阶段 C2：把本轮记录（含区块与可读明细）写到按事件和轮次命名的只读文件。

    内容与派发快照里的 ``diagnostic_guidance`` 相同（本轮固定版本）；命中才写，
    由调用方（派发钩子）决定开关。文件在数据注册表内，智能体按授权只读。
    """
    from app.services.jiangsu_smart_event_store import atomic_json

    path = _shadow_file(Path(root), str(record.get("event_id") or ""), str(record.get("dispatch_token") or ""),
                        DETAIL_DIRNAME)
    atomic_json(path, record, readable=True, only_missing=True)
    return path


def log_query_read(root: Path, record: dict[str, Any], *, execution_id: str, edge_ids: list[str],
                   dispatch_token: str | None) -> Path:
    """阶段 C3 的读取轨迹：谁在何轮展开了哪些关系。只追加，不改写已冻结文件。

    ``dispatch_token`` 是本次查询所在的派发（调用方从已核验的执行上下文与派发快照取当前令牌）；
    ``source_dispatch_token`` 是所展开记录的来源派发——同卡重试复用首试冻结记录时两者不同
    （首次 A/A、重试 B/A）。记录里没有来源令牌时写 null，不从当前派发推断。
    """
    import json

    log_path = Path(root).resolve() / DETAIL_DIRNAME / "reads.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({
        "at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "execution_id": execution_id,
        "event_id": record.get("event_id"), "dispatch_token": dispatch_token,
        "source_dispatch_token": record.get("dispatch_token") or None,
        "frozen_reuse": record.get("frozen_reuse") is True,
        "judgment_attempt": record.get("judgment_attempt"),
        "asset_version": (record.get("asset") or {}).get("version"),
        "edge_ids": sorted(set(edge_ids)),
    }, ensure_ascii=False)
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()
    return log_path


def _local(value: str | None) -> datetime | None:
    """ISO 时间 → 带时区的 datetime；不带时区的按本地时间理解，保证边界与记录可比。"""
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.astimezone()


def read_records(root: Path, *, since: str | None = None, until: str | None = None) -> list[dict[str, Any]]:
    """读取影子目录下的全部记录，按 ``dispatched_at``（缺失用 recorded_at）落在 [since, until] 内的。"""
    import json

    base = Path(root).resolve() / SHADOW_DIRNAME
    if not base.is_dir():
        return []
    lower = _local(since)
    upper = _local(until)
    records: list[tuple[str, dict[str, Any]]] = []
    for path in base.glob("*/*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        stamp = data.get("dispatched_at") or data.get("recorded_at") or ""
        try:
            moment = _local(stamp)
        except ValueError:
            moment = None
        if moment is not None:
            if lower is not None and moment < lower:
                continue
            if upper is not None and moment > upper:
                continue
        elif lower is not None or upper is not None:
            continue
        records.append((stamp, data))
    records.sort(key=lambda item: item[0])
    return [data for _, data in records]


# ---------- 统计 ----------

def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return ordered[position]


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """影子记录的汇总。只有计数、比例、分位数与枚举名，不含事件业务内容。"""
    total = len(records)
    status = Counter(str((r.get("retrieval") or {}).get("status") or "failed") for r in records)
    by_mode = Counter(str(r.get("continuity_mode") or "first") for r in records)
    assets = Counter(f"{(r.get('asset') or {}).get('version') or '?'}|released={(r.get('asset') or {}).get('released')}"
                     for r in records)
    with_group = sum(1 for r in records if ((r.get("grouping") or {}).get("group_count") or 0) > 0)
    with_path = sum(1 for r in records if ((r.get("retrieval") or {}).get("path_count") or 0) > 0)
    phenomena = Counter()
    factor_state = Counter()
    hits = Counter()
    gaps = Counter()
    notes_status = Counter()
    notes_detail = Counter()
    hint_availability = Counter()
    hint_patterns: Counter = Counter()
    for record in records:
        grouping = record.get("grouping") or {}
        for group in grouping.get("groups") or []:
            phenomena[str(group.get("phenomena") or "")] += 1
            factor_state["known" if group.get("factor") else "unknown"] += 1
        for path in (record.get("retrieval") or {}).get("paths") or []:
            subject = path.get("subject") or {}
            hits[(str(path.get("phenomenon_id")), str(subject.get("factor") or "未知"), str(path.get("cause_id")))] += 1
        for gap in (record.get("retrieval") or {}).get("gaps") or []:
            gaps[str(gap)] += 1
        for note in grouping.get("notes") or []:
            notes_status[str(note.get("status"))] += int(note.get("count") or 0)
            notes_detail[(str(note.get("rule")), str(note.get("status")), str(note.get("factor") or "未知"))] += int(note.get("count") or 0)
            if note.get("status") == "unresolved":
                patterns = note.get("hint_patterns") or {}
                with_hint = sum(int(count or 0) for pattern, count in patterns.items() if pattern and pattern != "none")
                hint_availability["with_hint"] += with_hint
                hint_availability["without_hint"] += max(0, int(note.get("count") or 0) - with_hint)
                for pattern, count in patterns.items():
                    hint_patterns[pattern or "none"] += int(count or 0)
    lengths = [int((r.get("budget") or {}).get("summary_chars") or 0) for r in records if r.get("budget")]
    budgets = Counter()
    for record in records:
        budget = record.get("budget") or {}
        if not budget:
            continue
        budgets[f"{budget.get('class')}:over={bool(budget.get('over_budget'))}:block_over={bool(budget.get('block_over_800'))}"
                f":truncated={bool(budget.get('truncated'))}"] += 1
    timing = {key: [float((r.get("timing") or {}).get(key) or 0.0) for r in records if r.get("timing")]
              for key in ("total_ms", "grouping_ms", "retrieval_ms")}
    errors = Counter(str((r.get("error") or {}).get("message") or "")[:120] for r in records if r.get("error"))
    return {
        "records": total,
        "window": {
            "first": min((r.get("dispatched_at") or r.get("recorded_at") or "") for r in records) if records else None,
            "last": max((r.get("dispatched_at") or r.get("recorded_at") or "") for r in records) if records else None,
        },
        "flow_evidence": dict(Counter(r["flow_evidence"]["status"] for r in records
                                      if isinstance(r.get("flow_evidence"), dict) and "status" in r["flow_evidence"])),
        "by_continuity_mode": dict(by_mode),
        "by_asset": dict(assets),
        "status": dict(status),
        "coverage": {
            "with_mapped_group": with_group, "with_mapped_group_ratio": _ratio(with_group, total),
            "with_path": with_path, "with_path_ratio": _ratio(with_path, total),
        },
        "groups": {
            "by_phenomenon": dict(phenomena.most_common()),
            "factor_state": dict(factor_state),
        },
        "notes": {
            "tags_by_status": dict(notes_status),
            "tags_by_rule_status_factor": [
                {"rule": rule, "status": state, "factor": factor, "tags": count}
                for (rule, state, factor), count in notes_detail.most_common(40)],
            "unresolved_hint_availability": {key: value for key, value in hint_availability.items() if value},
            "unresolved_hint_patterns": [{"factors": pattern, "tags": count}
                                         for pattern, count in hint_patterns.most_common()],
        },
        "hits": [
            {"phenomenon": phenomenon, "factor": factor, "cause": cause, "dispatches": count}
            for (phenomenon, factor, cause), count in hits.most_common(60)],
        "gaps": [{"gap": gap, "records": count} for gap, count in gaps.most_common(40)],
        "length": {
            "count": len(lengths),
            "p50": _percentile(lengths, 0.5), "p90": _percentile(lengths, 0.9),
            "p95": _percentile(lengths, 0.95), "max": max(lengths) if lengths else None,
            "budget_outcomes": dict(budgets),
        },
        "timing_ms": {
            key: {"p50": _percentile(values, 0.5), "p95": _percentile(values, 0.95), "max": max(values) if values else None}
            for key, values in timing.items()},
        "errors": dict(errors),
    }


def to_snapshot_block(record: dict[str, Any]) -> dict[str, Any]:
    """写进派发快照的块：就是记录本身去掉落盘时间。"""
    return {key: value for key, value in record.items() if key != "recorded_at"}


__all__ = [
    "BUDGET", "ENABLED_KEY", "ASSET_KEY", "ALLOW_UNRELEASED_KEY", "DIRECT_INJECT_KEY", "DETAIL_FILE_KEY",
    "QUERY_TOOL_KEY", "GRAPH_DIRNAME", "MAPPING_FILE", "SHADOW_DIRNAME", "DETAIL_DIRNAME", "LoadedAsset",
    "ShadowAssetError", "ShadowSettings", "asset_path", "failed_record", "load_asset", "log_query_read",
    "production_asset_digest", "read_records", "run_shadow", "shadow_guidance", "summarize", "to_snapshot_block",
    "validate_settings", "write_detail_file", "write_record",
    "UNRELEASED_ASSET", "ASSET_UNAVAILABLE", "INVALID_SETTINGS", "RETRIEVAL_FAILED", "FROZEN_UNAVAILABLE",
    "ASSET_CHANGED", "GUIDANCE_FAILED",
]
