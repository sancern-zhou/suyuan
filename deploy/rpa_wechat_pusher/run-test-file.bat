@echo off
title WeChat Pusher - send test file
rem Drag a file onto this script, or pass its path as the first argument.
rem With several backends, name the one to use:  run-test-file.bat --backend NAME "C:\path\to\file.docx"
if "%~1"=="" (
    echo Usage: drag a file onto this script, or run:  run-test-file.bat "C:\path\to\file.docx"
    pause
    exit /b 1
)
if "%~1"=="--backend" (
    call "%~dp0_python.bat" "%~dp0agent.py" --backend %~2 --test-file %3 %4 %5 %6 %7 %8 %9
) else (
    call "%~dp0_python.bat" "%~dp0agent.py" --test-file %*
)
echo.
pause
