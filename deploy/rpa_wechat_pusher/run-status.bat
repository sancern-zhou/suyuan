@echo off
title WeChat Pusher - status
call "%~dp0_python.bat" "%~dp0control.py" status
echo.
pause
