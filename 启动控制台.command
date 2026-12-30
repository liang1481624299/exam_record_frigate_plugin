#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
PY="python3"
if [ -x "bin/tools/python/bin/python3" ]; then PY="bin/tools/python/bin/python3"
elif [ -x "bin/tools/python/python3" ]; then PY="bin/tools/python/python3"
fi
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "[错误] 未找到 python3，请使用含便携运行时的离线包，或先安装 python3。"
  exit 1
fi
"$PY" bin/launcher.py start --capture "$@"
RC=$?
if [ $RC -ne 0 ]; then
  echo
  echo "[错误] 启动失败，退出码 $RC。"
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
fi
exit $RC
