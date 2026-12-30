#!/usr/bin/env bash
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || exit 1

# 优先使用项目内置便携 Git（存在时放到 PATH 最前，更新脚本会直接调用它）
if [ -x "$ROOT/bin/tools/git/bin/git" ]; then
  export PATH="$ROOT/bin/tools/git/bin:$PATH"
  for d in "$ROOT/bin/tools/git/libexec/git-core" "$ROOT/bin/tools/git/mingw64/libexec/git-core"; do
    if [ -d "$d" ]; then export GIT_EXEC_PATH="$d"; break; fi
  done
elif [ -x "$ROOT/bin/tools/git/git" ]; then
  export PATH="$ROOT/bin/tools/git:$PATH"
fi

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
