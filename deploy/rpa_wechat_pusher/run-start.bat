@echo off
title WeChat Pusher - start
call "%~dp0_python.bat" "%~dp0control.py" start %*
echo.
pause
