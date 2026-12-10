@echo off
rem Start the backend worker service.
rem
rem Do NOT launch the worker with "start cmd /c python -m app.worker" any more:
rem that leaves an unmanaged process outside WinSW (no auto-restart, no wrapper
rem log, and a service stop cannot see it), which is how orphan generations
rem stacked up in the 2026-12-07 / 2026-12-10 incidents. suyuan-worker must be a
rem real Windows service, started paired with suyuan-web (without it the
rem fetchers / scheduled-tasks APIs answer 503).
rem
rem Usage: deploy-local\start-worker.bat

setlocal
sc query suyuan-worker | findstr "RUNNING" >nul
if not errorlevel 1 (
    echo suyuan-worker is already running.
    exit /b 0
)
netstat -ano | findstr /R ":8011[^0-9]" | findstr "LISTENING" >nul
if not errorlevel 1 (
    echo [ERROR] port 8011 already has a listener while suyuan-worker is not RUNNING:
    echo         an orphan worker generation is holding it.
    echo         Run: deploy-local\restart-backend.bat worker
    exit /b 1
)
call "%~dp0start-web.bat" worker
