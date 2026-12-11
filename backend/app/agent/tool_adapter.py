"""
Tool Adapter for ReAct Agent - 单一注册源适配器

将global_tool_registry中的工具（LLMTool）适配为ReAct Agent可用的格式。

核心功能：
1. 统一从 global_tool_registry 读取工具
2. 标准化输入输出格式（符合UDF v1.0和v3.0规范）
3. 提供工具描述和schema
4. 自动记录调用统计和性能指标

注意：现在是完全单一注册源，不允许独立注册工具。
"""

from typing import AbstractSet, Dict, Any, List, Mapping, Optional, Callable, Tuple
from datetime import datetime
import copy
import json
import re
import structlog
from app.agent.context.data_result_policy import (
    persist_large_inline_data,
    shape_data_result_for_context,
)
from app.agent.context.data_shape import compact_shape
from app.utils.sql_filter_coverage import augment_sql_result_with_filter_coverage

# 单一工具注册源
from app.tools import global_tool_registry

from app.agent.runtime.mode_capabilities import supports_native_multimodal

logger = structlog.get_logger()

NATIVE_MULTIMODAL_HIDDEN_TOOLS = frozenset({"analyze_image"})

# 固定问数工作流模式：不暴露 read_file，execute_python 的手册引用对其是无效指引。
QUERY_WORKFLOW_MODES = frozenset({
    "query_monitoring",
    "query_monitoring_station",
    "query_monitoring_city",
    "query_forecast",
})

# 问数模式下的 SQL 查询工具：数据形状已随结果注入上下文，
# describe_table 参数与相关指引不再暴露。
QUERY_WORKFLOW_SQL_TOOLS = frozenset({
    "execute_crawler_sql_query",
    "execute_sql_query",
    "execute_postgres_sql_query",
})


def _strip_sentences(text: str, keywords: tuple[str, ...]) -> str:
    """按句剥离包含任一关键词的句子（关键词命中即整句移除）。"""
    sentences = re.split(r"(?<=[。])", text)
    kept = [
        sentence for sentence in sentences
        if sentence and not any(keyword in sentence for keyword in keywords)
    ]
    return "".join(kept).strip()


def _remove_manual_sentences(text: str) -> str:
    """去掉文本中引用规范手册/read_file 的句子（问数模式无该工具）。"""
    return _strip_sentences(text, (".md", "手册", "read_file"))


def _query_mode_sql_query_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """问数子 Agent 的 SQL 查询 schema：剥离 describe_table 参数与相关指引。

    数据形状已随查询结果注入上下文，describe_table 的"先看结构再查询"流程
    对问数模式是多余轮次；其他模式仍使用原始 schema。
    """
    adapted = copy.deepcopy(schema)
    parameters = adapted.get("parameters") if isinstance(adapted.get("parameters"), dict) else {}
    properties = parameters.get("properties")
    if isinstance(properties, dict) and "describe_table" in properties:
        properties = {key: value for key, value in properties.items() if key != "describe_table"}
        adapted["parameters"] = {**parameters, "properties": properties}
    required = adapted.get("parameters", {}).get("required")
    if isinstance(required, list) and "describe_table" in required:
        adapted["parameters"] = {
            **adapted["parameters"],
            "required": [item for item in required if item != "describe_table"],
        }
    adapted["description"] = _strip_sentences(
        str(adapted.get("description") or ""), ("describe_table",)
    )
    return adapted


def _query_mode_execute_python_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """问数子 Agent 的 execute_python schema：剥离规范手册/read_file 引用。

    与 _native_multimodal_read_file_schema 同款的多模式 schema 适配：
    其他模式仍使用原始描述，问数模式看到的手册指引被整体移除。
    """
    adapted = copy.deepcopy(schema)
    adapted["description"] = _remove_manual_sentences(str(adapted.get("description") or ""))
    parameters = adapted.get("parameters")
    code_property = (parameters or {}).get("properties", {}).get("code")
    if isinstance(code_property, dict) and code_property.get("description"):
        code_property = dict(code_property)
        code_property["description"] = _remove_manual_sentences(str(code_property["description"]))
        properties = dict(parameters["properties"])
        properties["code"] = code_property
        adapted["parameters"] = {**parameters, "properties": properties}
    return adapted


def _native_multimodal_read_file_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Expose native multimodal image attachment while hiding legacy image analysis."""
    multimodal_schema = copy.deepcopy(schema)
    multimodal_schema["description"] = (
        "读取文件或目录内容，支持文本分页、PDF、DOCX、PPTX、Word XML、Markdown。"
        "不要读取查询或分析工具返回的会话数据文件：少量结果已由查询工具完整返回，大量结果的处理使用 execute_python，避免占用模型上下文。"
        "图片文件默认以原生多模态附件返回；如需兼容旧的 OCR/图片分析流程，才设置 as_multimodal_attachment=false。"
        "PDF/DOCX/PPTX 默认会生成前端可查看的预览；预览失败不影响文本读取。"
        "Excel文件不由 read_file 读取，需使用 execute_python。"
        "大文本默认100KB限制；分页读取按行范围读取，避免为小范围请求加载整个文件。"
        "不返回base64，避免浪费上下文。"
    )
    properties = multimodal_schema.get("parameters", {}).get("properties", {})
    properties.pop("auto_analyze", None)
    properties.pop("analysis_type", None)
    properties["as_multimodal_attachment"] = {
        "type": "boolean",
        "description": "所有Agent模式均支持原生多模态；默认返回图片附件。仅在需要使用旧 OCR/图片分析流程时设置为 false。本轮用户上传图片已经由输入自动挂载，不需要再读取。",
        "default": True,
    }
    return multimodal_schema


# ========================================
# 核心工具适配器（基于LLMTool）
# ========================================

def convert_openai_to_anthropic_schema(tool_schema: Dict[str, Any]) -> Dict[str, Any]:
    """
    将 OpenAI Function Calling schema 转换为 Anthropic tools schema。

    兼容输入：
    - {"name": "...", "description": "...", "parameters": {...}}
    - {"type": "function", "function": {...}}
    """
    if not isinstance(tool_schema, dict):
        return tool_schema

    if tool_schema.get("type") == "function" and isinstance(tool_schema.get("function"), dict):
        tool_schema = tool_schema["function"]

    return {
        "name": tool_schema.get("name", "unknown_tool"),
        "description": tool_schema.get("description", ""),
        "input_schema": tool_schema.get("parameters", {"type": "object", "properties": {}}),
    }

async def call_llm_tool(tool_name: str, /, *args, **kwargs) -> Dict[str, Any]:
    """
    通用LLM工具调用适配器（符合UDF v1.0规范）

    Args:
        tool_name: 工具名称（从 global_tool_registry 获取）；仅位置参数——工具自身的
            业务参数可能同名（如 list_session_resources 按生成工具筛选的 tool_name），
            可按关键字传入时不加限定就会撞成 "multiple values for argument"
        context: ExecutionContext实例（可选）
        **kwargs: 工具参数

    Returns:
        {
            "status": "success|failed|partial|empty",
            "success": bool,
            "data": Any,
            "metadata": Dict,
            "summary": str
        }
    """
    if len(args) > 1:
        raise TypeError(f"call_llm_tool expected at most 1 positional context argument, got {len(args)}")

    context = args[0] if args else None
    runtime_context = kwargs.pop("__execution_context", None)
    if runtime_context is not None:
        context = runtime_context

    start_time = datetime.now()
    try:
        # 从单一注册源获取工具
        tool = global_tool_registry.get_tool(tool_name)

        if not tool:
            error_msg = f"工具不存在: {tool_name}"
            logger.error(
                "llm_tool_not_found",
                tool=tool_name,
                available_tools=global_tool_registry.list_tools()
            )
            return {
                "status": "failed",
                "success": False,
                "error": error_msg,
                "data": [],
                "metadata": {
                    "tool_name": tool_name,
                    "available_tools": global_tool_registry.list_tools()
                },
                "summary": f"❌ {error_msg}"
            }

        if not tool.is_available():
            error_msg = f"工具不可用: {tool_name}"
            logger.warning(
                "llm_tool_not_available",
                tool=tool_name,
                status=getattr(tool, 'status', 'unknown')
            )
            return {
                "status": "failed",
                "success": False,
                "error": error_msg,
                "data": [],
                "metadata": {
                    "tool_name": tool_name,
                    "status": getattr(tool, 'status', 'unknown')
                },
                "summary": f"❌ {error_msg}"
            }

        tool_data = global_tool_registry.get_tool_data(tool_name)
        requires_context = tool_data.get("requires_context", False) if tool_data else False

        if context is None and requires_context and "context" in kwargs:
            context = kwargs.pop("context")

        # 执行工具（传递context，如果工具需要的话）
        # 【修复】对于需要data_context_manager的工具，正确处理已注入的data_context_manager
        # 注意：expert_executor通过位置参数传递execution_context，需要在这里正确处理
        execution_context = context  # 重命名便于理解
        data_context_manager = None

        # 【关键修复】首先检查kwargs中是否已经有data_context_manager（从expert_executor注入）
        if 'data_context_manager' in kwargs:
            data_context_manager = kwargs['data_context_manager']
            logger.debug(
                "data_context_manager_from_kwargs",
                tool=tool_name,
                source="expert_executor_injection"
            )
        # 如果kwargs中没有，才从execution_context提取
        elif execution_context is not None:
            # 【修复】ExecutionContext 的属性是 data_manager，不是 data_context_manager
            if hasattr(execution_context, 'data_manager'):
                data_context_manager = execution_context.data_manager
                logger.debug(
                    "data_context_manager_extracted",
                    tool=tool_name,
                    has_data_manager=data_context_manager is not None,
                    data_manager_type=type(data_context_manager).__name__ if data_context_manager else None
                )
            elif hasattr(execution_context, 'get_data_manager'):
                data_context_manager = execution_context.get_data_manager()

        exec_kwargs = kwargs.copy()
        # call_sub_agent exposes a legacy business field named ``context``;
        # keep it distinct from the injected ExecutionContext argument.
        if (
            tool_name == "call_sub_agent"
            and execution_context is not None
            and isinstance(exec_kwargs.get("context"), str)
        ):
            exec_kwargs["context_text"] = exec_kwargs.pop("context")
        # 移除 data_context_manager（如果来自 kwargs），后续按工具类型选择性注入
        exec_kwargs.pop('data_context_manager', None)

        # 注入依赖（基于工具属性动态判断）
        if data_context_manager is not None:
            requires_context = tool_data.get("requires_context", False) if tool_data else False

            if requires_context and 'data_context_manager' not in exec_kwargs:
                exec_kwargs['data_context_manager'] = data_context_manager
                logger.debug(
                    "data_context_manager_injected",
                    tool=tool_name,
                    requires_context=requires_context,
                )

        from app.tools.utility.file_read_state import session_read_scope

        # 执行工具
        # 文件读取状态按会话隔离：避免新会话拿到“重复读取已省略”的存根但
        # 上下文里并没有上一次正文，导致模型误以为已经读取过。
        session_id = (
            getattr(execution_context, "session_id", None)
            if execution_context is not None
            else None
        )
        with session_read_scope(session_id):
            # 根据 requires_context 标志决定是否传递 ExecutionContext
            if execution_context is not None and requires_context:
                # 数据分析工具：需要 ExecutionContext
                # execute(self, context, ...)
                result = await tool.execute(execution_context, **exec_kwargs)
                logger.debug(
                    "tool_executed_with_context",
                    tool=tool_name,
                    has_context=True
                )
            else:
                # 办公助手工具、任务管理工具：不需要 ExecutionContext
                # execute(self, **kwargs)
                # wants_context：签名按 kwargs 接收 context 的工具（如 edit_file
                # 的源码修复授权需要定时任务上下文，但保持位置参数兼容）。
                tool_instance = tool_data.get("tool") if tool_data else None
                if (
                    execution_context is not None
                    and getattr(tool_instance, "wants_context", False)
                    and "context" not in exec_kwargs
                ):
                    exec_kwargs["context"] = execution_context
                result = await tool.execute(**exec_kwargs)
                logger.debug(
                    "tool_executed_without_context",
                    tool=tool_name,
                    has_context=False,
                    requires_context=requires_context
                )

        # 标准化返回格式（符合UDF v1.0）
        execution_time = (datetime.now() - start_time).total_seconds()
        public_result = _standardize_tool_result(tool_name, result, execution_time)
        public_result = augment_sql_result_with_filter_coverage(
            public_result,
            exec_kwargs.get("sql"),
        )
        result_success = bool(public_result.get("success", False))
        result_error_summary = ""
        if not result_success:
            # 工具未抛异常但返回失败（如 SQL 白名单拒绝、参数校验失败）：
            # 摘要进入统计的最近错误环形缓冲，供后续针对性优化。
            result_error_summary = str(
                public_result.get("error")
                or public_result.get("summary")
                or ""
            ).strip()[:180]
        global_tool_registry.record_execution(
            tool_name,
            success=result_success,
            execution_time=execution_time,
            error_summary=result_error_summary or None,
        )
        public_result = persist_large_inline_data(
            public_result,
            context=execution_context,
            tool_name=tool_name,
        )
        return shape_data_result_for_context(public_result)

    except Exception as e:
        execution_time = (datetime.now() - start_time).total_seconds()
        error_msg = f"工具 {tool_name} 执行失败: {str(e)}"

        logger.error(
            "llm_tool_call_failed",
            tool=tool_name,
            error=str(e),
            execution_time=execution_time,
            exc_info=True
        )
        global_tool_registry.record_execution(
            tool_name,
            success=False,
            execution_time=execution_time,
            error_summary=f"{type(e).__name__}: {str(e)[:180]}",
        )

        return {
            "status": "failed",
            "success": False,
            "error": str(e),
            "data": [],
            "metadata": {
                "tool_name": tool_name,
                "execution_time": execution_time,
                "error_type": type(e).__name__
            },
            "summary": f"❌ {error_msg[:50]}"
        }


def _standardize_tool_result(tool_name: str, result: Any, execution_time: float) -> Dict[str, Any]:
    """
    验证工具返回结果是否符合UDF v1.0或v2.0统一数据格式

    支持两种标准格式：
    1. UDF v1.0: status, success, data, metadata, summary
    2. UDF v2.0: status, success, data或visuals, metadata, summary

    核心要求：
    - status: success|failed|partial|empty
    - success: bool
    - metadata: 工具元信息（必须包含schema_version字段）
    - summary: 摘要信息
    - data或visuals: 数据内容（v2.0工具使用visuals，v1.0工具使用data）
    """
    # 验证标准格式
    if isinstance(result, dict):
        # 检查核心必需字段
        required_core_fields = ["status", "success", "metadata", "summary"]
        has_core_fields = all(key in result for key in required_core_fields)

        # 检查是否有数据字段（data或visuals）
        has_data_field = "data" in result or "visuals" in result

        # 验证schema_version（v2.0要求）
        schema_version = result.get("metadata", {}).get("schema_version")
        is_v2_format = schema_version in ["v2.0", "2.0", "v2"]

        if has_core_fields and has_data_field:
            # ✅ 标准格式验证通过
            return result
        else:
            # ❌ 非标准格式，需要转换
            missing_fields = [k for k in required_core_fields if k not in result]
            if not has_data_field:
                missing_fields.append("data或visuals")

            logger.warning(
                "tool_result_format_conversion",
                tool=tool_name,
                missing_fields=missing_fields,
                current_format="non-standard",
                schema_version=schema_version,
                message="Converting non-standard format to UDF v1.0"
            )

            # 转换为标准格式
            converted_result = _convert_to_standard_format(result, tool_name, execution_time)
            return converted_result

    # 非字典结果，包装为标准格式（容错处理）
    logger.warning(
        "tool_result_not_dict",
        tool=tool_name,
        result_type=type(result).__name__,
        message="Wrapping non-dict result into standard format"
    )

    return {
        "status": "success",
        "success": True,
        "data": result,
        "metadata": {
            "tool_name": tool_name,
            "execution_time": execution_time
        },
        "summary": f"✅ {tool_name} 执行成功"
    }


def _convert_to_standard_format(result: Dict[str, Any], tool_name: str, execution_time: float) -> Dict[str, Any]:
    """
    将非标准格式的工具结果转换为UDF标准格式

    Args:
        result: 原始工具结果
        tool_name: 工具名称
        execution_time: 执行时间

    Returns:
        转换后的标准格式结果
    """
    try:
        # 提取基本信息
        status = result.get("status", "success")
        # ✅ 修复：根据 status 字段推断 success 值，而不是默认为 True
        # 如果工具没有返回 success 字段，通过 status 推断
        if "success" in result:
            success = result["success"]
            if success is False and status == "success":
                status = "failed"
        else:
            # 如果有 error 字段，标记为失败
            if "error" in result:
                success = False
                status = result.get("status", "failed")
            else:
                # 根据 status 推断
                success = (status == "success")

        # 处理数据字段
        data = result.get("data")
        visuals = result.get("visuals")
        metadata = result.get("metadata", {})

        # ✅ 修复：根据 success 状态生成默认 summary
        if "summary" in result:
            summary = result["summary"]
        else:
            if success:
                summary = f"✅ {tool_name} 执行完成"
            else:
                summary = f"❌ {tool_name} 执行失败"
                if "error" in result:
                    summary += f": {result['error'][:50]}"

        # 确保metadata包含必要信息
        if "tool_name" not in metadata:
            metadata["tool_name"] = tool_name
        if "execution_time" not in metadata:
            metadata["execution_time"] = execution_time
        # ✅ 修复：自动添加 generator 字段（用于 loop.py 中识别工具类型）
        # generator 字段在 UDF v2.0 规范中广泛使用，表示"生成这个结果的工具"
        if "generator" not in metadata:
            metadata["generator"] = tool_name

        # 构建标准格式
        standard_result = {
            "status": status,
            "success": success,
            "metadata": metadata,
            "summary": summary
        }

        for key in ("error", "error_code", "required_action", "current_refs", "diagnostics"):
            if key in result:
                standard_result[key] = result[key]

        passthrough_fields = (
            "resources",
            "refs",
            "llm_resume",
            "data_ids",
            "report_data_id",
            "context_refs",
            "content_preview",
            "stdout",
            "file_path",
            "file_paths",
            "data_id",
            "report_file_path",
            "report_file_paths",
            "source_file_path",
            "source_file_paths",
            "source_report_file_path",
            "source_report_file_paths",
            "record_count",
            "count",
            "row_count",
            "total_count",
            "total_records",
            "original_count",
            "returned_records",
            "sample_count",
            "warnings",
            "visual_ids",
            "data_shape",
            "data_shapes",
            # Jiangsu workspace commands must survive result normalization.
            "ui_command",
        )
        for key in passthrough_fields:
            if key not in result:
                continue
            value = result[key]
            # 形状元数据统一截断后进上下文：SQL 工具把完整 data_shape 挂在结果上，
            # 宽表完整列清单单次数 KB；紧凑行（前 N 列 + columns_total）已够导航。
            if key == "data_shape" and isinstance(value, Mapping):
                value = compact_shape(value)
            elif key == "data_shapes" and isinstance(value, Mapping):
                value = {
                    path: compact_shape(shape) if isinstance(shape, Mapping) else shape
                    for path, shape in value.items()
                }
            standard_result[key] = value

        # 无 data/visuals 的结果，内容可以全在顶层自定义键上（语义目录 describe 类：
        # cube/semantic_context/time_dimensions/value_dictionary/cubes）。上面是白名单
        # 透传，这些键会被整块丢弃——曾导致 describe_cube 只剩一句 summary 进模型上下文，
        # 模型拿不到成员目录而误判"该能力不存在"（2026-12-07 莲花山设备维护查询）。
        # 这里把剩余未处理键收进 data，保证任何工具的非 data 载荷都能被模型看到。
        if data is None and visuals is None:
            handled = set(standard_result) | {
                "status", "success", "metadata", "summary", "data", "visuals", "plugin",
            }
            residual = {key: value for key, value in result.items() if key not in handled}
            if residual:
                data = residual

        # 添加数据字段（优先使用visuals，如果不存在则使用data）
        if visuals is not None:
            standard_result["visuals"] = visuals
            standard_result["data"] = None  # v2.0格式不使用data
        elif data is not None:
            standard_result["data"] = data
            standard_result["visuals"] = []  # v1.0格式不包含visuals

        logger.info(
            "tool_result_converted_to_standard_format",
            tool=tool_name,
            original_fields=list(result.keys()),
            converted_fields=list(standard_result.keys()),
            has_visuals="visuals" in standard_result,
            has_data="data" in standard_result
        )

        return standard_result

    except Exception as e:
        logger.error(
            "tool_result_conversion_failed",
            tool=tool_name,
            error=str(e),
            exc_info=True
        )

        # 转换失败，返回错误格式
        return {
            "status": "failed",
            "success": False,
            "data": None,
            "visuals": [],
            "metadata": {
                "tool_name": tool_name,
                "execution_time": execution_time,
                "error": f"Format conversion failed: {str(e)}"
            },
            "summary": f"❌ {tool_name} 格式转换失败: {str(e)[:50]}"
        }


# ========================================
# 智能采样辅助函数
# ========================================

def _smart_sample_data_for_load(data: List[Dict], max_records: int) -> Tuple[List[Dict], Dict[str, Any]]:
    """
    智能采样数据（用于load_data_from_memory工具）

    策略：
    1. 优先保留首尾数据（时间序列的起点和终点）
    2. 中间部分均匀采样

    Args:
        data: 原始数据列表
        max_records: 最大保留记录数

    Returns:
        (采样后的数据, 采样信息)
    """
    n = len(data)
    if n <= max_records:
        return data, {"strategy": "no_sampling", "retention_ratio": 1.0}

    # 分配采样比例
    head_ratio = 0.3  # 前30%的记录
    tail_ratio = 0.3  # 后30%的记录
    middle_ratio = 0.4  # 中间40%的记录

    head_count = int(max_records * head_ratio)
    tail_count = int(max_records * tail_ratio)
    middle_count = max_records - head_count - tail_count

    # 采样首部
    head_sample = data[:head_count]

    # 采样尾部
    tail_sample = data[-tail_count:] if tail_count > 0 else []

    # 采样中间部分（均匀采样）
    middle_start = head_count
    middle_end = n - tail_count
    middle_data = data[middle_start:middle_end]

    if middle_count > 0 and len(middle_data) > 0:
        step = max(1, len(middle_data) // middle_count)
        middle_sample = middle_data[::step][:middle_count]
    else:
        middle_sample = []

    sampled = head_sample + middle_sample + tail_sample
    sampled = sampled[:max_records]  # 确保不超过max_records

    return sampled, {
        "strategy": "head_tail_middle_sampling",
        "head_samples": len(head_sample),
        "middle_samples": len(middle_sample),
        "tail_samples": len(tail_sample),
        "retention_ratio": len(sampled) / n,
        "original_count": n,
        "sampled_count": len(sampled)
    }


def get_react_agent_tool_registry() -> Dict[str, Callable]:
    """
    获取ReAct Agent可用的工具注册表（单一注册源）

    Returns:
        工具字典 {"tool_name": async_function}
    """
    tool_registry = {}

    # ========================================
    # 1. 核心LLM工具（从单一注册源 global_tool_registry）
    # ========================================
    # 🔍 调试日志：输出全局工具注册表中的所有工具
    global_tools = global_tool_registry.list_tools()
    logger.info(
        "get_react_agent_tool_registry_debug",
        total_global_tools=len(global_tools),
        all_tools=global_tools
    )

    for tool_name in global_tools:
        # 为每个工具创建一个闭包，避免延迟绑定问题
        def make_tool_wrapper(name: str):
            async def tool_wrapper(**kwargs):
                return await call_llm_tool(name, **kwargs)
            tool_wrapper.__name__ = name
            # 从注册表获取工具描述
            tool_data = global_tool_registry.get_tool_data(name)
            description = tool_data.get("metadata", {}).get("description", f"Call {name} tool")
            tool_wrapper.__doc__ = description
            tool = tool_data.get("tool")
            if tool is not None:
                # WorkflowTool 系（quick_trace 等）不继承 LLMTool，可能没有
                # 并发语义属性；工作流编排有副作用，缺省按串行/非只读处理。
                tool_wrapper.is_read_only = getattr(
                    tool, "is_read_only", lambda _args=None: False
                )
                tool_wrapper.concurrency_policy = getattr(
                    tool, "concurrency_policy", "serial"
                )
            return tool_wrapper

        tool_wrapper = make_tool_wrapper(tool_name)
        tool_registry[tool_name] = tool_wrapper

    # 🔍 调试日志：输出最终工具注册表
    final_tools = list(tool_registry.keys())
    logger.info(
        "react_agent_tool_registry_created",
        total_tools=len(tool_registry),
        tools=final_tools
    )

    return tool_registry


# ========================================
# 工具Schema定义（用于LLM Function Calling）
# ========================================

def get_tool_schemas(
    mode: Optional[str] = None,
    allowed_tool_names: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """
    获取工具Schema定义（单一注册源）

    Returns:
        Schema列表，用于LLM Function Calling
    """
    from app.agent.prompts.tool_registry import AGENT_HIDDEN_TOOL_NAMES

    schemas = []

    requested_order = [
        name for name in dict.fromkeys(allowed_tool_names or [])
        if name not in AGENT_HIDDEN_TOOL_NAMES
    ]
    allowed_tools = set(requested_order) if allowed_tool_names is not None else None
    if allowed_tools is None and mode:
        from app.agent.prompts.tool_registry import get_tools_by_mode
        allowed_tools = set(get_tools_by_mode(mode).keys())

    # ========================================
    # 1. 从 global_tool_registry 获取所有工具的 Schema
    # ========================================
    for tool_data in global_tool_registry.get_all_tools():
        tool = tool_data["tool"]
        if tool.is_available():
            if tool.name in AGENT_HIDDEN_TOOL_NAMES:
                continue
            if tool.name in NATIVE_MULTIMODAL_HIDDEN_TOOLS:
                continue
            if allowed_tools is not None and tool.name not in allowed_tools:
                continue
            schema = tool.get_function_schema()
            if tool.name in {"run_agent_workflow", "call_sub_agent"} and mode:
                from app.agent.workflow.project_policy import scope_delegation_schema
                schema = scope_delegation_schema(schema, mode)
            if supports_native_multimodal(mode) and tool.name == "read_file":
                schema = _native_multimodal_read_file_schema(schema)
            if mode in QUERY_WORKFLOW_MODES and tool.name == "execute_python":
                schema = _query_mode_execute_python_schema(schema)
            if mode in QUERY_WORKFLOW_MODES and tool.name in QUERY_WORKFLOW_SQL_TOOLS:
                schema = _query_mode_sql_query_schema(schema)
            schemas.append(schema)

    if allowed_tool_names is not None:
        schemas_by_name = {schema["name"]: schema for schema in schemas}
        schemas = [schemas_by_name[name] for name in requested_order if name in schemas_by_name]

    logger.info("tool_schemas_generated", count=len(schemas))

    return schemas


def get_detailed_schemas_for_tools(
    tool_names: List[str],
    mode: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    按需获取指定工具的详细Schema（第二阶段）

    Args:
        tool_names: 需要详细Schema的工具名称列表
        mode: 可选Agent模式，用于应用该模式的schema适配

    Returns:
        指定工具的完整Schema列表
    """
    all_schemas = get_tool_schemas(mode=mode)
    detailed_schemas = [
        schema for schema in all_schemas
        if schema["name"] in tool_names
    ]

    logger.info("detailed_schemas_loaded",
                requested=len(tool_names),
                found=len(detailed_schemas))

    return detailed_schemas


# ========================================
# Deferred Tools 存根化（tool_search 按需注入 schema）
# ========================================

# 全 schema 不超过该字符数的工具不值得存根化：省不了多少上下文，
# 反而让模型多付一轮 tool_search 往返。
DEFERRED_STUB_SCHEMA_CHAR_FLOOR = 600

# 存根描述上限（摘要 + 提示行整体）：存根只回答「这个工具能不能干这件事」，
# 用法与契约走 tool_search 与工具文档。超过此长度说明又在往存根里塞使用说明
# （2026-12-09 实测：35 个存根的描述共 17K 字符，比参数契约还大 6 倍，
# 存根化只省了参数、没省描述）。
DEFERRED_STUB_DESCRIPTION_CAP = 160

_DEFERRED_STUB_HINT = "［参数契约未常驻］先 tool_search 查本工具名取完整契约。"

_SENTENCE_SEPARATORS = ("。", "！", "？", ". ")


def _first_sentence(text: str, limit: int) -> str:
    """取描述首句作存根摘要；首句超限时按 limit 截断。

    中英混排：中文按句号/感叹/问号断句，英文按 ``. `` 断句；取最先出现且不超
    限的断点，避免「首句本身 200 字」时在半截词上截断。
    """
    flat = " ".join((text or "").split())
    if not flat:
        return ""
    ends = []
    for separator in _SENTENCE_SEPARATORS:
        index = flat.find(separator)
        if index != -1:
            ends.append(index + len(separator))
    within = [end for end in ends if end <= limit]
    return flat[: min(within)] if within else flat[:limit]


def declared_stub_summary(tool_name: str) -> Optional[str]:
    """工具声明的存根摘要（LLMTool.summary，带外字段，不进 provider schema）。

    未声明、未注册或摘要为空时返回 None，由调用方回退到描述首句。
    """
    try:
        tool_data = global_tool_registry.get_tool_data(tool_name)
    except Exception:  # noqa: BLE001 — 摘要解析失败不阻断存根化
        return None
    tool = (tool_data or {}).get("tool")
    summary = getattr(tool, "summary", None)
    if isinstance(summary, str) and summary.strip():
        return summary.strip()
    return None


def make_stub_schema(
    schema: Dict[str, Any], summary: Optional[str] = None
) -> Dict[str, Any]:
    """把完整 schema 降为薄存根：name + 一句路由摘要，参数契约替换为宽松对象。

    存根只承担路由判断（要不要用这个工具），不承担用法教学。完整描述与契约由
    tool_search 按需返回——其候选集取全量 schema（见 ToolSearchTool._deferred_candidates），
    不受存根瘦身影响，检索召回不退化。

    Args:
        schema: 完整 schema。
        summary: 工具显式声明的一句摘要；为空时回退到描述首句。
    """
    description = schema.get("description") or ""
    route_budget = DEFERRED_STUB_DESCRIPTION_CAP - len(_DEFERRED_STUB_HINT) - 1
    declared = (summary or "").strip()
    if declared:
        # 显式摘要超预算同样是回退信号：截断保证上限是硬约束，守门测试会报出来。
        route = declared if len(declared) <= route_budget else declared[:route_budget].rstrip()
    else:
        route = _first_sentence(description, route_budget)
    return {
        "name": schema.get("name") or schema.get("function", {}).get("name"),
        "description": f"{route}\n{_DEFERRED_STUB_HINT}".strip(),
        # 宽松参数对象：模型盲调不被 schema 拦截（executor 按名分发，
        # 工具自行校验），失败时兜底注入完整 schema（错误信息即召回钩子）。
        "parameters": {"type": "object", "properties": {}, "additionalProperties": True},
    }


def collect_called_deferred_tools(
    conversation_history: List[Dict[str, Any]],
    deferred_names: AbstractSet[str],
) -> set:
    """从会话历史派生已实际调用过的 deferred 工具（调用即升级，跨轮次持久）。

    ZCode collectToolSearchHistory 的派生思想：历史是发现状态的唯一来源，
    不维护独立可变状态（与历史失步即 bug 源）。本仓库语义下只派生
    assistant 消息里的 tool_use（模型调用过 = 下一轮起换回全 schema）；
    检索命中不升级——tool_search 结果本身已在历史里，升级会造成契约双份
    占上下文。历史 append-only（KV-cache 友好），tool_use 块不会被结果
    投影/降采样裁掉，派生稳定。
    """
    if not deferred_names:
        return set()
    discovered = set()
    for message in conversation_history or []:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                name = block.get("name")
                if name in deferred_names:
                    discovered.add(name)
    return discovered


def apply_deferred_tool_stubs(
    tool_schemas: List[Dict[str, Any]],
    *,
    deferred_names: AbstractSet[str],
    discovered_names: AbstractSet[str] = frozenset(),
) -> Tuple[List[Dict[str, Any]], int, int]:
    """对未发现的 deferred 工具套用存根。

    Args:
        tool_schemas: _run_planner_stream 组装完成的 OpenAI 风格 schema 列表
        deferred_names: 本模式存根化候选集（tool_registry.compute_deferred_tool_names）
        discovered_names: 已升级工具（模型已调用过，本轮换回全 schema）

    Returns:
        (新列表, 存根化数量, 估算节省字符数)。小工具（全 schema ≤
        DEFERRED_STUB_SCHEMA_CHAR_FLOOR）豁免存根化。
    """
    if not deferred_names:
        return list(tool_schemas), 0, 0
    discovered = set(discovered_names or ())
    stubbed = 0
    saved_chars = 0
    result: List[Dict[str, Any]] = []
    for schema in tool_schemas:
        name = schema.get("name") or schema.get("function", {}).get("name")
        if name in deferred_names and name not in discovered:
            original_chars = len(json.dumps(schema, ensure_ascii=False, default=str))
            if original_chars > DEFERRED_STUB_SCHEMA_CHAR_FLOOR:
                stub = make_stub_schema(schema, declared_stub_summary(name))
                stub_chars = len(json.dumps(stub, ensure_ascii=False, default=str))
                saved_chars += original_chars - stub_chars
                stubbed += 1
                result.append(stub)
                continue
        result.append(schema)
    return result, stubbed, saved_chars


def get_tool_metadata() -> Dict[str, Any]:
    """
    获取所有工具的元数据（用于调试和监控）

    Returns:
        工具元数据字典
    """
    metadata = {}

    for tool_name in global_tool_registry.list_tools():
        tool_data = global_tool_registry.get_tool_data(tool_name)
        if tool_data:
            metadata[tool_name] = {
                "priority": tool_data.get("priority"),
                "version": tool_data.get("version"),
                "category": tool_data.get("category"),
                "requires_context": tool_data.get("requires_context"),
                "return_schema": tool_data.get("return_schema", {}),
                "metadata": tool_data.get("metadata", {}),
                "test_samples": tool_data.get("test_samples", []),
                "registered_at": tool_data.get("registered_at"),
                "stats": global_tool_registry.get_stats().get(tool_name, {})
            }

    return metadata

