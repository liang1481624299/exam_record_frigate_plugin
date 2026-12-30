#!/bin/sh
# 考试录像控制台 · Linux 停止入口（薄引导）
# 自复制到临时目录执行：自动更新不会影响正在运行的停止脚本。
# 注意：本文件必须保持 LF 换行；若出现 ^M 报错，请执行：
#   sed -i 's/\r$//' linux停止控制台.sh
if [ "${EXAM_LAUNCHER_BOOTSTRAPPED:-}" != "1" ]; then
  _tmp="${TMPDIR:-/tmp}/exam_stop_$$_$(date +%s).sh"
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
  CYAN='\033[96m'; RED='\033[91m'; BOLD='\033[1m'; RESET='\033[0m'
else
  CYAN=''; RED=''; BOLD=''; RESET=''
fi
printf "\n%b\n" "${CYAN}${BOLD}◆ 考试录像控制台${RESET} ${CYAN}· Linux 停止引导${RESET}"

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
  printf "  ${RED}✖${RESET} 未找到可用的 Python 3.8+。\n"
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
  exit 1
fi

"$PY" bin/launcher.py stop --all "$@"
RC=$?
if [ $RC -ne 0 ]; then
  echo
  printf "  ${RED}✖${RESET} 停止失败，退出码 %s。\n" "$RC"
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
fi
exit $RC
