@echo off
chcp 65001 >nul
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "PY=python"
if exist "%ROOT%\bin\tools\python\python.exe" set "PY=%ROOT%\bin\tools\python\python.exe"
"%PY%" "%ROOT%\bin\launcher.py" start %*
if errorlevel 1 pause
