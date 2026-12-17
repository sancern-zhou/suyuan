"""江西项目噪声工具注册。"""

import importlib

from app.tools import is_project_tool_enabled, logger


def register_regional_queries(registry, context):
    # 江西项目专属噪声数据查询工具（共享注册器的 regional_queries 入口）
    if is_project_tool_enabled(
        context,
        "jiangxi-noise",
        "get_jiangxi_noise_data",
    ):
        try:
            from app.project_config.extensions.jiangxi.backend.noise.tool import GetJiangxiNoiseDataTool

            registry.register(GetJiangxiNoiseDataTool(), priority=48)
            logger.info("tool_loaded", tool="get_jiangxi_noise_data")
        except ImportError as e:
            logger.warning(
                "tool_import_failed",
                tool="get_jiangxi_noise_data",
                error=str(e),
            )


def register_jiangxi_queries(registry, context):
    # 江西项目专属：噪声统计评价考核 / 趋势对比 / 噪声源与事件 / 运行状态 / 站点目录
    jiangxi_extra_tools = (
        (
            "get_jiangxi_noise_statistics",
            "GetJiangxiNoiseStatisticsTool",
            "stats_tool",
            49,
        ),
        (
            "get_jiangxi_noise_trends",
            "GetJiangxiNoiseTrendsTool",
            "trends_tool",
            50,
        ),
        (
            "get_jiangxi_noise_events",
            "GetJiangxiNoiseEventsTool",
            "events_tool",
            51,
        ),
        (
            "get_jiangxi_noise_runtime_status",
            "GetJiangxiNoiseRuntimeStatusTool",
            "runtime_tool",
            52,
        ),
        (
            "get_jiangxi_noise_directory",
            "GetJiangxiNoiseDirectoryTool",
            "directory_tool",
            53,
        ),
        (
            "get_jiangxi_noise_alarm_analysis",
            "GetJiangxiNoiseAlarmAnalysisTool",
            "alarm_analysis_tool",
            54,
        ),
        (
            "get_jiangxi_noise_compliance",
            "GetJiangxiNoiseComplianceTool",
            "compliance_tool",
            55,
        ),
        (
            "search_jiangxi_noise_apis",
            "SearchJiangxiNoiseApisTool",
            "api_discovery_tool",
            56,
        ),
        (
            "describe_jiangxi_noise_api",
            "DescribeJiangxiNoiseApiTool",
            "api_discovery_tool",
            57,
        ),
        (
            "call_jiangxi_noise_api",
            "CallJiangxiNoiseApiTool",
            "api_discovery_tool",
            58,
        ),
    )
    for tool_name, class_name, module_name, priority in jiangxi_extra_tools:
        if is_project_tool_enabled(context, "jiangxi-noise", tool_name):
            try:
                module = importlib.import_module(
                    f"app.project_config.extensions.jiangxi.backend.noise.{module_name}"
                )
                registry.register(getattr(module, class_name)(), priority=priority)
                logger.info("tool_loaded", tool=tool_name)
            except ImportError as e:
                logger.warning(
                    "tool_import_failed",
                    tool=tool_name,
                    error=str(e),
                )


# 分别挂接共享注册器中的地域查询和通用查询阶段，避免重复注册基础数据工具。
REGISTRARS = {
    "regional_queries": register_regional_queries,
    "queries": register_jiangxi_queries,
}
