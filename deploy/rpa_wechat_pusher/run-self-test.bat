@echo off
title WeChat Pusher - self test
call "%~dp0_python.bat" -m unittest discover -s "%~dp0tests"
echo.
pause
