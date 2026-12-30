@echo off
chcp 65001 >nul
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
echo [env] 环境自检（Docker / WSL）...
echo [启动] 自检通过后将自动启动 Frigate、控制台与采集，并打开浏览器...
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
  powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\bin\ensure_python.ps1"
  if errorlevel 1 (
    echo [错误] 便携 Python 未就绪，请检查网络或使用离线部署包。
    pause
    exit /b 1
  )
)
if not exist "%ROOT%\bin\tools\git\cmd\git.exe" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\bin\ensure_git.ps1"
  if errorlevel 1 echo [提示] 便携 Git 未就绪，自动更新将尝试使用系统 Git 或跳过。
)
set "PY=%ROOT%\bin\tools\python\python.exe"
"%PY%" "%ROOT%\bin\launcher.py" start --capture %*
if errorlevel 1 pause
