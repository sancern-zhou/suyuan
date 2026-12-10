@echo off
rem Stop the suyuan services.
rem
rem Backend (web/worker) stops through the tree-safe restarter: `net stop` alone
rem can wedge on this host (2189 / 1061) and leaves spawn_main workers holding the
rem port, which is how stale generations stacked up. The restarter stops the
rem supervisor first, lets the parent-exit watchdog retire the workers, and only
rem kills what is left. Frontend is a single process and stops normally.
rem
rem Usage: deploy-local\stop-all.bat

setlocal
set "PY=M:\suyuan-tools\envs\backend_py311\Scripts\python.exe"
set "TREE=M:\suyuan-guangdong\deploy-local\restart-backend-tree.py"
set FAILED=0

echo === stopping backend (web :8000) ===
"%PY%" -X utf8 "%TREE%" suyuan-web 8000 --no-start || set FAILED=1
echo === stopping backend (worker :8011) ===
"%PY%" -X utf8 "%TREE%" suyuan-worker 8011 --no-start || set FAILED=1
echo === stopping frontend ===
net stop suyuan-frontend >nul 2>&1
if errorlevel 1 echo   [WARN] net stop suyuan-frontend reported an error (it may already be stopped)

echo.
if "%FAILED%"=="1" (
    echo stop-all: finished with failures, see [ERROR] lines above.
    endlocal
    exit /b 1
)
echo stop-all: done.
endlocal
exit /b 0
