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
exec "$PY" bin/launcher.py start "$@"
