@echo off
chcp 65001 >nul
rem Copy this running script to TEMP first so auto-update cannot overwrite it.
if "%EXAM_LAUNCHER_COPY%"=="1" goto :run
set "EXAM_LAUNCHER_COPY=1"
set "EXAM_LAUNCHER_ROOT=%~dp0"
set "EXAM_TMP=%TEMP%\exam_stop_%RANDOM%_%RANDOM%.cmd"
copy /y "%~f0" "%EXAM_TMP%" >nul
start "" /b cmd /c ""%EXAM_TMP%" %*"
exit /b 0

:run
title 考试录像控制台 - 停止
set "ROOT=%EXAM_LAUNCHER_ROOT%"
if "%ROOT%"=="" set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "PYTHONUNBUFFERED=1"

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
"%PY%" "%ROOT%\bin\launcher.py" stop --all %*
if errorlevel 1 pause
exit /b %ERRORLEVEL%
