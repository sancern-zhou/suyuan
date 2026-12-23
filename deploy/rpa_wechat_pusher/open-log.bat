@echo off
if not exist "%~dp0data\agent.log" (
    echo No log yet: data\agent.log is created when the agent starts.
    pause
    exit /b 0
)
start "" notepad "%~dp0data\agent.log"
