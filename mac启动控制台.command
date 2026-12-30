#!/bin/sh
# 考试录像控制台 · macOS 启动入口（x86_64 / Apple Silicon arm64 共用同一个 .command）
# 先把自身复制到临时目录再执行：即使 git 自动更新覆盖了仓库里的本文件，也不会破坏正在运行的终端脚本。
# 注意：本文件必须保持 LF 换行；若从 Windows 拷贝后出现 ^M 报错，请执行：
#   sed -i '' 's/\r$//' mac启动控制台.command
if [ "${EXAM_LAUNCHER_BOOTSTRAPPED:-}" != "1" ]; then
  _tmp="${TMPDIR:-/tmp}/exam_launcher_$$_$(date +%s).sh"
  if cp "$0" "$_tmp" 2>/dev/null; then
    chmod +x "$_tmp" 2>/dev/null || true
    export EXAM_LAUNCHER_BOOTSTRAPPED=1
    export EXAM_LAUNCHER_ROOT="$(cd "$(dirname "$0")" && pwd)"
    export EXAM_TMP_SELF="$_tmp"
    exec /bin/sh "$_tmp" "$@"
  fi
fi
if [ -n "${EXAM_TMP_SELF:-}" ]; then
  trap 'rm -f "$EXAM_TMP_SELF" 2>/dev/null || true' 0 1 2 15
fi

ROOT="${EXAM_LAUNCHER_ROOT:-$(cd "$(dirname "$0")" && pwd)}"
cd "$ROOT" || exit 1
export PYTHONUNBUFFERED=1

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  CYAN='\033[96m'; GREEN='\033[92m'; YELLOW='\033[93m'; RED='\033[91m'; BOLD='\033[1m'; RESET='\033[0m'
else
  CYAN=''; GREEN=''; YELLOW=''; RED=''; BOLD=''; RESET=''
fi
say_ok()   { printf "  ${GREEN}✔${RESET} %s\n" "$1"; }
say_warn() { printf "  ${YELLOW}▲${RESET} %s\n" "$1"; }
say_err()  { printf "  ${RED}✖${RESET} %s\n" "$1"; }
say_info() { printf "  ${CYAN}◆${RESET} %s\n" "$1"; }

printf "\n%b\n" "${CYAN}${BOLD}◆ 考试录像控制台${RESET} ${CYAN}· macOS 启动引导${RESET}"
say_info "架构：$(uname -m)（x86_64 与 arm64 共用本 .command 脚本）"

# 优先使用项目内置便携 Git（存在时放到 PATH 最前）
if [ -x "$ROOT/bin/tools/git/bin/git" ]; then
  export PATH="$ROOT/bin/tools/git/bin:$PATH"
elif [ -x "$ROOT/bin/tools/git/git" ]; then
  export PATH="$ROOT/bin/tools/git:$PATH"
fi

# macOS 的 /usr/bin/python3 是 Xcode 命令行工具占位；未安装时先引导安装，避免反复弹出系统安装框
if [ "$(uname -s)" = "Darwin" ]; then
  if ! xcode-select -p >/dev/null 2>&1; then
    say_warn "首次运行需要 Xcode 命令行工具（自带 python3 与 git）。"
    say_info "即将弹出系统安装窗口，请点击“安装”，完成后重新双击本脚本。"
    xcode-select --install 2>/dev/null || true
    if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
    exit 1
  fi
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
  say_err "未找到可用的 Python 3.8+。"
  if [ "$(uname -s)" = "Darwin" ]; then
    say_warn "正在请求安装 Xcode 命令行工具（自带 python3 与 git），请在弹出的安装窗口中点“安装”，完成后重新双击本脚本。"
    xcode-select --install 2>/dev/null || true
  else
    say_info "请先安装 python3（例如：sudo apt-get install -y python3 或 sudo dnf install -y python3）。"
  fi
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
  exit 1
fi
say_ok "Python 已就绪：$("$PY" --version 2>&1)"
if [ -t 1 ]; then _cols=$(tput cols 2>/dev/null || echo "${COLUMNS:-60}"); else _cols="${COLUMNS:-60}"; fi
case "$_cols" in ''|*[!0-9]*) _cols=60;; esac
[ "$_cols" -gt 96 ] && _cols=96
[ "$_cols" -lt 32 ] && _cols=32
_cols=$((_cols - 4)); _sep=''; _i=0
while [ "$_i" -lt "$_cols" ]; do _sep="${_sep}─"; _i=$((_i + 1)); done
printf "%b\n" "${CYAN}${_sep}${RESET}"

# 容器运行时 / 系统包安装需要管理员授权时，由 launcher 内部通过系统授权框完成，不整体以 root 运行
"$PY" bin/launcher.py start --capture "$@"
RC=$?
if [ $RC -ne 0 ]; then
  echo
  printf "  ${RED}✖${RESET} 启动失败，退出码 %s。\n" "$RC"
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
fi
exit $RC
