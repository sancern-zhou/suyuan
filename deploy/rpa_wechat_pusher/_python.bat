@echo off
setlocal
set "ROOT=%~dp0"
"%ROOT%runtime\python.exe" -I %*
