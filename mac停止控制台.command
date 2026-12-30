#!/bin/sh
# 考试录像控制台 · macOS 停止入口（薄引导）
# 注意：本文件必须保持 LF 换行；若出现 ^M 报错，请执行：
#   sed -i '' 's/\r$//' mac停止控制台.command
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || exit 1

if [ -x "$ROOT/bin/tools/git/bin/git" ]; then
  export PATH="$ROOT/bin/tools/git/bin:$PATH"
elif [ -x "$ROOT/bin/tools/git/git" ]; then
  export PATH="$ROOT/bin/tools/git:$PATH"
fi

PY=""
for CAND in "bin/tools/python/bin/python3" "bin/tools/python/python3" "python3"; do
  if [ -x "$CAND" ] || command -v "$CAND" >/dev/null 2>&1; then
    if "$CAND" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
      PY="$CAND"
      break
    fi
  fi
done

if [ -z "$PY" ]; then
  echo "[错误] 未找到可用的 Python 3.8+。"
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
  exit 1
fi

"$PY" bin/launcher.py stop --all "$@"
RC=$?
if [ $RC -ne 0 ]; then
  echo
  echo "[错误] 停止失败，退出码 $RC。"
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
fi
exit $RC
