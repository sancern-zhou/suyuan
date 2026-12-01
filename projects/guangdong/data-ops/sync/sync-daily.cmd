@echo off
rem Guangdong data-ops daily job (02:30): master/full reload + daily increments
rem   + reconciliation + DQ gate (dq_check.py -> guangdong_sync.dq_results)
rem Keep this file pure ASCII.

setlocal
set RUNTIME_DIR=%~dp0..
set GD_PYTHON=M:\suyuan-tools\envs\backend_py311\Scripts\python.exe
set DBT_EXE=M:\suyuan-tools\data-ops-guangdong\dbt-venv\Scripts\dbt.exe

cd /d %RUNTIME_DIR%\sync

rem ---- daily_full tables: master data / no reliable incremental column ----
rem 2026-10-26: RF_W_INSPECTION / RF_W_INSPECTIONSUMMARY / RF_W_OTHERDEVICECHECK
rem and Alm_Home moved here from the incremental list - CREATEDATE/AlarmTime are
rem NULL on 5-56%% of rows, so watermark pulls structurally miss them.
rem The remaining declared-but-unscheduled RF_*/SEC_* form tables (frozen since
rem the 2026-10-24 cutover one-off pull) are also loaded here.
rem 2026-11-30 direct-query cutover: source_only forms (RF_*/SEC_*/QA_*/Sup_RF_* etc.)
rem removed from batch lists - raw facts now source-direct via execute_ops_sql_query;
rem sync_table.py hard-refuses source_only tables (guard in main()).
for %%t in (base_station base_device v_cityandregionanddepartment v_supcityandregionanddepartment SYS_USER SYS_DEPARTMENT PW_TASKITEM Sup_Mtc_TaskItem MTC_ORDERTASKITEM OPA_DataReceiveRate Alm_Home Sup_Mtc_Device SYS_USERSTATION) do (
    "%GD_PYTHON%" sync_table.py %%t --full >> sync_%%t.log 2>&1
)
rem working_order_details has no update column: full reload catches step status changes
"%GD_PYTHON%" sync_table.py working_order_details --full >> sync_working_order_details.log 2>&1
rem ---- 2026-11-23: weekly-check RF forms are edited IN PLACE during audit feedback;
rem ---- they have no update-time column so the CREATEDATE watermark never re-sees edits.
rem ---- refresh_window_days (sync_config) gates this --full pull to a rolling window.
rem 2026-11-30 direct-query cutover: this batch list had 5 source_only
rem tables only - list removed entirely (weekly-check RF_W_* forms etc.).
    "%GD_PYTHON%" sync_table.py %%t --full >> sync_%%t.log 2>&1
)

rem ---- daily incremental: forms/reports/plans (create-time watermarks) ----
for %%t in (PW_TASK OPA_Performance OPA_STATIONPERFORMANCESCORE) do (
    "%GD_PYTHON%" sync_table.py %%t >> sync_%%t.log 2>&1
)

rem ---- dbt build tag:daily ----
echo [%date% %time%] dbt build tag:daily >> sync_mart.log 2>&1
set "PYTHONUTF8=1"
"%DBT_EXE%" build --project-dir %RUNTIME_DIR%\dbt --profiles-dir %RUNTIME_DIR%\dbt --select tag:daily --no-use-colors >> sync_mart.log 2>&1
echo [%date% %time%] dbt build tag:daily exit=%errorlevel% >> sync_mart.log
if not "%errorlevel%"=="0" exit /b %errorlevel%

rem ---- reconciliation + DQ gate ----
for %%t in (working_orders working_order_details wo_commonfile_links base_station base_device) do (
    "%GD_PYTHON%" sync_table.py %%t --check >> sync_check.log 2>&1
)
"%GD_PYTHON%" dq_check.py >> sync_dq.log 2>&1
echo [%date% %time%] dq exit=%errorlevel% >> sync_dq.log

endlocal
