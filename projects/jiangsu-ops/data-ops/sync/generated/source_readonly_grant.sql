:setvar DryRun "true"
:setvar ApplyConfirmation "NOT_APPROVED"
:setvar AgentLogin "jiangsu_ops_agent_ro"

-- Jiangsu execute_ops_sql_query least-privilege source-reader template.
-- Policy revision: 177981fe1cd4ae6d46fd073ca32b30618d0957f8870e4fce9096e23a5759790f; objects: 32; no shards and no door API data.
-- Default is DRY-RUN. This file is never executed by the generator or CI.
-- A security officer provisions the dedicated login separately over a secure channel;
-- do not reuse the historical sync account and do not save its password here.
-- Login/password placeholders for that separate provisioning step:
--   login: jiangsu_ops_agent_ro
--   password: <PROVISION_OUTSIDE_SOURCE_CONTROL>
-- To apply in an approved window, invoke SQLCMD with DryRun=false and
-- ApplyConfirmation=APPLY_JS_SOURCE_RO_177981fe1cd4ae6d46fd073ca32b30618d0957f8870e4fce9096e23a5759790f.
-- Do not print SQLCMD variables or persist a real password in this file/logs.

IF N'$(DryRun)' <> N'false'
BEGIN
    PRINT N'DRY-RUN ONLY: no login, user or grant changed.';
    RETURN;
END;

IF N'$(ApplyConfirmation)' <> N'APPLY_JS_SOURCE_RO_177981fe1cd4ae6d46fd073ca32b30618d0957f8870e4fce9096e23a5759790f'
    THROW 51001, 'ApplyConfirmation does not match the reviewed access policy', 1;
IF N'$(AgentLogin)' NOT LIKE N'jiangsu_ops_agent_ro%'
    THROW 51002, 'Use a dedicated Agent reader, not the historical sync login', 1;
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'$(AgentLogin)')
    THROW 51003, 'Dedicated login must be provisioned separately by security', 1;

USE [opa_product_data];
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'$(AgentLogin)')
    CREATE USER [$(AgentLogin)] FOR LOGIN [$(AgentLogin)];
-- 21 policy-approved objects; no db_datareader/schema-wide grant.
GRANT SELECT ON OBJECT::[dbo].[alm_summary] TO [$(AgentLogin)]; -- alm_summary (hybrid)
GRANT SELECT ON OBJECT::[dbo].[DEV_SCRAP] TO [$(AgentLogin)]; -- dev_scrap (hybrid)
GRANT SELECT ON OBJECT::[dbo].[log_device] TO [$(AgentLogin)]; -- log_device (hybrid)
GRANT SELECT ON OBJECT::[dbo].[mtc_BlackOut] TO [$(AgentLogin)]; -- mtc_blackout (hybrid)
GRANT SELECT ON OBJECT::[dbo].[mtc_DataEntry] TO [$(AgentLogin)]; -- mtc_dataentry (source_only)
GRANT SELECT ON OBJECT::[dbo].[mtc_DataEntry_Data] TO [$(AgentLogin)]; -- mtc_dataentry_data (source_only)
GRANT SELECT ON OBJECT::[dbo].[mtc_Fault] TO [$(AgentLogin)]; -- mtc_fault (source_only)
GRANT SELECT ON OBJECT::[dbo].[mtc_TaskItem] TO [$(AgentLogin)]; -- mtc_taskitem (hybrid)
GRANT SELECT ON OBJECT::[dbo].[mtc_WorkingOrder] TO [$(AgentLogin)]; -- mtc_working_order (hybrid)
GRANT SELECT ON OBJECT::[dbo].[mtc_WorkingOrderDetail] TO [$(AgentLogin)]; -- mtc_working_order_detail (hybrid)
GRANT SELECT ON OBJECT::[dbo].[opa_kqattendancemanagement] TO [$(AgentLogin)]; -- opa_kq_attendance (hybrid)
GRANT SELECT ON OBJECT::[dbo].[opa_performance_qaqc] TO [$(AgentLogin)]; -- opa_performance_qaqc (hybrid)
GRANT SELECT ON OBJECT::[dbo].[opa_performance_tworate] TO [$(AgentLogin)]; -- opa_performance_tworate (hybrid)
GRANT SELECT ON OBJECT::[dbo].[opa_qcqa_deduction] TO [$(AgentLogin)]; -- opa_qcqa_deduction (source_only)
GRANT SELECT ON OBJECT::[dbo].[pw_Task] TO [$(AgentLogin)]; -- pw_task (hybrid)
GRANT SELECT ON OBJECT::[dbo].[pw_TaskItem] TO [$(AgentLogin)]; -- pw_taskitem (hybrid)
GRANT SELECT ON OBJECT::[dbo].[rf_common] TO [$(AgentLogin)]; -- rf_common (hybrid)
GRANT SELECT ON OBJECT::[dbo].[rf_RuleItem] TO [$(AgentLogin)]; -- rf_ruleitem (hybrid)
GRANT SELECT ON OBJECT::[dbo].[VDO_Alarm] TO [$(AgentLogin)]; -- vdo_alarm (source_only)
GRANT SELECT ON OBJECT::[dbo].[wfl_workflowtask] TO [$(AgentLogin)]; -- wfl_workflowtask (hybrid)
GRANT SELECT ON OBJECT::[dbo].[wo_CommonFile] TO [$(AgentLogin)]; -- wo_commonfile (hybrid)

USE [air_province_data];
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'$(AgentLogin)')
    CREATE USER [$(AgentLogin)] FOR LOGIN [$(AgentLogin)];
-- 8 policy-approved objects; no db_datareader/schema-wide grant.
GRANT SELECT ON OBJECT::[dbo].[qc_arrangeresult] TO [$(AgentLogin)]; -- qc_arrangeresult (hybrid)
GRANT SELECT ON OBJECT::[dbo].[qc_backorderarrangelog] TO [$(AgentLogin)]; -- qc_backorderarrangelog (hybrid)
GRANT SELECT ON OBJECT::[dbo].[qc_his_air_data_result_2026] TO [$(AgentLogin)]; -- qc_his_air_data_result_2026 (hybrid)
GRANT SELECT ON OBJECT::[dbo].[qc_his_result_2026] TO [$(AgentLogin)]; -- qc_his_result_2026 (hybrid)
GRANT SELECT ON OBJECT::[dbo].[qc_his_run_log_result_2026] TO [$(AgentLogin)]; -- qc_his_run_log_result_2026 (hybrid)
GRANT SELECT ON OBJECT::[dbo].[qc_his_task_status_result_2026] TO [$(AgentLogin)]; -- qc_his_task_status_result_2026 (hybrid)
GRANT SELECT ON OBJECT::[dbo].[qc_historymonthresultoverview] TO [$(AgentLogin)]; -- qc_historymonthresultoverview (source_only)
GRANT SELECT ON OBJECT::[dbo].[qc_task] TO [$(AgentLogin)]; -- qc_task (hybrid)

USE [air_province_bsd];
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'$(AgentLogin)')
    CREATE USER [$(AgentLogin)] FOR LOGIN [$(AgentLogin)];
-- 3 policy-approved objects; no db_datareader/schema-wide grant.
GRANT SELECT ON OBJECT::[dbo].[bsd_supply] TO [$(AgentLogin)]; -- bsd_supply (source_only)
GRANT SELECT ON OBJECT::[dbo].[mot_alarm] TO [$(AgentLogin)]; -- mot_alarm (hybrid)
GRANT SELECT ON OBJECT::[dbo].[qa_standardmaterialstorage] TO [$(AgentLogin)]; -- qa_standardmaterialstorage (hybrid)

-- Deliberately no REVOKE/DROP, no write roles, no metadata-discovery grant,
-- and no grants on alarmlog_*, integrated_h_* or other unregistered objects.
PRINT N'Applied policy-approved SELECT grants to the dedicated Agent reader.';
