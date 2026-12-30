@echo off
chcp 65001 >nul
rem =====================================================================
rem  Copy this running script to TEMP first so git auto-update cannot
rem  overwrite the batch file currently executing. The repo copy is still
rem  updated and takes effect on the next launch.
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
if errorlevel 1 pause
exit /b %ERRORLEVEL%
