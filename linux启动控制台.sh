#!/bin/sh
# 考试录像控制台 · Linux 启动入口（薄引导：定位 Python3 后调用 bin/launcher.py）
# 先把自身复制到临时目录再执行：即使 git 自动更新覆盖了仓库里的本文件，也不会破坏正在运行的终端脚本。
# 注意：本文件必须保持 LF 换行；若从 Windows 拷贝后出现 ^M 报错，请执行：
#   sed -i 's/\r$//' linux启动控制台.sh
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
  CYAN='\033[96m'; GREEN='\033[92m'; RED='\033[91m'; BOLD='\033[1m'; RESET='\033[0m'
else
  CYAN=''; GREEN=''; RED=''; BOLD=''; RESET=''
fi
printf "\n%b\n" "${CYAN}${BOLD}◆ 考试录像控制台${RESET} ${CYAN}· Linux 启动引导${RESET}"
printf "  ${CYAN}◆${RESET} 正在定位 Python3 与运行环境…\n"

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
  printf "  ${RED}✖${RESET} 未找到可用的 Python 3.8+。\n"
  printf "  ${CYAN}◆${RESET} 请先安装 python3（例如：sudo apt-get install -y python3 或 sudo dnf install -y python3）。\n"
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
  exit 1
fi
printf "  ${GREEN}✔${RESET} Python 已就绪：%s\n" "$("$PY" --version 2>&1)"

# 预热 sudo 凭据：启动 docker 服务或安装系统包时会复用，避免中途反复输密码（不强制弹窗）
if command -v sudo >/dev/null 2>&1; then
  sudo -n true 2>/dev/null || true
fi

"$PY" bin/launcher.py start --capture "$@"
RC=$?
if [ $RC -ne 0 ]; then
  echo
  printf "  ${RED}✖${RESET} 启动失败，退出码 %s。\n" "$RC"
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
fi
exit $RC
