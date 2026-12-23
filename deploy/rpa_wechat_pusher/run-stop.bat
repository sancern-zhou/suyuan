@echo off
title WeChat Pusher - stop
call "%~dp0_python.bat" "%~dp0control.py" stop
echo.
pause
