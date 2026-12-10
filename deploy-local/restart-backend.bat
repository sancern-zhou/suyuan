@echo off
rem ============================================================================
rem restart-backend.bat -- restart the suyuan backend pair (web 8000 / worker
rem 8011) through the tree-safe restarter.
rem
rem Do NOT go back to `net stop` + a netstat/taskkill port sweep on this host:
rem   * net stop / taskkill go through WMI, which stalls here (2189 / 1061);
rem   * netstat attributes the listening socket to the ALREADY EXITED uvicorn
rem     supervisor (spawned workers inherit the socket), so a port sweep kills a
rem     dead PID while the live orphan workers keep serving the old code;
rem   * Windows lets a new process rebind an occupied port, so nothing fails
rem     loudly - requests just randomly hit the previous generation.
rem 2026-12-10 incident: 6 generations stacked on :8000 and new endpoints 404'd.
rem
rem The restarter walks the real tree (toolhelp32 + TerminateProcess), stops the
rem supervisor first so it cannot respawn workers, verifies the workers exit on
rem their own (parent-exit watchdog), waits for STOPPED + free port, starts, and
rem requires exactly one generation to own the port afterwards.
rem
rem Usage: deploy-local\restart-backend.bat [web|worker|all|check] [--dry-run]
rem   web|worker|all   restart that part (default: all)
rem   check            only verify a single generation owns both ports
rem   --dry-run        print the process tree, touch nothing
rem Run from an elevated prompt.
rem ============================================================================

setlocal
set "PY=M:\suyuan-tools\envs\backend_py311\Scripts\python.exe"
set "TREE=M:\suyuan-guangdong\deploy-local\restart-backend-tree.py"
set TARGET=%~1
set FLAGS=%~2
if "%TARGET%"=="" set TARGET=all
if /I not "%TARGET%"=="web" if /I not "%TARGET%"=="worker" if /I not "%TARGET%"=="all" if /I not "%TARGET%"=="check" goto :usage
set DRY=
if "%FLAGS%"=="--dry-run" set DRY=--dry-run

if /I "%TARGET%"=="check" goto :check
if /I "%TARGET%"=="web" goto :web
if /I "%TARGET%"=="worker" goto :worker
if /I "%TARGET%"=="all" goto :all
goto :usage

:all
"%PY%" -X utf8 "%TREE%" suyuan-web 8000 %DRY% || goto :failed
"%PY%" -X utf8 "%TREE%" suyuan-worker 8011 %DRY% || goto :failed
if not "%DRY%"=="" goto :done
goto :check

:web
"%PY%" -X utf8 "%TREE%" suyuan-web 8000 %DRY% || goto :failed
if not "%DRY%"=="" goto :done
goto :check

:worker
"%PY%" -X utf8 "%TREE%" suyuan-worker 8011 %DRY% || goto :failed
if not "%DRY%"=="" goto :done
goto :check

:check
echo.
echo restart-backend: checking each backend port for a single generation...
"%PY%" -X utf8 "%TREE%" suyuan-web 8000 --check || goto :failed
"%PY%" -X utf8 "%TREE%" suyuan-worker 8011 --check || goto :failed

:done
echo.
echo restart-backend: OK - one generation per port, ports accept connections.
endlocal
exit /b 0

:failed
echo.
echo restart-backend: FAILED, see the [ERROR]/[WARN] lines above.
echo   wrapper logs: backend\logs\suyuan-web.wrapper.log / suyuan-worker.wrapper.log
endlocal
exit /b 1

:usage
echo Usage: restart-backend.bat [web^|worker^|all^|check] [--dry-run]
exit /b 2
