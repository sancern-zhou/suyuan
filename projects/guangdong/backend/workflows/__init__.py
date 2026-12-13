"""广东站点日报和小时采集的计划任务入口。"""

from .station_operation import register_daily_report_workflow, register_hourly_collect_workflow


def register():
    register_daily_report_workflow()
    register_hourly_collect_workflow()
