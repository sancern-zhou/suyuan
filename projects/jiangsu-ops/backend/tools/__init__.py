"""项目工具按共享注册阶段挂接，保留同优先级工具的插入顺序。"""

from app.tools import _loading_tool, is_project_tool_enabled, logger


def build_ops_tool():
    # 江苏必须使用项目源库契约，禁止降级到共享表清单。
    from app.tools.query.jiangsu_ops_source_contract import (
        JiangsuSourceSQLQueryTool,
        build_jiangsu_ops_contract,
    )
    return JiangsuSourceSQLQueryTool(contract=build_jiangsu_ops_contract())


def register_queries(registry, context):
    # 通用SQL执行工具
    try:
        from app.tools.query.execute_sql_query.tool import ExecuteSQLQueryTool, ExecuteTenderSQLQueryTool
        registry.register(ExecuteSQLQueryTool(project_id=context.manifest.project), priority=47)
        logger.info("tool_loaded", tool="execute_sql_query")
        registry.register(ExecuteTenderSQLQueryTool(), priority=47)
        logger.info("tool_loaded", tool="execute_tender_sql_query")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="execute_sql_query", error=str(e))

    # 江苏运维主题数据集受控SQL（部署新增: jiangsu_mart 语义层, agent_reader 只读）
    with _loading_tool("execute_jiangsu_mart_sql"):
        from app.tools.query.jiangsu_ops_sql_query.tool import ExecuteJiangsuOpsSQLQueryTool
        registry.register(ExecuteJiangsuOpsSQLQueryTool(), priority=47)

    # 江苏运维指标语义层（部署新增 2026-10-02: Cube Core REST, 口径唯一免SQL）
    try:
        from app.tools.query.jiangsu_cube_metrics.tool import JiangsuQueryMetricsTool
        registry.register(JiangsuQueryMetricsTool(), priority=47)
        logger.info("tool_loaded", tool="jiangsu_query_metrics")
    except ImportError as e:
        logger.warning("tool_import_failed", tool="jiangsu_query_metrics", error=str(e))

    # 源库/ODS 同步一致性周检（只读；供自定义定时任务调用）
    if is_project_tool_enabled(context, "legacy", "jiangsu_check_sync_consistency"):
        try:
            from app.tools.jiangsu.sync_consistency import JiangsuSyncConsistencyTool

            registry.register(JiangsuSyncConsistencyTool(), priority=55)
            logger.info("tool_loaded", tool="jiangsu_check_sync_consistency")
        except ImportError as e:
            logger.warning(
                "tool_import_failed", tool="jiangsu_check_sync_consistency", error=str(e)
            )

    # 智能事件中心 PostgreSQL 结构化查询工具（按模式注入事件中心表白名单）。
    if is_project_tool_enabled(context, "legacy", "execute_smart_event_sql_query"):
        try:
            from app.tools.jiangsu.execute_smart_event_sql_query.tool import ExecuteSmartEventSQLQueryTool

            registry.register(ExecuteSmartEventSQLQueryTool(), priority=47)
            logger.info("tool_loaded", tool="execute_smart_event_sql_query")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="execute_smart_event_sql_query", error=str(e))


def register_audit(registry, context):
    if any(is_project_tool_enabled(context, "legacy", tool_name) for tool_name in {
        "jiangsu_fetch_station_data",
        "jiangsu_fetch_city_data",
        "jiangsu_fetch_district_data",
        "jiangsu_query_statistics",
    }):
        try:
            from app.tools.jiangsu.station_data import JiangsuStationDataTool
            from app.tools.jiangsu.query_tools import (
                JiangsuCityDataTool,
                JiangsuDistrictDataTool,
                JiangsuStatisticsTool,
            )
            for tool in (JiangsuStationDataTool(), JiangsuCityDataTool(), JiangsuDistrictDataTool(), JiangsuStatisticsTool()):
                registry.register(tool, priority=50)
                logger.info("tool_loaded", tool=tool.name)
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_data_tools", error=str(e))

    if is_project_tool_enabled(context, "legacy", "jiangsu_resolve_geography"):
        try:
            from app.tools.jiangsu.query_tools import JiangsuGeographyResolverTool
            registry.register(JiangsuGeographyResolverTool(), priority=50)
            logger.info("tool_loaded", tool="jiangsu_resolve_geography")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_resolve_geography", error=str(e))

    if is_project_tool_enabled(context, "legacy", "jiangsu_fetch_alarm_records"):
        try:
            from app.tools.jiangsu.alarm_records import JiangsuAlarmRecordsTool
            registry.register(JiangsuAlarmRecordsTool(), priority=51)
            logger.info("tool_loaded", tool="jiangsu_fetch_alarm_records")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_fetch_alarm_records", error=str(e))

    if is_project_tool_enabled(context, "legacy", "jiangsu_smart_event_workspace"):
        try:
            from app.tools.jiangsu.smart_event_workspace import JiangsuSmartEventWorkspaceTool

            registry.register(JiangsuSmartEventWorkspaceTool(), priority=51)
            logger.info("tool_loaded", tool="jiangsu_smart_event_workspace")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_smart_event_workspace", error=str(e))

    if is_project_tool_enabled(context, "legacy", "jiangsu_fetch_event_judgment"):
        try:
            from app.tools.jiangsu.event_judgment import JiangsuEventJudgmentTool

            registry.register(JiangsuEventJudgmentTool(), priority=51)
            logger.info("tool_loaded", tool="jiangsu_fetch_event_judgment")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_fetch_event_judgment", error=str(e))

    if is_project_tool_enabled(context, "legacy", "jiangsu_update_smart_event_dispatch_draft"):
        try:
            from app.tools.jiangsu.smart_event_dispatch_draft import (
                JiangsuUpdateSmartEventDispatchDraftTool,
            )

            registry.register(JiangsuUpdateSmartEventDispatchDraftTool(), priority=52)
            logger.info("tool_loaded", tool="jiangsu_update_smart_event_dispatch_draft")
        except ImportError as e:
            logger.warning(
                "tool_import_failed", tool="jiangsu_update_smart_event_dispatch_draft", error=str(e)
            )

    if is_project_tool_enabled(context, "legacy", "jiangsu_fetch_work_order_review_context"):
        try:
            from app.tools.jiangsu.workbench_review_context import (
                JiangsuWorkOrderReviewContextTool,
            )

            registry.register(JiangsuWorkOrderReviewContextTool(), priority=51)
            logger.info("tool_loaded", tool="jiangsu_fetch_work_order_review_context")
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_fetch_work_order_review_context", error=str(e))

    if any(is_project_tool_enabled(context, "legacy", tool_name) for tool_name in {
        "jiangsu_fetch_attendance_records", "jiangsu_fetch_station_directory",
        "jiangsu_query_operations_graph", "jiangsu_analyze_work_order_tracks",
        "jiangsu_fetch_door_access_records", "jiangsu_fetch_device_ledger",
    }):
        try:
            from app.tools.jiangsu.operations_analysis import (
                JiangsuAttendanceRecordsTool,
                JiangsuDeviceLedgerTool,
                JiangsuDoorAccessRecordsTool,
                JiangsuWorkOrderTrackAnalysisTool,
                JiangsuOperationsKnowledgeGraphTool,
                JiangsuStationDirectoryTool,
            )
            for tool in (
                JiangsuAttendanceRecordsTool(),
                JiangsuWorkOrderTrackAnalysisTool(),
                JiangsuStationDirectoryTool(),
                JiangsuOperationsKnowledgeGraphTool(),
                JiangsuDoorAccessRecordsTool(),
                JiangsuDeviceLedgerTool(),
            ):
                if is_project_tool_enabled(context, "legacy", tool.name):
                    registry.register(tool, priority=52)
                    logger.info("tool_loaded", tool=tool.name)
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_operations_analysis_tools", error=str(e))

    if any(is_project_tool_enabled(context, "legacy", tool_name) for tool_name in {
        "jiangsu_get_device_control_state",
        "jiangsu_prepare_device_control",
        "jiangsu_execute_device_control",
        "jiangsu_prepare_fault_work_order",
    }):
        try:
            from app.tools.jiangsu.device_control import (
                JiangsuDeviceControlExecuteTool,
                JiangsuDeviceControlPrepareTool,
                JiangsuDeviceControlStateTool,
            )
            from app.tools.jiangsu.work_order_dispatch import JiangsuFaultWorkOrderDraftTool
            for tool in (
                JiangsuDeviceControlStateTool(),
                JiangsuDeviceControlPrepareTool(),
                JiangsuDeviceControlExecuteTool(),
                JiangsuFaultWorkOrderDraftTool(),
            ):
                if is_project_tool_enabled(context, "legacy", tool.name):
                    registry.register(tool, priority=53)
                    logger.info("tool_loaded", tool=tool.name)
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_device_control_tools", error=str(e))

    if any(is_project_tool_enabled(context, "legacy", tool_name) for tool_name in {
        "jiangsu_fetch_station_alarm_logs",
        "jiangsu_fetch_fault_work_orders",
        "jiangsu_fetch_fault_work_order_detail",
        "jiangsu_fetch_auto_inspection",
        "jiangsu_fetch_network_inspection_summary",
        "jiangsu_fetch_station_environment_history",
        "jiangsu_fetch_qc_task_history",
        "jiangsu_fetch_qc_task_status",
        "jiangsu_fetch_qc_run_logs",
        "jiangsu_fetch_qc_monitoring_curve",
        "jiangsu_fetch_review_evidence",
    }):
        try:
            from app.tools.jiangsu.fault_diagnosis import (
                JiangsuAutoInspectionTool,
                JiangsuFaultWorkOrderDetailTool,
                JiangsuFaultWorkOrdersTool,
                JiangsuNetworkInspectionSummaryTool,
                JiangsuReviewEvidenceTool,
                JiangsuStationEnvironmentHistoryTool,
                JiangsuQcMonitoringCurveTool,
                JiangsuQcRunLogTool,
                JiangsuQcTaskHistoryTool,
                JiangsuQcTaskStatusTool,
                JiangsuStationAlarmLogsTool,
            )
            for tool in (
                JiangsuStationAlarmLogsTool(), JiangsuFaultWorkOrdersTool(), JiangsuFaultWorkOrderDetailTool(),
                JiangsuAutoInspectionTool(),
                JiangsuNetworkInspectionSummaryTool(), JiangsuStationEnvironmentHistoryTool(),
                JiangsuQcTaskHistoryTool(), JiangsuQcTaskStatusTool(), JiangsuQcRunLogTool(), JiangsuQcMonitoringCurveTool(),
                JiangsuReviewEvidenceTool(),
            ):
                if is_project_tool_enabled(context, "legacy", tool.name):
                    registry.register(tool, priority=54)
                    logger.info("tool_loaded", tool=tool.name)
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_fault_diagnosis_tools", error=str(e))

    if is_project_tool_enabled(context, "legacy", "jiangsu_submit_fault_work_order_review"):
        from app.tools.jiangsu.submit_fault_work_order_review import SubmitFaultWorkOrderReviewTool

        registry.register(SubmitFaultWorkOrderReviewTool(), priority=54)

    if is_project_tool_enabled(context, "legacy", "jiangsu_submit_smart_event_judgment"):
        from app.tools.jiangsu.submit_smart_event_judgment import SubmitSmartEventJudgmentTool

        registry.register(SubmitSmartEventJudgmentTool(), priority=54)

    # 诊断图谱阶段 C3 主动查询（只读）：按当前研判执行展开冻结的获准路径。
    # 运行时另有 fault_reason_graph_query_tool_enabled 开关；未在 project.yaml 声明前不注册。
    if is_project_tool_enabled(context, "legacy", "jiangsu_query_fault_reason_paths"):
        from app.tools.jiangsu.fault_reason_paths import JiangsuQueryFaultReasonPathsTool

        registry.register(JiangsuQueryFaultReasonPathsTool(), priority=54)
        logger.info("tool_loaded", tool="jiangsu_query_fault_reason_paths")

    if any(is_project_tool_enabled(context, "legacy", tool_name) for tool_name in {
        "jiangsu_ops_audit_fetch_dataset",
        "jiangsu_ops_audit_run_rules",
    }):
        try:
            from app.tools.jiangsu.ops_audit_review import (
                JiangsuOpsAuditFetchTool,
                JiangsuOpsAuditRunRulesTool,
            )
            for tool in (JiangsuOpsAuditFetchTool(), JiangsuOpsAuditRunRulesTool()):
                if is_project_tool_enabled(context, "legacy", tool.name):
                    registry.register(tool, priority=55)
                    logger.info("tool_loaded", tool=tool.name)
        except ImportError as e:
            logger.warning("tool_import_failed", tool="jiangsu_ops_audit_tools", error=str(e))

    # 研判评测的评分作业 handler：注册进共享评测队列，由后台 worker 消费。
    # 评分是纯历史对照，不调模型、不写业务审核记录。共享装载器只按固定组名调用
    # REGISTRARS，新起的组名不会被调用，所以挂在 audit 组内。
    try:
        from app.agent.evaluation.jobs import register_evaluation_handler
        from app.services.jiangsu_review_evaluation import JOB_KIND, run_evaluation_job

        register_evaluation_handler(context.manifest.project, JOB_KIND, run_evaluation_job)
        logger.info("evaluation_handler_loaded", kind=JOB_KIND)
    except ImportError as e:
        logger.warning("tool_import_failed", tool="jiangsu_review_evaluation", error=str(e))


def register_workflows(registry, context):
    with _loading_tool("jiangsu_network_inspection_workflow"):
        from app.tools.workflow.jiangsu_network_inspection_workflow import JiangsuNetworkInspectionWorkflow
        registry.register(JiangsuNetworkInspectionWorkflow(), priority=50)


REGISTRARS = {
    "queries": register_queries,
    "audit": register_audit,
    "workflows": register_workflows,
}
