"""
新标准统计报表查询工具（guangdong 分支自有副本）

原共享层 tools/query/query_new_standard_report 已随死代码清理（main 995e2a04a）移除；
query_gd_suncere 生产链复用其计算函数，故整包 vendor 到 guangdong 专属路径。
工具类 QueryNewStandardReportTool 未在任何模式/白名单注册，仅函数级复用。
"""

from app.tools.guangdong.new_standard_report.tool import (
    QueryNewStandardReportTool,
    calculate_date_segments,
    calculate_province_wide_stats,
    execute_query_new_standard_report,
    query_day_data_by_segment,
)

__all__ = [
    "QueryNewStandardReportTool",
    "calculate_date_segments",
    "calculate_province_wide_stats",
    "execute_query_new_standard_report",
    "query_day_data_by_segment",
]
