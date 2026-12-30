@echo off
chcp 65001 >nul
title 考试录像控制台 - 停止
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

if not exist "%ROOT%\bin\tools\python\python.exe" (
  echo [准备] 正在补齐便携 Python...
  powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\bin\ensure_python.ps1"
  if errorlevel 1 (
    echo [错误] 便携 Python 未就绪，请检查网络或使用离线部署包。
    pause
    exit /b 1
  )
)
if exist "%ROOT%\bin\tools\git\cmd\git.exe" (
  set "PATH=%ROOT%\bin\tools\git\cmd;%ROOT%\bin\tools\git\mingw64\bin;%PATH%"
  if exist "%ROOT%\bin\tools\git\mingw64\libexec\git-core" set "GIT_EXEC_PATH=%ROOT%\bin\tools\git\mingw64\libexec\git-core"
)
set "PY=%ROOT%\bin\tools\python\python.exe"
"%PY%" "%ROOT%\bin\launcher.py" stop --all %*
if errorlevel 1 pause
