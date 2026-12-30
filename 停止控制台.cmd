@echo off
chcp 65001 >nul
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
if not exist "%ROOT%\bin\tools\python\python.exe" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\bin\ensure_python.ps1"
  if errorlevel 1 (
    echo [错误] 便携 Python 未就绪，请检查网络或使用离线部署包。
    pause
    exit /b 1
  )
)
set "PY=%ROOT%\bin\tools\python\python.exe"
"%PY%" "%ROOT%\bin\launcher.py" stop --all %*
if errorlevel 1 pause
