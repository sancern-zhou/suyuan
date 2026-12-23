@echo off
title WeChat Pusher - dry run
rem Connects to every configured backend and only prints what would be sent.
rem To check one backend only:  run-dry-run.bat --backend NAME
call "%~dp0_python.bat" "%~dp0agent.py" --dry-run %*
echo.
pause
