@echo off
chcp 65001 >nul
rem =====================================================================
rem  Copy this running script to TEMP first so git auto-update cannot
rem  overwrite the batch file currently executing.
rem =====================================================================
if "%EXAM_LAUNCHER_COPY%"=="1" goto :run
set "EXAM_LAUNCHER_COPY=1"
set "EXAM_LAUNCHER_ROOT=%~dp0"
set "EXAM_TMP=%TEMP%\exam_launcher_%RANDOM%_%RANDOM%.cmd"
copy /y "%~f0" "%EXAM_TMP%" >nul
start "" /b cmd /c ""%EXAM_TMP%" %*"
exit /b 0

:run
title 考试录像控制台 - 启动
set "ROOT=%EXAM_LAUNCHER_ROOT%"
if "%ROOT%"=="" set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "PYTHONUNBUFFERED=1"

rem === Step 1: 先拉取最新源码（包括启动脚本自身），然后立即用更新后的脚本重启 ===
if "%EXAM_LAUNCHER_UPDATED%"=="1" goto :after_source_update
set "EXAM_LAUNCHER_UPDATED=1"
if not exist "%ROOT%\bin\bootstrap_update.ps1" goto :re_exec_updated_script
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\bin\bootstrap_update.ps1" -Root "%ROOT%"
if "%ERRORLEVEL%"=="0" set "EXAM_SOURCE_PREUPDATED=1"
:re_exec_updated_script
if not exist "%ROOT%\Windows启动控制台.cmd" goto :after_source_update
call "%ROOT%\Windows启动控制台.cmd" %*
exit /b %ERRORLEVEL%

:after_source_update
rem === Step 2: 检查并更新 WSL（Docker 依赖 WSL；带国内镜像回退）以及 Docker 环境 ===
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\bin\bootstrap_env.ps1"
set "ENV_RC=%ERRORLEVEL%"
if "%ENV_RC%"=="3010" (
  echo.
  echo   [提示] WSL/Docker 安装需要重启电脑，重启后请再次双击“Windows启动控制台.cmd”。
  pause
  exit /b 3010
)
if not "%ENV_RC%"=="0" (
  echo.
  echo   [错误] 环境自检未通过，请查看上方日志或使用离线部署包。
  if exist "%ROOT%\bin\tools\python\python.exe" if exist "%ROOT%\bin\log_report.py" "%ROOT%\bin\tools\python\python.exe" "%ROOT%\bin\log_report.py" --auto --open --reason "Windows 环境自检失败"
  pause
  exit /b 1
)

if not exist "%ROOT%\bin\tools\python\python.exe" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\bin\ensure_python.ps1"
  if errorlevel 1 (
    echo.
    echo   [错误] 便携 Python 未就绪，请检查网络或使用离线部署包。
    pause
    exit /b 1
  )
)

if exist "%ROOT%\bin\tools\git\cmd\git.exe" (
  set "PATH=%ROOT%\bin\tools\git\cmd;%ROOT%\bin\tools\git\mingw64\bin;%PATH%"
  if exist "%ROOT%\bin\tools\git\mingw64\libexec\git-core" set "GIT_EXEC_PATH=%ROOT%\bin\tools\git\mingw64\libexec\git-core"
)

set "PY=%ROOT%\bin\tools\python\python.exe"
"%PY%" "%ROOT%\bin\launcher.py" start --capture %*
set "APP_RC=%ERRORLEVEL%"
if not "%APP_RC%"=="0" (
  if exist "%ROOT%\bin\log_report.py" "%PY%" "%ROOT%\bin\log_report.py" --auto --open --reason "控制台启动失败"
  pause
)
exit /b %APP_RC%
