@echo off
rem Start the local frontend static server + reverse proxy (port 5176).
rem
rem Do NOT launch serve-frontend.mjs with "start cmd /c node ..." any more: that
rem leaves an unmanaged process outside WinSW (no auto-restart after a reboot,
rem no wrapper log, and nothing to stop it), while the suyuan-frontend service
rem already runs exactly the same script. Use the service.
rem
rem Usage: deploy-local\start-frontend.bat

setlocal
sc query suyuan-frontend | findstr "RUNNING" >nul
if not errorlevel 1 (
    echo suyuan-frontend is already running: http://localhost:5176/suyuan/
    exit /b 0
)
netstat -ano | findstr /R ":5176[^0-9]" | findstr "LISTENING" >nul
if not errorlevel 1 (
    echo [ERROR] port 5176 already has a listener while suyuan-frontend is not RUNNING:
    echo         an unmanaged node process is serving it. End that process by PID in
    echo         Task Manager, then rerun this script.
    exit /b 1
)
net start suyuan-frontend >nul 2>&1
ping -n 3 127.0.0.1 >nul
netstat -ano | findstr /R ":5176[^0-9]" | findstr "LISTENING" >nul
if errorlevel 1 (
    echo [ERROR] suyuan-frontend started but port 5176 is not listening
    exit /b 1
)
echo frontend started: http://localhost:5176/suyuan/
