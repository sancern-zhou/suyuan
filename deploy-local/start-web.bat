@echo off
rem Start the suyuan services. Ports are guarded: a service only starts when its
rem port has no listener, because Windows would otherwise let the new generation
rem bind on top of orphaned workers from the previous one (stale code answers).
rem
rem Usage: deploy-local\start-web.bat [web|worker|frontend|all]    default: all
rem To replace a running generation use restart-backend.bat instead - that one
rem reclaims the old process tree first.

setlocal
set "PY=M:\suyuan-tools\envs\backend_py311\Scripts\python.exe"
set "TREE=M:\suyuan-guangdong\deploy-local\restart-backend-tree.py"
set TARGET=%~1
if "%TARGET%"=="" set TARGET=all
set FAILED=0

if /I "%TARGET%"=="frontend" goto :frontend
if /I "%TARGET%"=="web" goto :web
if /I "%TARGET%"=="worker" goto :worker
if /I "%TARGET%"=="all" goto :all
goto :usage

:all
call :start_frontend
call :start_backend web 8000
call :start_backend worker 8011
goto :summary

:frontend
call :start_frontend
goto :summary

:web
call :start_backend web 8000
goto :summary

:worker
call :start_backend worker 8011
goto :summary

:start_frontend
sc query suyuan-frontend | findstr "RUNNING" >nul
if not errorlevel 1 (
    echo === suyuan-frontend already running ===
    goto :eof
)
netstat -ano | findstr /R ":5176[^0-9]" | findstr "LISTENING" >nul
if not errorlevel 1 (
    echo [ERROR] port 5176 has a listener but suyuan-frontend is not RUNNING.
    echo         Stop the stray process first, then rerun this script.
    set FAILED=1
    goto :eof
)
echo === starting suyuan-frontend ===
net start suyuan-frontend >nul 2>&1
ping -n 4 127.0.0.1 >nul
netstat -ano | findstr /R ":5176[^0-9]" | findstr "LISTENING" >nul
if errorlevel 1 (
    echo [ERROR] suyuan-frontend started but port 5176 is not listening
    set FAILED=1
) else (
    echo   port 5176 listening
)
goto :eof

:start_backend
rem %1 kind (web|worker), %2 port
set SVC=suyuan-%~1
sc query %SVC% | findstr "RUNNING" >nul
if not errorlevel 1 (
    echo === %SVC% already running ===
    goto :eof
)
netstat -ano | findstr /R ":%~2[^0-9]" | findstr "LISTENING" >nul
if not errorlevel 1 (
    echo [ERROR] port %~2 has a listener but %SVC% is not RUNNING: an orphan generation is holding it.
    echo         Run: deploy-local\restart-backend.bat %~1
    set FAILED=1
    goto :eof
)
echo === starting %SVC% ===
net start %SVC% >nul 2>&1
rem WinSCM's start handshake often reports rc=2 while the wrapper is still
rem warming up (~30s for uvicorn), so trust the port, not the return code.
call :wait_port %~2
if errorlevel 1 (
    set FAILED=1
    goto :eof
)
"%PY%" -X utf8 "%TREE%" %SVC% %~2 --check || set FAILED=1
goto :eof

:wait_port
set /a WAITED=0
:wait_port_loop
netstat -ano | findstr /R ":%~1[^0-9]" | findstr "LISTENING" >nul
if not errorlevel 1 (
    echo   port %~1 listening after %WAITED%s
    exit /b 0
)
set /a WAITED+=3
if %WAITED% geq 240 (
    echo [ERROR] port %~1 not listening after 240s; see backend\logs\*.wrapper.log
    exit /b 1
)
ping -n 4 127.0.0.1 >nul
goto :wait_port_loop

:summary
echo.
net start | findstr /I "suyuan"
if "%FAILED%"=="1" (
    echo start-web: finished with failures, see [ERROR] lines above.
    endlocal
    exit /b 1
)
echo start-web: done.
endlocal
exit /b 0

:usage
echo Usage: start-web.bat [web^|worker^|frontend^|all]    default: all
exit /b 2
