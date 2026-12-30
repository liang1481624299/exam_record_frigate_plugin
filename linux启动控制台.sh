#!/bin/sh
# 考试录像控制台 · Linux 启动入口（薄引导：定位 Python3 后调用 bin/launcher.py）
# 注意：本文件必须保持 LF 换行；若从 Windows 拷贝后出现 ^M 报错，请执行：
#   sed -i 's/\r$//' linux启动控制台.sh
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || exit 1

# 优先使用项目内置便携 Git（存在时放到 PATH 最前）
if [ -x "$ROOT/bin/tools/git/bin/git" ]; then
  export PATH="$ROOT/bin/tools/git/bin:$PATH"
elif [ -x "$ROOT/bin/tools/git/git" ]; then
  export PATH="$ROOT/bin/tools/git:$PATH"
fi

# 选择可用的 Python 3.8+：便携版优先，其次系统 python3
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
  echo "请先安装 python3（例如：sudo apt-get install -y python3 或 sudo dnf install -y python3）。"
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
  exit 1
fi

# 预热 sudo 凭据：启动 docker 服务或安装系统包时会复用，避免中途反复输密码（不强制弹窗）
if command -v sudo >/dev/null 2>&1; then
  sudo -n true 2>/dev/null || true
fi

"$PY" bin/launcher.py start --capture "$@"
RC=$?
if [ $RC -ne 0 ]; then
  echo
  echo "[错误] 启动失败，退出码 $RC。"
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
fi
exit $RC
