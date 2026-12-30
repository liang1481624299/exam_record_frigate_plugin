#!/bin/sh
# 考试录像控制台 · macOS 启动入口（薄引导：定位 Python3 后调用 bin/launcher.py）
# 注意：本文件必须保持 LF 换行；若从 Windows 拷贝后出现 ^M 报错，请执行：
#   sed -i '' 's/\r$//' mac启动控制台.command
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || exit 1

# 优先使用项目内置便携 Git（存在时放到 PATH 最前）
if [ -x "$ROOT/bin/tools/git/bin/git" ]; then
  export PATH="$ROOT/bin/tools/git/bin:$PATH"
elif [ -x "$ROOT/bin/tools/git/git" ]; then
  export PATH="$ROOT/bin/tools/git:$PATH"
fi

# macOS 的 /usr/bin/python3 是 Xcode 命令行工具占位；未安装时先引导安装，避免反复弹出系统安装框
if [ "$(uname -s)" = "Darwin" ]; then
  if ! xcode-select -p >/dev/null 2>&1; then
    echo "[提示] 首次运行需要 Xcode 命令行工具（自带 python3 与 git）。"
    echo "       即将弹出系统安装窗口，请点击“安装”，完成后重新双击本脚本。"
    xcode-select --install 2>/dev/null || true
    if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
    exit 1
  fi
fi

# 选择可用的 Python 3.8+：便携版优先，其次系统 python3（macOS 上 /usr/bin/python3 是 Xcode 命令行工具占位）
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
  if [ "$(uname -s)" = "Darwin" ]; then
    echo "正在请求安装 Xcode 命令行工具（自带 python3 与 git），请在弹出的安装窗口中点“安装”，完成后重新双击本脚本。"
    xcode-select --install 2>/dev/null || true
  else
    echo "请先安装 python3（例如：sudo apt-get install -y python3 或 sudo dnf install -y python3）。"
  fi
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
  exit 1
fi

# 容器运行时 / 系统包安装需要管理员授权时，由 launcher 内部通过系统授权框完成，不整体以 root 运行
"$PY" bin/launcher.py start --capture "$@"
RC=$?
if [ $RC -ne 0 ]; then
  echo
  echo "[错误] 启动失败，退出码 $RC。"
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
fi
exit $RC
