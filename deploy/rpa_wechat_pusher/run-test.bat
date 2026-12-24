@echo off
title WeChat Pusher - send test message
rem Double-click sends the default text to the default group of the only configured backend.
rem To send your own text:  run-test.bat your message here
rem With several backends, name the one to use:  run-test.bat --backend NAME your message here
if "%~1"=="" (
    call "%~dp0_python.bat" "%~dp0agent.py" --test "[TEST] wechat push agent - please ignore"
) else if "%~1"=="--backend" (
    call "%~dp0_python.bat" "%~dp0agent.py" --backend %~2 --test %3 %4 %5 %6 %7 %8 %9
) else (
    call "%~dp0_python.bat" "%~dp0agent.py" --test %*
)
echo.
pause
