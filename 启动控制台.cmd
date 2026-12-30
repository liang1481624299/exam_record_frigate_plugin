@echo off
chcp 65001 >nul
title 考试录像控制台 - 启动
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\bin\bootstrap_env.ps1"
set "ENV_RC=%ERRORLEVEL%"
if "%ENV_RC%"=="3010" (
  echo.
  echo [提示] WSL/Docker 安装需要重启电脑，重启后请再次双击“启动控制台.cmd”。
  pause
  exit /b 3010
)
if not "%ENV_RC%"=="0" (
  echo.
  echo [错误] 环境自检未通过，请查看上方日志或使用离线部署包。
  pause
  exit /b 1
)

if not exist "%ROOT%\bin\tools\python\python.exe" (
  echo [准备] 正在补齐便携 Python...
  powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\bin\ensure_python.ps1"
  if errorlevel 1 (
    echo [错误] 便携 Python 未就绪，请检查网络或使用离线部署包。
    pause
    exit /b 1
  )
)

if not exist "%ROOT%\bin\tools\git\cmd\git.exe" (
  echo [准备] 正在补齐便携 Git...
  powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\bin\ensure_git.ps1"
  if errorlevel 1 echo [提示] 便携 Git 未就绪，自动更新将尝试使用系统 Git 或跳过。
)
if exist "%ROOT%\bin\tools\git\cmd\git.exe" (
  set "PATH=%ROOT%\bin\tools\git\cmd;%ROOT%\bin\tools\git\mingw64\bin;%PATH%"
  if exist "%ROOT%\bin\tools\git\mingw64\libexec\git-core" set "GIT_EXEC_PATH=%ROOT%\bin\tools\git\mingw64\libexec\git-core"
)

set "PY=%ROOT%\bin\tools\python\python.exe"
"%PY%" "%ROOT%\bin\launcher.py" start --capture %*
if errorlevel 1 pause
