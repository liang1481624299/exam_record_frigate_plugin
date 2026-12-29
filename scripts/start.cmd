@echo off
chcp 65001 >nul
set "ROOT=%~dp0.."
for %%I in ("%ROOT%") do set "ROOT=%%~fI"
set "PY=python"
if exist "%ROOT%\tools\python\python.exe" set "PY=%ROOT%\tools\python\python.exe"
"%PY%" "%ROOT%\launcher.py" start %*
if errorlevel 1 pause
