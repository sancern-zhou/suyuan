"""Run a bounded, dependency-aware workflow of cooperating Agents."""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
import json
import uuid
from typing import Any, Dict, Mapping, Optional

import structlog

from app.agent.workflow.protocol import strip_embedded_json_blocks
from app.agent.workflow.resource_handoff import result_resource_declarations
from app.agent.workflow import route_decisions
from app.agent.workflow.coordinator import WorkflowCoordinator, WorkflowNodeSpec
from app.agent.workflow.delegation import dag_node_modes, delegation_error
from app.agent.workflow.quota_resume import schedule_quota_resume
from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.utils.argument_coercion import coerce_json_object, coerce_json_value


logger = structlog.get_logger(__name__)

# 报告父 Agent 只允许层级化问数与领域专家节点，禁止子节点越权成稿或再次编排；
# 综合问数 query_monitoring 不再兜底：层级不明确由报告 Agent 先向用户确认。
REPORT_NODE_ALLOWED_MODES = frozenset({
    "query_monitoring_station",
    "query_monitoring_city",
    "query_forecast",
    "query_component",
    "expert_meteorology",
    "expert_analysis",
    "expert_component",
})


def report_parent_policy():
    """报告父模式的项目策略；项目未声明 agent_workflow_parents.report 时为 None。"""
    from app.agent.workflow.project_policy import parent_policy

    return parent_policy("report")

_FIXED_QUERY_NODE_MODES = frozenset({
    "query_monitoring",
    "query_monitoring_station",
    "query_monitoring_city",
    "query_forecast",
    "query_component",
})

# 节点墙钟超时的系统默认表（编排不再输入 timeout_seconds）：专家分析类 900s
# （2026-11-05 上调；跨节点数据分析实测 8–12 分钟，清远 10 月溯源
# expert_meteorology 493s、expert_analysis 705s 成功，旧默认 300/360s 会在
# 分析中途取消子代理），固定问数流程 600s 容纳慢查询与重试。
# 项目声明的 timeout cap 在 prepare_node 二次收口。
# 迭代步数全链路不设默认上限（靠上下文压缩续跑 + 无进展熔断）。
_DEFAULT_EXPERT_NODE_TIMEOUTS = {
    "expert_meteorology": {"timeout_seconds": 900},
    "expert_analysis": {"timeout_seconds": 900},
    "expert_component": {"timeout_seconds": 900},
    "expert": {"timeout_seconds": 900},
    # 固定问数流程墙钟 600s 容纳慢查询与重试。
    "query_monitoring": {"timeout_seconds": 600},
    "query_monitoring_station": {"timeout_seconds": 600},
    "query_monitoring_city": {"timeout_seconds": 600},
    "query_forecast": {"timeout_seconds": 600},
    "query_component": {"timeout_seconds": 600},
}

# 自由 agent 节点（数据准备/项目分析域等无固定阶段工作流的模式）走墙钟时间预算模式
# （2026-11-12 v3 首版；2026-12-01 按"去步数硬上限"共享契约回归）：
# 轮次不是工作量单位（同 10 轮实测 115-290s），取消轮次硬限；软预算到点且有进展由
# 子 Agent 原地续跑（同实例上下文不动），空转熔断与硬上限兜底，预算耗尽不占重试预算。
# 480s 下限依据：取数+核对+统计表+图+交付全链 10 轮实测 115-290s；去上限后实际用时
# 随任务复杂度上浮（猜列名纠错等），软预算放宽到 480s；硬上限 1200s，收尾窗口另计。
_FREE_NODE_SOFT_TIMEOUT_SECONDS = 480.0
_FREE_NODE_HARD_TIMEOUT_SECONDS = 1200.0


# 编排方法与硬约束细则（goal 写法、领域拆分、并行/合并判据、result_schema/when
# 语法、图表随节点产出、结果消费、预算调优、DAG 示例）迁入项目技能按需加载：
# 工具描述只保留路由、必填字段、阅读指引与业务红线。技能不存在（其他部署）
# 时降级为首试可用的精简描述。
_ORCHESTRATION_SKILL_ID = "agent-workflow-orchestration"


def _orchestration_skill_hint() -> str:
    try:
        from app.agent.selection_context import load_skill_selection

        load_skill_selection(_ORCHESTRATION_SKILL_ID)
    except Exception:  # noqa: BLE001
        return (
            "下游节点需要机器可读消费或 when 条件要引用上游字段时再传 result_schema；"
            "需要落盘交付的节点在 result_schema 中声明 deliverables（{path}）。\n"
        )
    return (
        f"提交前必须先 view_skill('{_ORCHESTRATION_SKILL_ID}') 读取编排细则"
        "（goal 写法、领域拆分、并行/合并判据、硬约束、result_schema/when 语法、"
        "图表随节点产出、结果消费、预算调优与 DAG 示例），再按本描述约束提交。\n"
    )


# 描述主体与部署项目无关；技能指针按当前项目合并态在 schema 装配时重取，
# 不在 import 期固化——测试切换项目后（tests/conftest.py
# rebind_project_bound_state）仍需正确降级到精简描述。
_WORKFLOW_SCHEMA_DESCRIPTION_HEAD = (
    "【何时才用】DAG 只买两样东西：并行加速与上下文隔离，代价是多轮模型调用与结果整合。"
    "必须同时满足才用：①任务重到单节点做不完或会耗尽上下文；②能拆成真正并行的独立分支。"
    "顺序执行的多个步骤、单件交付、只是步骤多或耗时长，都不构成 DAG 理由——那些直接做，或必要时单次 call_sub_agent。"
    "有新增能力的工作直接做；已有专门工具的活（取数、文档制作、报告正文）用那个工具。\n"
    "【节点只编叶子 Agent】target_mode 枚举即本部署可编排的叶子清单：问数/专家精简子模式与项目工作流子模式。"
    "办公、知识问答、幻灯片、画板、工单审核等面向交付交互或可再委派的模式不入 DAG——"
    "办公文档由你直接完成，其余用 call_sub_agent 单次委派。\n"
    "提交一个 DAG 工作流：节点按 dependencies 并行或串行执行，适合问数、专家研判、"
    "多源数据分析与分阶段报告等需要多子 Agent 协作的任务；单一取数或单问题委派直接用 call_sub_agent。"
    "编排由你自主决定节点数量、target_mode 与 goal：每个节点必须有唯一 task_id、target_mode、goal，"
    "无依赖节点并行，需要上游产物或结论的节点用 dependencies 表达。"
    "target_mode 先 describe_mode='modes' 速查可用子模式，编排前用 describe_mode='<模式名>' "
    "读取该模式完整契约（定位/能做/边界/产出）。\n"
)

_WORKFLOW_SCHEMA_DESCRIPTION_REDLINES = (
    "**红线**：环境统计值（均值/分位数/达标率等）由数据源完成计算——优先统计接口、"
    "库内有现成统计字段/聚合表时直接读取，禁止子代理取原始明细后自行汇总计算，数据缺口如实上报；"
    "query/expert/report 主模式不作子节点；当前父 Agent 是唯一整合与成稿者。\n"
    "自由 agent 节点按墙钟时间预算运行：不设轮次上限，软预算（下限 480s）到点仍有进展会自动续跑（硬上限 1200s），"
    "空转会被提示并强制收尾交付——goal 写清任务即可，无需为轮次预留。\n"
)


def build_workflow_schema_description() -> str:
    """组装 DAG 工具描述：路由 + 技能/describe_mode 阅读指引 + 业务红线。

    编排方法与模式契约均不内联：正文细则由项目技能承载（view_skill 按需读取），
    target_mode 契约由 describe_mode 按需披露。本工具属低频调用，固定注入只
    保留路由与红线（预算守门 tests/test_agent_mode_context_budget.py）。
    """
    return (
        _WORKFLOW_SCHEMA_DESCRIPTION_HEAD
        + _orchestration_skill_hint()
        + _WORKFLOW_SCHEMA_DESCRIPTION_REDLINES
    )


def _node_list(value: Any) -> list:
    """把顶层 nodes 入参归一为节点列表：JSON 文本按文本解析，单个节点对象包成一元列表。"""
    if isinstance(value, str):
        value = coerce_json_value(value)
    if isinstance(value, Mapping):
        return [dict(value)]
    return list(value) if isinstance(value, (list, tuple)) else []


def _result_envelope(result: Any) -> Mapping[str, Any]:
    if not isinstance(result, Mapping):
        return {}
    data = result.get("data")
    if isinstance(data, Mapping) and isinstance(data.get("result_envelope"), Mapping):
        return data["result_envelope"]
    if isinstance(result.get("result_envelope"), Mapping):
        return result["result_envelope"]
    if {"status", "outputs", "evidence", "artifacts"}.issubset(result):
        return result
    return {}


def collect_result_handles(task_id: str, result: Any) -> list[Dict[str, Any]]:
    """Extract reusable file/artifact handles from one node result."""
    if not isinstance(result, Mapping):
        return []
    data = result.get("data") if isinstance(result.get("data"), Mapping) else {}
    handles: list[Dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add_file(kind: str, value: Any, name: Any = None) -> None:
        if value is None:
            return
        text = str(value).strip()
        identity = ("file_path", text)
        if not text or identity in seen:
            return
        seen.add(identity)
        item: Dict[str, Any] = {
            "source_task_id": str(task_id),
            "handle_type": "file_path",
            "kind": kind,
            "file_path": text,
        }
        if name:
            item["label"] = str(name)
        handles.append(item)

    for ref in data.get("resource_refs") or []:
        if not isinstance(ref, Mapping):
            continue
        resource_id = str(ref.get("resource_id") or "").strip()
        source_session_id = str(ref.get("source_session_id") or "").strip()
        identity = (source_session_id, resource_id)
        if not resource_id or not source_session_id or identity in seen:
            continue
        seen.add(identity)
        handles.append({
            **dict(ref),
            "handle_type": "session_resource",
            "source_task_id": str(task_id),
        })
        ref_path = str(ref.get("file_path") or "").strip()
        if ref_path:
            seen.add(("file_path", ref_path))

    for path in data.get("file_paths") or []:
        add_file("file", path)
    for key in ("file_path", "report_file_path"):
        add_file("file", data.get(key))
    for artifact in _result_envelope(result).get("artifacts") or []:
        if isinstance(artifact, Mapping):
            resource_id = str(artifact.get("resource_id") or "").strip()
            source_session_id = str(artifact.get("source_session_id") or "").strip()
            if resource_id and source_session_id:
                identity = (source_session_id, resource_id)
                if identity not in seen:
                    seen.add(identity)
                    handles.append({
                        **dict(artifact),
                        "handle_type": "session_resource",
                        "source_task_id": str(task_id),
                    })
                continue
            add_file(
                str(artifact.get("kind") or "artifact"),
                artifact.get("path") or artifact.get("file_path"),
                artifact.get("name"),
            )
        else:
            add_file("artifact", artifact)
    return handles


def format_upstream_handles(dependency_results: Mapping[str, Any]) -> str:
    """Render the explicit upstream artifact/file handle block for a dependent node."""
    lines: list[str] = []
    for task_id, result in (dependency_results or {}).items():
        for handle in collect_result_handles(task_id, result):
            label = str(handle.get("label") or handle.get("name") or "").strip()
            name = f" ({label})" if label else ""
            if handle.get("handle_type") == "session_resource":
                details = f"resource: {handle.get('resource_id')}"
                if handle.get("file_path"):
                    details += f"; file_path: {handle['file_path']}"
            else:
                details = f"file_path: {handle.get('file_path')}"
            lines.append(f"- [{handle['source_task_id']}] {handle.get('kind') or 'artifact'}{name}: {details}")
    if not lines:
        return ""
    return (
        "## 上游节点产物（可直接复用，禁止对同一数据源重复查询）\n"
        "资源已由运行时登记并授权；结构化数据使用目标工具的 `file_path` 参数或 "
        "`execute_python` 的 `load_data(file_path)`，文档类文件使用 `read_file`。"
        "不要重新查询已覆盖的数据：\n"
        + "\n".join(lines)
        + "\n"
    )


# 上游 findings 传递预算：数据域节点（工单/巡检/告警等）算出的数值必须能到达
# 下游核验节点，否则核验节点只看到一句 summary 概述，无从引用具体数字。
_UPSTREAM_FINDINGS_CHARS = 6000


def _envelope_findings(node_result: Any, envelope: Mapping[str, Any]) -> list:
    """取上游节点的 findings（含数值的结论条目）。

    信封直接把 findings 放在顶层，或放在 data.structured_result 下
    （submit_result 提交后由运行时归位）。两种形状都要认，否则下游节点
    只拿到 summary 一句概述，看不到上游算出的具体数值。
    """
    direct = envelope.get("findings")
    if isinstance(direct, (list, tuple)):
        return list(direct)
    if isinstance(direct, Mapping):
        return [direct]
    data = node_result.get("data") if isinstance(node_result, Mapping) else None
    structured = data.get("structured_result") if isinstance(data, Mapping) else None
    nested = structured.get("findings") if isinstance(structured, Mapping) else None
    if isinstance(nested, (list, tuple)):
        return list(nested)
    if isinstance(nested, Mapping):
        return [nested]
    return []


def format_upstream_summaries(dependency_results: Mapping[str, Any]) -> str:
    """Pass conclusions, findings values and evidence references — never raw child tool traces.

    下游节点（尤其风险核验类）必须能引用上游算出的数值，否则只能看到一句
    summary 概述。历史上 findings 在这里被整段丢弃，导致核验节点以"资源目录
    只有清单、没有指标数值"为由交出 verified_facts=0 的空结论——子 Agent 明明
    算出了数，交付时却找不到可引用的证据。
    """
    summaries = []
    for task_id, result in (dependency_results or {}).items():
        envelope = _result_envelope(result)
        if not envelope:
            continue
        summaries.append({
            "source_task_id": str(task_id),
            "status": envelope.get("status"),
            "summary": str(envelope.get("summary") or "")[:2000],
            "findings": _cap_findings_for_upstream(_envelope_findings(result, envelope)),
            "evidence": [
                {key: item.get(key) for key in ("ref_id", "kind", "label", "source_task_id")
                 if item.get(key) is not None}
                for item in envelope.get("evidence") or []
                if isinstance(item, Mapping)
            ],
            "uncertainties": [str(item) for item in envelope.get("uncertainties") or []],
            "data_gaps": [str(item) for item in (
                ((envelope.get("outputs") or {}).get("data_gaps") or [])
                if isinstance(envelope.get("outputs"), Mapping)
                else (envelope.get("data_gaps") or [])
            )],
        })
    if not summaries:
        return ""
    return (
        "## 上游节点结论摘要\n"
        "上游资源和文件已通过工作流资源目录导入当前会话，可直接读取；"
        "以下包含上游结论、已算出的关键数值（findings）与证据索引。"
        "findings 已给出的数值可直接引用，不要根据摘要重新查询同一数据源；"
        "findings 未覆盖的维度才算数据缺口：\n"
        + json.dumps(summaries, ensure_ascii=False, default=str)
        + "\n"
    )


def _cap_findings_for_upstream(findings: list, limit: int = _UPSTREAM_FINDINGS_CHARS) -> list:
    """按字节预算裁剪上游 findings，超出时保留前序条目并显式注明截断。"""
    if not findings:
        return []
    kept: list = []
    used = 0
    for item in findings:
        rendered = (
            json.dumps(item, ensure_ascii=False, default=str)
            if not isinstance(item, str)
            else item
        )
        if kept and used + len(rendered) > limit:
            kept.append({
                "note": (
                    f"上游 findings 超出传递预算（已保留 {len(kept)}/{len(findings)} 条），"
                    "剩余条目请按上游产物文件核对"
                )
            })
            break
        kept.append(item)
        used += len(rendered) + 1
    return kept


# 父 Agent 紧凑视图预算：findings（数值结论）必须进上下文，其余全文走落盘文件。
_PARENT_NODE_SUMMARY_CHARS = 2000
_PARENT_NODE_FINDINGS_CHARS = 4000
_PARENT_NODE_EVIDENCE_ITEMS = 20

# 工作流返回正文里的节点摘要预算：观察层截断前必须完整可见。
_NODE_DIGEST_PER_NODE_CHARS = 220
_NODE_DIGEST_MAX_TOTAL_CHARS = 4000
_NODE_DIGEST_SUMMARY_CHARS = 900
# 节点过程上报（report_finding）单条在摘要里的长度
_NODE_FINDING_LINE_CHARS = 300
# 每个节点在正文摘要里最多并入几条过程上报（正文预算内取最近的上报）
_NODE_DIGEST_FINDINGS_PER_NODE = 3


def _node_first_finding_text(envelope: Mapping[str, Any]) -> str:
    """取节点 compact 视图里第一条含数值的 findings 文本。"""
    findings = envelope.get("findings") or []
    if not isinstance(findings, (list, tuple)):
        return ""
    for item in findings:
        if isinstance(item, Mapping):
            statement = str(item.get("statement") or "").strip()
            if statement:
                return statement
            rendered = json.dumps(item, ensure_ascii=False, default=str)
            if rendered.strip("{}[]"):
                return rendered
        elif str(item or "").strip():
            return str(item)
    return ""


def _render_node_digest(
    node_views: Mapping[str, Any],
    node_findings: Mapping[str, Any] | None = None,
) -> str:
    """构造父 Agent 直读的节点结论摘要（每节点一行，含首个数值结论）。

    上游节点算出的数值必须随工具结果正文回传：观察层会把 data 截断，
    正文是父 Agent 无需挖文件就能看到的部分。

    渐进发现（report_finding / 节点 result 信封补齐）单独并入摘要：节点取到
    数值后只在上报里写明、最终信封仍为占位/空结果时，这条发现是唯一能到达
    父运行的通道。历史上曾因只读信封 findings，节点上报的年份数值全部丢失，
    父运行据此答错。
    """
    findings_by_task = node_findings if isinstance(node_findings, Mapping) else {}
    lines: list[str] = []
    used = 0
    for task_id, view in (node_views or {}).items():
        if not isinstance(view, Mapping):
            continue
        envelope = view.get("result_envelope") if isinstance(view.get("result_envelope"), Mapping) else {}
        status = view.get("status") or envelope.get("status") or "unknown"
        text = _node_first_finding_text(envelope) or str(envelope.get("summary") or "").strip()
        text = text[:_NODE_DIGEST_PER_NODE_CHARS]
        line = f"- {task_id} [{status}]: {text}" if text else f"- {task_id} [{status}]"
        reported = _reported_finding_lines(
            findings_by_task.get(task_id), exclude=text
        )
        if reported:
            line = line + "\n  过程上报：" + "；".join(reported)
        if lines and used + len(line) > _NODE_DIGEST_MAX_TOTAL_CHARS:
            lines.append(f"- （其余 {len(node_views) - len(lines)} 个节点结论见 data.node_results / full_results.path）")
            break
        lines.append(line)
        used += len(line) + 1
    if not lines:
        return ""
    return "## 各节点结论摘要\n" + "\n".join(lines)


def _reported_finding_lines(findings: Any, *, exclude: str, limit: int = 3) -> list[str]:
    """取节点上报的发现文本（去重、去掉与信封结论重复的那条）。"""
    lines: list[str] = []
    # 子代理输出形状不可控：非序列一律视为没有上报，避免切片/迭代异常。
    items = list(findings) if isinstance(findings, (list, tuple)) else []
    for item in items:
        text = (
            str(item.get("content") or "").strip()
            if isinstance(item, Mapping)
            else str(item or "").strip()
        )
        if not text:
            continue
        text = text[:_NODE_FINDING_LINE_CHARS]
        if exclude and (text in exclude or exclude in text):
            continue
        if text in lines:
            continue
        lines.append(text)
        if len(lines) >= limit:
            break
    return lines


def _node_digest_one_line(node_views: Mapping[str, Any], *, per_node_chars: int = 70) -> str:
    """summary 字段用的单行节点结论（各节点首个数值短语，分号连接）。"""
    parts: list[str] = []
    for task_id, view in (node_views or {}).items():
        if not isinstance(view, Mapping):
            continue
        envelope = view.get("result_envelope") if isinstance(view.get("result_envelope"), Mapping) else {}
        text = _node_first_finding_text(envelope) or str(envelope.get("summary") or "").strip()
        if text:
            parts.append(f"{task_id}:{text[:per_node_chars]}")
    return "; ".join(parts)


_FENCED_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*[\s\S]*?```", re.IGNORECASE)
_SAFE_WORKFLOW_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")


def _cap_plain_text(value: Any, limit: int) -> str:
    return " ".join(strip_embedded_json_blocks(value).split())[:limit]


def _compact_findings(structured_result: Mapping[str, Any]) -> list:
    """返回 findings（关键数值结论），超预算时截断并注明完整版位置。

    findings 有两种交付形状：list（逐条结论）与 dict（按主题分键，如
    工单域的 order_type_distribution/station_ranking_top20）。dict 形状
    曾被整段丢弃，父视图与上游下发都拿不到数值。
    """
    findings = structured_result.get("findings")
    if isinstance(findings, Mapping):
        findings = [findings]
    if not isinstance(findings, list):
        return []
    kept: list = []
    used = 0
    for item in findings:
        rendered = (
            item if isinstance(item, str)
            else json.dumps(item, ensure_ascii=False, default=str)
        )
        if kept and used + len(rendered) > _PARENT_NODE_FINDINGS_CHARS:
            kept.append({
                "note": (
                    f"findings 超出父上下文预算（已保留 {len(kept)}/{len(findings)} 条），"
                    "完整版见 full_results.path"
                )
            })
            break
        kept.append(dict(item) if isinstance(item, Mapping) else str(item))
        used += len(rendered) + 1
    return kept


def compact_parent_node_result(
    task_id: str,
    node_result: Any,
    *,
    target_mode: str,
    max_iterations: Any = None,
    timeout_seconds: Any = None,
) -> Dict[str, Any]:
    """构建返回给父 Agent 的单节点紧凑视图。

    只保留结论与取数所需字段（summary/findings/evidence/data_gaps/句柄），
    完整节点结果（含结构化输出全文、思考过程、工具轨迹）落盘到
    full_results.path，父 Agent 需要细节时一次性整读。
    """
    envelope = _result_envelope(node_result)
    data = node_result.get("data") if isinstance(node_result.get("data"), Mapping) else {}
    structured = (
        data.get("structured_result")
        if isinstance(data.get("structured_result"), Mapping)
        else {}
    )
    # findings 取数源：优先 structured_result，缺失时回退信封顶层——
    # 数据节点（如工单域）会把 findings 直接交在信封上。
    findings_source = (
        structured if structured.get("findings") is not None else envelope
    )
    metadata = (
        node_result.get("metadata")
        if isinstance(node_result.get("metadata"), Mapping)
        else {}
    )
    summary_source = envelope.get("summary") or node_result.get("result") or ""

    evidence_items = [
        item for item in (envelope.get("evidence") or [])
        if isinstance(item, Mapping)
    ] or [
        item for item in (structured.get("evidence") or [])
        if isinstance(item, Mapping)
    ]
    evidence_view = [
        {
            key: item.get(key)
            for key in ("ref_id", "id", "kind", "label", "source_task_id")
            if item.get(key) is not None
        }
        for item in evidence_items[:_PARENT_NODE_EVIDENCE_ITEMS]
    ]
    artifacts_view = []
    for item in (envelope.get("artifacts") or [])[:_PARENT_NODE_EVIDENCE_ITEMS]:
        if isinstance(item, Mapping):
            # 保留 type/path/description：子信封的图表声明是 {type:"chart",path,...}
            # 形状，只按 kind/name/url 白名单提取会塌缩成空对象，父侧就"看不见"图了
            artifacts_view.append({
                key: item.get(key)
                for key in ("kind", "name", "url", "resource_id", "type", "path", "description")
                if item.get(key) is not None
            })
        elif item:
            artifacts_view.append({"kind": "artifact", "name": str(item)})

    return {
        "task_id": task_id,
        "target_mode": target_mode,
        "status": node_result.get("status") or envelope.get("status"),
        "iterations": metadata.get("iterations"),
        "max_iterations": max_iterations,
        "timeout_seconds": timeout_seconds,
        "result_envelope": {
            "status": envelope.get("status"),
            "summary": _cap_plain_text(summary_source, _PARENT_NODE_SUMMARY_CHARS),
            "findings": _compact_findings(findings_source),
            "evidence": evidence_view,
            "uncertainties": [
                str(item) for item in (envelope.get("uncertainties") or [])[:10]
            ],
            "data_gaps": [
                str(item) for item in (
                    ((envelope.get("outputs") or {}).get("data_gaps") or [])
                    if isinstance(envelope.get("outputs"), Mapping)
                    else (envelope.get("data_gaps") or [])
                )[:10]
            ],
            "artifacts": artifacts_view,
        },
        "file_paths": [str(p) for p in (data.get("file_paths") or [])[:20]],
        "resource_ids": [
            str(ref.get("resource_id"))
            for ref in (data.get("resource_refs") or [])
            if isinstance(ref, Mapping) and ref.get("resource_id")
        ][:20],
    }

class RunAgentWorkflowTool(LLMTool):
    """Coordinator entry point for report/assistant orchestration."""

    def get_function_schema(self):
        from copy import deepcopy

        schema = deepcopy(super().get_function_schema())
        properties = schema["parameters"]["properties"]
        properties["workflow"]["properties"]["nodes"]["items"]["properties"]["target_mode"]["enum"] = dag_node_modes()
        schema["description"] = build_workflow_schema_description()
        return schema

    def __init__(self) -> None:
        super().__init__(
            name="run_agent_workflow",
            description="按任务依赖图并行调度多个 Agent，并汇聚结构化结果。",
            category=ToolCategory.PLANNING,
            requires_context=True,
            function_schema={
                "name": "run_agent_workflow",
                "description": build_workflow_schema_description(),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "describe_mode": {
                                "type": "string",
                                "description": (
                                    "只读查询，不执行编排：传 'modes' 返回全部可委派子模式一行速查；"
                                    "传具体模式名返回该模式完整契约（定位/能做/边界/产出/注意）。"
                                ),
                            },
                            "run_in_background": {
                                "type": "boolean",
                                "description": (
                                    "助手模式默认后台执行并返回 run_id。不要反复查询进度："
                                    "需要等待时用 manage_assistant_runs action=get 传 wait_seconds（如 120）一次阻塞等待；"
                                    "也可先做其他工作或给出阶段答复，委派完成后系统会自动注入结果。"
                                    "显式传 false 同步等待本次结果。其他模式传 true 转入进程内后台。"
                                ),
                            },
                        "workflow": {
                            "type": "object",
                            "description": (
                                "完整 DAG 定义：{workflow_id?, version?, nodes:[{task_id, target_mode, goal, context, "
                                "dependencies, task_contract, result_schema, max_attempts}]}. workflow_id 缺省时自动生成。"
                                "编排由你自主规划；无依赖节点并行，依赖用 dependencies 表达。"
                                "新建时提供 nodes；补图时只提供 workflow_id，并传 extension。"
                                "budget 可限制累计 timeout_seconds/max_nodes/max_retries/max_extensions，"
                                "默认 3600秒/32/16/3；一般保持默认不设——确需设置时按"
                                "单节点硬上限×⌈节点数/并发⌉ 上浮，宁松勿紧，整图预算耗尽会终止全部节点。"
                            ),
                            "properties": {
                                "workflow_id": {"type": "string"},
                                "version": {"type": "string"},
                                "budget": {
                                    "type": "object",
                                    "properties": {
                                        "timeout_seconds": {"type": "number", "exclusiveMinimum": 0},
                                        "max_nodes": {"type": "integer", "minimum": 1},
                                        "max_retries": {"type": "integer", "minimum": 0},
                                        "max_extensions": {"type": "integer", "minimum": 0},
                                    },
                                    "additionalProperties": False,
                                },
                                "nodes": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "required": {"type": "boolean", "description": "默认 true，关键节点；辅助节点失败仍允许部分交付时设 false。"},
                                            "dependency_policy": {"type": "string", "enum": ["all_success", "allow_partial"], "description": "默认所有上游成功；allow_partial 等待上游全部结束后消费成功结果，并显式携带缺口。"},
                                            "when": {
                                                "type": "object", "description": "上游完成后判断分支；也可用 all/any/not 组合叶条件。路径相对于节点完整结果，如 data.result_envelope.outputs.exceedance_count；上游 result_schema 必须要求该字段。",
                                                "properties": {
                                                    "source_task_id": {"type": "string"}, "path": {"type": "string"},
                                                    "op": {"type": "string", "enum": ["eq", "ne", "gt", "ge", "lt", "le", "contains", "nonempty", "exists"]},
                                                    "value": {}, "all": {"type": "array", "items": {"type": "object"}},
                                                    "any": {"type": "array", "items": {"type": "object"}}, "not": {"type": "object"},
                                                },
                                            },
                                            "task_id": {"type": "string"},
                                            "target_mode": {
                                                "type": "string",
                                                "enum": dag_node_modes(),
                                                "description": "目标 Agent 模式；编排前用 describe_mode='<模式名>' 查看该模式定位与边界。",
                                            },
                                            "goal": {"type": "string"},
                                            "context": {"type": "string"},
                                            "dependencies": {"type": "array", "items": {"type": "string"}},
                                            "task_contract": {"type": "object"},
                                            "result_schema": {"type": "object"},
                                            "max_attempts": {"type": "integer", "minimum": 1, "maximum": 3},
                                            "phase": {
                                                "type": "string",
                                                "description": "可选阶段名（用户可读的业务语言），同阶段节点共用一个名字",
                                            },
                                        },
                                        "required": ["task_id", "target_mode", "goal"],
                                    },
                                },
                            },
                        },
                        "max_concurrency": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 8,
                            "description": "同时运行的节点数量，默认4。",
                        },
                        "snapshot": {
                            "type": "object",
                            "description": "可选的上次运行快照；传入后从中断位置恢复。",
                        },
                        "extension": {
                            "type": "object",
                            "description": "父 Agent 检查缺口后在两轮之间补图；从当前父会话加载快照，保留已完成节点。禁止改旧节点或给运行中的图补图。",
                            "properties": {
                                "expected_revision": {"type": "integer", "minimum": 0},
                                "reason": {"type": "string"},
                                "nodes": {"type": "array", "items": {"type": "object"}},
                            },
                            "required": ["expected_revision", "reason", "nodes"],
                        },
                    },
                    "required": ["workflow"],
                },
            },
            version="1.0.0",
        )

    @staticmethod
    def _context_mode(context: Optional[Any]) -> str:
        return str(
            getattr(context, "runtime_mode", None)
            or getattr(context, "manual_mode", None)
            or getattr(getattr(context, "memory_manager", None), "mode", "")
            or ""
        )

    def _record_route_decision(self, context: Optional[Any], kwargs: Mapping[str, Any]) -> None:
        """顶层编排审计（阶段 A）：每次 run_agent_workflow 调用记一行，不按节点重复。

        工作流节点经 call_sub_agent 执行时带 `_workflow_node` 标记，不会重复入账。
        """
        workflow = kwargs.get("workflow")
        nodes = list(workflow.get("nodes") or []) if isinstance(workflow, Mapping) else []
        target_modes = sorted(
            {
                str(node.get("target_mode"))
                for node in nodes
                if isinstance(node, Mapping) and node.get("target_mode")
            }
        )
        runtime_metadata = (
            dict(getattr(context, "runtime_metadata", {}) or {})
            if context is not None
            else {}
        )
        route_decisions.record_route_decision(
            session_id=getattr(context, "session_id", None),
            user_identifier=runtime_metadata.get("user_identifier"),
            parent_mode=self._context_mode(context),
            target_modes=target_modes,
            reason_code=route_decisions.REASON_ASSISTANT_JUDGMENT,
            reason_values={
                "workflow_id": str(workflow.get("workflow_id") or "")[:120]
                if isinstance(workflow, Mapping)
                else "",
                "node_count": len(nodes),
                "extension": bool(kwargs.get("extension")),
            },
        )

    async def execute(self, context=None, **kwargs):
        describe_arg = kwargs.get("describe_mode")
        if isinstance(describe_arg, str) and describe_arg.strip():
            from app.agent.workflow.target_mode_contract import describe_target_mode

            contract_text = describe_target_mode(describe_arg)
            return {
                "status": "success",
                "success": True,
                "result": contract_text,
                "data": {"describe_mode": describe_arg.strip()},
                "metadata": {"schema_version": "workflow.v1", "generator": "run_agent_workflow"},
                "summary": "子模式契约查询已返回",
            }
        # 模型偶发把 DAG 的字段直接摊在顶层（workflow_id + nodes，nodes 还被序列化成
        # JSON 字符串）而不包 workflow（历史轨迹实测）：编排意图明确，按 DAG 组装后
        # 照常执行。
        if kwargs.get("nodes") is not None and not isinstance(
            coerce_json_object(kwargs.get("workflow")), Mapping
        ):
            nodes = _node_list(kwargs.pop("nodes"))
            if nodes:
                workflow = {"nodes": nodes}
                if kwargs.get("workflow_id") is not None:
                    workflow["workflow_id"] = kwargs.pop("workflow_id")
                kwargs["workflow"] = workflow
        self._record_route_decision(context, kwargs)
        if getattr(context, "runtime_mode", None) == "assistant":
            from app.social.assistant_runs import AssistantRunService

            try:
                return await AssistantRunService().launch(
                    context, self._execute_untracked, kwargs, kind="workflow"
                )
            except (ValueError, PermissionError) as exc:
                return self._failure(str(exc))
        return await self._execute_untracked(context=context, **kwargs)

    async def _execute_untracked(
        self,
        context: Optional[Any] = None,
        workflow: Optional[Mapping[str, Any]] = None,
        max_concurrency: int = 4,
        snapshot: Optional[Mapping[str, Any]] = None,
        extension: Optional[Mapping[str, Any]] = None,
        **_: Any,
    ) -> Dict[str, Any]:
        # 模型偶发把整包 DAG 序列化成 JSON 字符串送达（历史轨迹实测）：按对象
        # 解析后照常执行，解析不出对象再走统一的参数错误提示。
        workflow = coerce_json_object(workflow) or workflow
        if not isinstance(workflow, Mapping):
            return self._failure("请提供 workflow DAG 定义（workflow_id + nodes）")
        try:
            definition = dict(workflow)
            if not str(definition.get("workflow_id") or "").strip():
                definition["workflow_id"] = f"workflow-{int(time.time() * 1000)}"
            added_nodes = []
            if extension is not None:
                if not isinstance(extension, Mapping) or snapshot is not None or definition.get("nodes") or definition.get("budget"):
                    return self._failure("补图只接受 workflow_id + extension，并使用当前父会话中的可信快照")
                snapshot = await self._load_parent_snapshot(context, str(definition["workflow_id"]))
                if not snapshot:
                    return self._failure("当前父会话中未找到工作流快照，不能补图")
                if snapshot.get("status") not in {"succeeded", "partial", "failed"}:
                    return self._failure("只能给已经结束一轮执行的工作流补图")
                definition = dict(snapshot["definition"])
                added_nodes = [dict(node) for node in extension.get("nodes") or []]
            # Worker checkpoints use canonical nested payloads; accept both formats.
            def normalize(node: Mapping[str, Any]) -> Dict[str, Any]:
                spec = WorkflowNodeSpec.from_mapping(node)
                normalized = {**dict(node), **spec.payload, "task_id": spec.task_id}
                normalized.pop("input_contracts", None)
                normalized.pop("output_contract", None)
                # Flatten worker payloads before enforcing policy; a stale nested
                # schema must not take precedence over the validated definition.
                normalized.pop("payload", None)
                return normalized
            nodes = [normalize(node) for node in definition.get("nodes") or []]
            added_nodes = [normalize(node) for node in added_nodes]
            for node in [*nodes, *added_nodes]:
                if not node.get("target_mode") or not node.get("goal"):
                    return self._failure(f"节点 {node.get('task_id') or '<unknown>'} 缺少 target_mode 或 goal")
                # 节点预算由系统管理，编排不再输入：幻觉传入的预算键一律丢弃。
                # 超时按模式默认表管理（专家 900s、问数 600s，项目声明的 cap 在
                # prepare_node 二次收口）；迭代步数不注入默认值——未配置即无步数
                # 上限，靠上下文压缩续跑。
                node.pop("max_iterations", None)
                node.pop("timeout_seconds", None)
                limits = _DEFAULT_EXPERT_NODE_TIMEOUTS.get(str(node.get("target_mode")))
                if limits:
                    node.setdefault("timeout_seconds", limits["timeout_seconds"])
            # 报告编排只暴露领域取数与专家节点，禁止综合模式或产出型模式越权。
            runtime_mode = str(
                getattr(context, "runtime_mode", None)
                or getattr(context, "manual_mode", None)
                or getattr(getattr(context, "memory_manager", None), "mode", "")
                or ""
            )
            if extension is not None and snapshot.get("parent_mode") != runtime_mode:
                return self._failure("补图的父模式必须与原工作流一致")
            boundary_error = delegation_error(runtime_mode, [str(node.get("target_mode") or "") for node in [*nodes, *added_nodes]])
            if boundary_error:
                route_decisions.record_route_decision(
                    session_id=getattr(context, "session_id", None),
                    user_identifier=(
                        dict(getattr(context, "runtime_metadata", {}) or {}).get("user_identifier")
                        if context is not None
                        else None
                    ),
                    parent_mode=runtime_mode,
                    target_modes=[
                        str(node.get("target_mode") or "")
                        for node in [*nodes, *added_nodes]
                    ],
                    reason_code=route_decisions.REASON_BOUNDARY_REFUSED,
                    reason_values={"error": str(boundary_error)[:300]},
                )
                return self._failure(boundary_error)
            if runtime_mode == "report" and report_parent_policy() is None:
                # 项目声明 agent_workflow_parents.report 时，子模式边界由上方
                # delegation_error 按项目 child_modes 硬限制，不再叠加共享大气清单；
                # 未声明的项目保持共享层级化问数与领域专家节点约束不变。
                disallowed_nodes = [
                    str(node.get("task_id") or "<unknown>")
                    for node in [*nodes, *added_nodes]
                    if str(node.get("target_mode") or "") not in REPORT_NODE_ALLOWED_MODES
                ]
                if disallowed_nodes:
                    return self._failure(
                        "报告 DAG 子节点仅允许 query_monitoring_station / "
                        "query_monitoring_city / query_forecast / query_component / "
                        "expert_meteorology / expert_analysis / expert_component；"
                        "监测历史按层级拆 query_monitoring_station（站点）或 query_monitoring_city（城市），"
                        "层级不明确先向用户确认口径，不要使用综合问数 query_monitoring 兜底；"
                        "气象与预报用 query_forecast，超站组分取数用 query_component，其他模式不得作为报告子节点。"
                        f"越界节点：{', '.join(disallowed_nodes)}"
                    )
            from app.agent.workflow.project_policy import prepare_node, apply_workflow_limits

            for node in [*nodes, *added_nodes]:
                prepare_node(node)
            max_concurrency = apply_workflow_limits(runtime_mode, definition, max_concurrency)
            # 自由 agent 节点墙钟时间预算（v3 回归，2026-12-01）：必须在 prepare_node
            # 之后注入——项目策略声明 null 时会 pop 节点 timeout_seconds，先注入会被
            # 抹掉。项目声明了值则作为软预算下限参与 max；未声明时由系统下限接管。
            # 专家/固定问数节点保持墙钟默认表，不走时间预算（原地续跑语义不同）。
            for node in [*nodes, *added_nodes]:
                node_mode = str(node.get("target_mode") or "")
                if node_mode in _DEFAULT_EXPERT_NODE_TIMEOUTS or node_mode in _FIXED_QUERY_NODE_MODES:
                    continue
                try:
                    soft = float(node.get("timeout_seconds") or 0.0)
                except (TypeError, ValueError):
                    soft = 0.0
                soft = max(soft, _FREE_NODE_SOFT_TIMEOUT_SECONDS)
                node["timeout_seconds"] = soft
                node["time_budget"] = {
                    "soft_seconds": soft,
                    "hard_seconds": max(soft, _FREE_NODE_HARD_TIMEOUT_SECONDS),
                }
            definition["nodes"] = nodes
            # 节点成果缓存：同 workflow 重提时复用命中节点（依赖闭包完整才复用）
            from app.agent.workflow.result_cache import (
                result_fingerprint,
                cache_namespace,
                node_signature,
                select_reusable_nodes,
                store_node_result,
            )
            from app.agent.workflow.journal import WorkflowJournal

            workflow_journal = WorkflowJournal()
            workflow_id_str = str(definition["workflow_id"])
            parent_session_id = getattr(context, "session_id", None)
            cache_id = cache_namespace(str(parent_session_id or uuid.uuid4().hex), workflow_id_str)
            completed_results = {} if snapshot else select_reusable_nodes(cache_id, nodes, validate_signatures=True)
            if completed_results:
                logger.info(
                    "workflow_cache_nodes_reused",
                    workflow_id=workflow_id_str,
                    tasks=sorted(completed_results),
                )
            sub_agent_tool = self._build_sub_agent_tool()

            async def execute_node(
                node: WorkflowNodeSpec,
                dependency_results: Mapping[str, Any],
                attempt: int,
                retry_context: Optional[Mapping[str, Any]] = None,
            ):
                payload = node.payload
                upstream = ""
                if dependency_results:
                    upstream_handles = [
                        handle
                        for task_id, result in dependency_results.items()
                        for handle in collect_result_handles(task_id, result)
                    ]
                    upstream = format_upstream_summaries(dependency_results)
                else:
                    upstream_handles = []
                context_text = str(payload.get("context") or "") + upstream
                input_gaps = coordinator.node_input_gaps.get(node.task_id)
                if input_gaps:
                    context_text += "\n## 上游证据缺口\n" + json.dumps(input_gaps, ensure_ascii=False) + "\n仅基于成功上游交付带限制的结论；缺失数据不是零，不重新查询缺失来源。\n"
                # 重试续用上次的子会话：失败原因与已交付进度写入上下文
                retry_session_id = None
                if retry_context:
                    retry_session_id = str(retry_context.get("session_id") or "") or None
                    previous_error = str(retry_context.get("error") or "")[:300]
                    retry_validation_errors = [
                        item
                        for item in (retry_context.get("validation_errors") or [])
                        if isinstance(item, Mapping)
                    ][:20]
                    if retry_session_id or previous_error or retry_validation_errors:
                        context_text += (
                            "\n## 重试说明\n"
                            f"上一轮执行未通过结果校验：{previous_error or '未交付结构化结果'}。\n"
                            "该会话保留了上轮已完成的工作，请在其基础上修正并交付，不要从零重做。\n"
                        )
                    if retry_validation_errors:
                        # 字段级校验明细：只给"未通过"摘要时子 Agent 无法定位
                        # 修复点，只能盲跑重试；明细与同会话修复轮同源同格式。
                        context_text += (
                            "上一轮结构化校验失败明细（逐项修正后重新交付）：\n"
                            + json.dumps(retry_validation_errors, ensure_ascii=False)
                            + "\n"
                        )
                    progress = retry_context.get("progress") or {}
                    delivered = progress.get("delivered_files") or []
                    if delivered:
                        context_text += (
                            "上一轮已交付文件（可直接复用，勿重复生成）：\n"
                            + "\n".join(f"- {path}" for path in delivered)
                            + "\n请核对剩余交付物并继续完成。\n"
                        )
                    findings = retry_context.get("findings") or []
                    if findings:
                        context_text += (
                            "上一轮已上报的关键发现（已被保留，勿重复上报，直接沿用）：\n"
                            + "\n".join(
                                f"- [{item.get('tag') or '发现'}] {item.get('content')}"
                                for item in findings
                                if isinstance(item, Mapping) and item.get("content")
                            )
                            + "\n"
                        )
                result = await sub_agent_tool.execute(
                    context=context,
                    target_mode=payload["target_mode"],
                    goal=payload["goal"],
                    context_str=context_text,
                    task_id=f"{definition['workflow_id']}:{node.task_id}",
                    parent_task_id=str(definition["workflow_id"]),
                    task_contract=payload.get("task_contract"),
                    result_schema=payload.get("result_schema"),
                    max_iterations=node.max_iterations,
                    # 自由 agent 节点的墙钟时间预算：子 Agent 运行时取消轮次硬限，
                    # 按软预算续跑、空转熔断、硬上限前收尾交付（app.agent.runtime.time_budget）；
                    # 预算耗尽为非重试终态，不占工作流重试预算。
                    _time_budget=payload.get("time_budget"),
                    session_id=retry_session_id,
                    # 结构化修复轮独立于节点重试预算：修复在同会话内进行，
                    # 成本 ~1 分钟且保住全部已有工作，只要带 result_schema 就值得跑满 2 轮。
                    repair_attempts=2 if payload.get("result_schema") else max(0, min(node.max_attempts - 1, 2)),
                    _force_isolated_session=True,
                    # 节点执行不记顶层路由审计（见 _record_route_decision）。
                    _workflow_node=True,
                    _upstream_handles=upstream_handles,
                    _on_session_started=lambda child_session_id: coordinator.bind_node_session(
                        node.task_id, child_session_id
                    ),
                    # 升级提问（escalate）：子 Agent 阻塞性问题挂起本节点，
                    # 记档进 coordinator 快照推给前端；用户作答后原地续跑。
                    _escalation_observer=coordinator.record_escalation,
                    # 渐进发现（report_finding）：中间结论实时进 journal/快照，
                    # 前端实时可见，节点失败后随 salvage 保留。
                    _finding_observer=coordinator.record_finding,
                )
                return result

            coordinator = WorkflowCoordinator(
                definition,
                executor=execute_node,
                max_concurrency=max(1, min(int(max_concurrency or 4), 8)),
                snapshot=snapshot,
                persist=lambda current: self._persist_parent_snapshot(context, {
                    **current, "parent_mode": runtime_mode,
                    "max_concurrency": max(1, min(int(max_concurrency or 4), 8)),
                }),
                completed_results=completed_results,
                journal=workflow_journal,
            )
            if not coordinator.parent_run:
                from app.services.model_trajectory import current_trajectory_ref

                parent_ref = current_trajectory_ref(include_tool_call_id=True)
                if parent_ref:
                    coordinator.parent_run = {**parent_ref, "tool": "run_agent_workflow"}
            workflow_registry = self._build_workflow_registry()
            await workflow_registry.register(
                str(definition["workflow_id"]),
                coordinator,
                session_id=getattr(context, "session_id", None) if context is not None else None,
            )
            try:
                if extension is not None:
                    # Check again under the live registry claim: a preceding
                    # parent round may have finished while this call was loading.
                    latest = await self._load_parent_snapshot(context, str(definition["workflow_id"]))
                    if (
                        not latest
                        or latest.get("revision", 0) != extension["expected_revision"]
                        or latest != snapshot
                    ):
                        raise ValueError("workflow revision conflict")
                    if latest.get("status") not in {"succeeded", "partial", "failed"}:
                        raise ValueError("cannot extend a running workflow")
                    coordinator.extend(added_nodes, expected_revision=extension["expected_revision"], reason=extension["reason"])
                    nodes += added_nodes
                snapshot = await coordinator.run()
            finally:
                pending_persistence = list(getattr(context, "workflow_persistence_tasks", set())) if context is not None else []
                if pending_persistence:
                    await asyncio.gather(*pending_persistence, return_exceptions=True)
                await workflow_registry.unregister(
                    str(definition["workflow_id"]), coordinator
                )
            succeeded = snapshot["status"] == "succeeded"
            if parent_session_id:
                # Reuse individually validated successes even if another branch failed.
                for cached_node in nodes:
                    cached_task_id = str(cached_node.get("task_id") or "")
                    cached_result = snapshot["node_results"].get(cached_task_id)
                    if isinstance(cached_result, Mapping):
                        store_node_result(
                            cache_id,
                            cached_task_id,
                            str(cached_node.get("goal") or ""),
                            str(cached_node.get("target_mode") or ""),
                            cached_result,
                            signature=node_signature(cached_node),
                            dependency_hashes={
                                str(dependency): result_fingerprint(
                                    snapshot["node_results"][str(dependency)]
                                )
                                for dependency in (cached_node.get("dependencies") or [])
                                if str(dependency) in snapshot["node_results"]
                            },
                        )
            resources = result_resource_declarations(
                str(snapshot["workflow_id"]),
                snapshot["node_results"],
            )
            session_id = getattr(context, "session_id", None) if context is not None else None
            # 配额暂停 → 到点自动续跑（对齐 ZCode quota-resume）：inline 与
            # durable 路径都经过这里，挂 Redis 唤醒器，worker 扫描到点投递。
            quota_pause = snapshot.get("quota_pause") if isinstance(snapshot, Mapping) else None
            quota_resume_scheduled = False
            if isinstance(quota_pause, Mapping) and quota_pause.get("reset_at") and session_id:
                quota_resume_scheduled = await schedule_quota_resume(
                    session_id,
                    str(snapshot["workflow_id"]),
                    float(quota_pause["reset_at"]),
                    source="run_agent_workflow",
                )
            full_results = self._write_full_results(session_id, str(snapshot["workflow_id"]), snapshot)
            if full_results and full_results.get("declaration"):
                resources = [*resources, full_results["declaration"]]
            # 父 Agent 只拿紧凑视图：结论摘要 + findings 数值 + 文件句柄；
            # 完整节点结果已落盘（full_results.path），不再内联 snapshot/node 全文。
            node_views = {
                str(node.get("task_id") or ""): compact_parent_node_result(
                    str(node.get("task_id") or ""),
                    snapshot["node_results"][str(node.get("task_id") or "")],
                    target_mode=str(node.get("target_mode") or ""),
                    max_iterations=node.get("max_iterations"),
                    timeout_seconds=node.get("timeout_seconds"),
                )
                for node in nodes
                if isinstance(snapshot["node_results"].get(str(node.get("task_id") or "")), Mapping)
            }
            result_data = {
                "workflow_id": snapshot["workflow_id"],
                "status": snapshot["status"],
                "revision": snapshot.get("revision", 0),
                "budget_state": snapshot.get("budget_state", {}),
                "node_usage": snapshot.get("node_usage", {}),
                "quota_pause": dict(quota_pause) if isinstance(quota_pause, Mapping) else None,
                "delivery": snapshot.get("delivery", {}),
                # 渐进发现摘要：失败/被阻断节点的发现优先（envelope 可能缺失），
                # 供父 Agent 在最终视图组织"抢救到了什么"。这里只带末尾若干条：
                # data 会被观察层截断，正文摘要（_render_node_digest）才是必达通道。
                "node_findings": {
                    task_id: findings[-_NODE_DIGEST_FINDINGS_PER_NODE:]
                    for task_id, findings in (snapshot.get("node_findings") or {}).items()
                    if findings
                },
                "node_statuses": {task_id: node["status"] for task_id, node in snapshot["graph"].items()},
                "node_decisions": snapshot.get("node_decisions", {}),
                "node_input_gaps": snapshot.get("node_input_gaps", {}),
                "node_results": node_views,
                "node_errors": snapshot["node_errors"],
                "node_lineage": snapshot["node_lineage"],
                "full_results": (
                    {
                        "path": full_results["path"],
                        "note": (
                            "各节点完整结果（结构化输出全文、工具轨迹、文件句柄）。"
                            "envelope.findings 已含关键数值；assistant 助手通过 read_session_resource "
                            "读取已登记的本文件；其他有文件权限的模式用 read_file 一次整读，不要分页反复读。"
                        ),
                    }
                    if full_results else None
                ),
            }
            salvage = snapshot.get("delivery", {}).get("salvage") or []
            salvaged_files = sum(len(item.get("delivered_files") or []) for item in salvage)
            if succeeded:
                result_message = "工作流已完成"
            elif isinstance(quota_pause, Mapping) and quota_pause.get("reset_at"):
                from datetime import datetime as _dt

                reset_text = _dt.fromtimestamp(float(quota_pause["reset_at"])).strftime("%H:%M")
                result_message = (
                    f"模型配额已耗尽，工作流已暂停；预计 {reset_text} 配额重置后自动恢复执行"
                    if quota_resume_scheduled
                    else f"模型配额已耗尽，工作流已暂停；配额重置后可手动恢复执行"
                )
            elif salvaged_files:
                # 失败抢救优先呈现（对齐 ZCode delivery guidance：先说抢救到了什么）
                result_message = (
                    f"部分任务完成；{len(salvage)} 个未成功节点在失败前已交付 "
                    f"{salvaged_files} 份中间产物（见 delivery.salvage），可先行采用并说明缺口"
                    if snapshot["status"] == "partial"
                    else f"工作流未完成；已从失败节点抢救 {salvaged_files} 份中间产物（见 delivery.salvage）"
                )
            else:
                result_message = (
                    "部分任务完成，可交付已有成果并说明缺口"
                    if snapshot["status"] == "partial"
                    else "工作流未完成"
                )
            # 节点摘要随 result 正文回传：观察层会把工具结果截断到几 KB，
            # data.node_results（含 findings 数值）常被截掉，父 Agent 只剩一句
            # "工作流执行完成"，被迫用 execute_python 分批挖结果文件——历史上
            # 一次周度风险分析因此多付约 25 次工具调用。摘要直接进正文，
            # 父 Agent 免挖即得各节点结论。
            # 过程上报（report_finding）同样并入：节点只用上报写明数值、
            # 信封却交付了占位/空结果时，这是唯一到达父运行的通道。
            node_digest = _render_node_digest(node_views, result_data.get("node_findings"))
            if node_digest:
                result_message = result_message + "\n\n" + node_digest
            summary_message = (
                "工作流执行完成" if succeeded
                else "工作流部分完成，存在证据缺口" if snapshot["status"] == "partial"
                else "工作流执行失败或被取消"
            )
            summary_one_line = _node_digest_one_line(node_views)
            if summary_one_line:
                summary_message = f"{summary_message}；节点结论：{summary_one_line}"
            return {
                "status": "success" if succeeded else snapshot["status"],
                # A usable partial delivery is a valid tool observation; do not
                # trigger generic tool-error handling or hide its resources.
                "success": snapshot["status"] in {"succeeded", "partial"},
                "result": result_message,
                "data": result_data,
                "metadata": {
                    "schema_version": "workflow.v1",
                    "generator": "run_agent_workflow",
                    "workflow_id": snapshot["workflow_id"],
                },
                "summary": summary_message[:_NODE_DIGEST_SUMMARY_CHARS],
                "resources": resources,
            }
        except (TypeError, ValueError, KeyError) as exc:
            return self._failure(f"工作流定义无效：{exc}")
        except Exception as exc:
            return self._failure(f"工作流执行失败：{exc}")

    @staticmethod
    def _write_full_results(
        session_id: Optional[str],
        workflow_id: str,
        snapshot: Mapping[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """把完整节点结果写入统一资源目录并登记为会话资源。

        对照 ZCode 的后台子代理契约：大结果落盘（outputFile），父上下文只拿
        指针；落盘失败不影响工作流返回（指针置空即可）。
        """
        if not session_id:
            return None
        try:
            from app.tools.resource_declarations import primary_file
            from app.utils.path_config import format_agent_path, get_sessions_dir

            target_dir = get_sessions_dir() / f"agent_session_{session_id}" / "data"
            target_dir.mkdir(parents=True, exist_ok=True)
            # workflow_id is model/user supplied. Keep normal IDs readable, but
            # never allow separators or traversal components into session data.
            if _SAFE_WORKFLOW_ID_RE.fullmatch(workflow_id):
                file_stem = workflow_id
            else:
                file_stem = "id-" + hashlib.sha256(workflow_id.encode()).hexdigest()[:24]
            path = (target_dir / f"workflow_{file_stem}_node_results.json").resolve()
            if target_dir.resolve() not in path.parents:
                raise ValueError("workflow result path escaped session data directory")
            payload = {
                "workflow_id": workflow_id,
                "status": snapshot.get("status"),
                "definition": snapshot.get("definition") or {},
                "node_results": snapshot.get("node_results") or {},
                "node_errors": snapshot.get("node_errors") or {},
                "node_lineage": snapshot.get("node_lineage") or {},
                # 诊断关联：工作流挂回发起它的父运行/工具调用，节点挂回真实子运行。
                "parent_run": snapshot.get("parent_run") or {},
                "node_sessions": snapshot.get("node_sessions") or {},
                "node_runs": snapshot.get("node_runs") or {},
                "node_statuses": {
                    str(task_id): node.get("status")
                    for task_id, node in (snapshot.get("graph") or {}).items()
                    if isinstance(node, Mapping)
                },
            }
            path.write_text(
                json.dumps(payload, ensure_ascii=False, default=str),
                encoding="utf-8",
            )
            declaration = primary_file(
                path,
                group_key=(
                    "run_agent_workflow:file:"
                    + hashlib.sha256(str(path).encode()).hexdigest()[:16]
                ),
                tool_name="run_agent_workflow",
                role="output",
                label=f"工作流完整结果 {workflow_id}",
                metadata={"workflow_id": workflow_id},
            )
            declaration["kind"] = "data"
            declaration["format"] = "json"
            return {"path": format_agent_path(path), "declaration": declaration}
        except Exception as exc:
            # 落盘只是父上下文的补充通道，失败不能拖垮工作流返回。
            logger.warning(
                "workflow_full_results_persist_failed",
                workflow_id=workflow_id,
                session_id=session_id,
                error=str(exc),
            )
            return None

    @staticmethod
    async def _load_parent_snapshot(context: Any, workflow_id: str) -> Optional[Mapping[str, Any]]:
        session_id = getattr(context, "session_id", None)
        if not session_id:
            return None
        from app.agent.session.session_resolver import load_session_for_mode
        session = await load_session_for_mode(
            session_id,
            mode=getattr(context, "session_storage_mode", None) or getattr(context, "runtime_mode", None),
            include_messages=False,
        )
        if session is None:
            return None
        return (session.metadata.get("workflow_coordinators") or {}).get(workflow_id)

    @staticmethod
    def _build_workflow_registry():
        from app.agent.workflow.registry import active_workflow_registry
        return active_workflow_registry

    @staticmethod
    def _build_sub_agent_tool():
        from app.tools.agent_tools.call_sub_agent import CallSubAgentTool

        return CallSubAgentTool()


    @staticmethod
    def _persist_parent_snapshot(context: Optional[Any], snapshot: Mapping[str, Any]) -> None:
        """Keep the coordinator checkpoint with the parent conversation when available."""
        session_id = getattr(context, "session_id", None) if context is not None else None
        if not session_id:
            return
        workflow_id = str(snapshot.get("workflow_id") or "").strip()
        if not workflow_id:
            return
        mode = getattr(context, "runtime_mode", None) if context is not None else None
        persistence_lock = getattr(context, "workflow_persistence_lock", None)
        if persistence_lock is None:
            persistence_lock = asyncio.Lock()
            setattr(context, "workflow_persistence_lock", persistence_lock)

        async def save_async() -> None:
            async with persistence_lock:
                try:
                    # Route through the mode-aware resolver so report/expert sessions
                    # (DB-backed) and social sessions (file-backed) both persist to
                    # the store the read APIs actually consult.
                    from app.agent.session.session_resolver import (
                        load_session_for_mode,
                        save_session_metadata_for_mode,
                    )

                    session = await load_session_for_mode(
                        session_id,
                        mode=mode,
                        include_messages=False,
                    )
                    if session is None:
                        return
                    workflows = dict(session.metadata.get("workflow_coordinators") or {})
                    workflows[workflow_id] = dict(snapshot)
                    session.metadata["workflow_coordinators"] = workflows
                    await save_session_metadata_for_mode(
                        session,
                        mode=mode,
                        update_timestamp=True,
                    )
                except Exception as exc:
                    # Checkpointing must never turn a successfully running node into
                    # a failed node; the coordinator still returns the in-memory
                    # snapshot.
                    logger.warning(
                        "workflow_snapshot_persistence_failed",
                        session_id=session_id,
                        workflow_id=workflow_id,
                        error=str(exc),
                    )
                    return
                finally:
                    # Durable workers need the terminal snapshot even if session
                    # metadata persistence is unavailable. Resource persistence
                    # remains best-effort, but event delivery must not depend on it.
                    event_sink = getattr(context, "workflow_event_sink", None)
                    if callable(event_sink):
                        event_sink(dict(snapshot))

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(save_async())
        pending = getattr(context, "workflow_persistence_tasks", None)
        if pending is None:
            pending = set()
            setattr(context, "workflow_persistence_tasks", pending)
        pending.add(task)
        task.add_done_callback(pending.discard)

    @staticmethod
    def _failure(message: str) -> Dict[str, Any]:
        return {
            "status": "failed",
            "success": False,
            "result": message,
            "data": {},
            "metadata": {"schema_version": "workflow.v1", "generator": "run_agent_workflow"},
            "summary": message,
        }
