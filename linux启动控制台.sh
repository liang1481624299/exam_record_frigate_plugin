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

# === 第 1 步：先拉取最新源码（包括本启动脚本），再用更新后的脚本重新执行 ===
if [ "${EXAM_LAUNCHER_UPDATED:-}" != "1" ]; then
  export EXAM_LAUNCHER_UPDATED=1
  _GIT=""
  for _g in "$ROOT/bin/tools/git/bin/git" "$ROOT/bin/tools/git/git" git; do
    if command -v "$_g" >/dev/null 2>&1; then _GIT="$_g"; break; fi
  done
  if [ -n "$_GIT" ] && [ -d "$ROOT/.git" ]; then
    export GIT_TERMINAL_PROMPT=0
    _before=$("$_GIT" -C "$ROOT" rev-parse --short HEAD 2>/dev/null)
    _dirty=$("$_GIT" -C "$ROOT" status --porcelain 2>/dev/null | grep -v '^??' || true)
    if [ -z "$_dirty" ]; then
      printf "  ◆ 第 1 步：先拉取最新源码（包括启动脚本）…\n"
      _fetched=0
      if "$_GIT" -C "$ROOT" -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=15 fetch origin --prune >/dev/null 2>&1; then
        _fetched=1
        _up=$("$_GIT" -C "$ROOT" rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null || true)
        [ -n "$_up" ] || _up="origin/main"
      else
        _gitee_url="${GITEE_REPO_URL:-https://gitee.com/liangdong_xu/exam_record_frigate_plugin.git}"
        printf "  ◆ GitHub 不可达，尝试从国内备用源 Gitee 拉取源码…\n"
        if "$_GIT" -C "$ROOT" -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=15 fetch --no-tags "$_gitee_url" main >/dev/null 2>&1; then
          _fetched=1
          _up="FETCH_HEAD"
        fi
      fi
      if [ "$_fetched" = "1" ]; then
        if "$_GIT" -C "$ROOT" merge --ff-only "$_up" >/dev/null 2>&1; then
          _after=$("$_GIT" -C "$ROOT" rev-parse --short HEAD 2>/dev/null)
          if [ "$_before" != "$_after" ]; then
            printf "  ✔ 源码已更新：%s → %s\n" "$_before" "$_after"
          else
            printf "  ✔ 源码已是最新版本：%s\n" "$_after"
          fi
          export EXAM_SOURCE_PREUPDATED=1
        else
          printf "  ▲ 无法快进合并（本地提交或分叉），使用当前版本继续\n"
        fi
      else
        printf "  ▲ 拉取远程失败（GitHub 与 Gitee 均不可达），先用当前版本继续\n"
      fi
    else
      printf "  ▲ 检测到本地未提交改动，跳过脚本级拉取（后续由 launcher 备份后再更新）\n"
    fi
  else
    printf "  ▲ Git 或仓库未就绪，跳过脚本级更新（后续环境补齐流程会再次处理）\n"
  fi
  if [ -f "$ROOT/linux启动控制台.sh" ]; then
    export EXAM_LAUNCHER_BOOTSTRAPPED=1
    export EXAM_LAUNCHER_ROOT="$ROOT"
    exec /bin/sh "$ROOT/linux启动控制台.sh" "$@"
  fi
fi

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
find_python() {
  PY=""
  for CAND in "bin/tools/python/bin/python3" "bin/tools/python/python3" "python3"; do
    if [ -x "$CAND" ] || command -v "$CAND" >/dev/null 2>&1; then
      if "$CAND" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
        PY="$CAND"
        return 0
      fi
    fi
  done
  return 1
}

find_python || {
  printf "  ${CYAN}◆${RESET} 未找到可用的 Python 3.8+，尝试自动安装系统 Python3…\n"
  SUDO=""
  if [ "$(id -u)" != "0" ] && command -v sudo >/dev/null 2>&1; then
    if sudo -n true >/dev/null 2>&1; then SUDO="sudo -n"; else SUDO="sudo"; fi
  fi
  if [ "$(id -u)" != "0" ] && [ -z "$SUDO" ]; then
    printf "  ${RED}✖${RESET} 缺少 sudo，无法自动安装 Python3。\n"
    if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
    exit 1
  fi
  if command -v apt-get >/dev/null 2>&1; then
    $SUDO apt-get update >/dev/null 2>&1 || true
    $SUDO DEBIAN_FRONTEND=noninteractive apt-get install -y python3 >/dev/null 2>&1 || true
    if ! command -v python3 >/dev/null 2>&1 && [ -r /etc/os-release ]; then
      . /etc/os-release
      CODENAME="${VERSION_CODENAME:-}"
      if [ -n "$CODENAME" ]; then
        for BASE in "https://mirrors.ustc.edu.cn/ubuntu/" "https://mirrors.aliyun.com/ubuntu/" "https://mirrors.tuna.tsinghua.edu.cn/ubuntu/"; do
          if curl -fsSL --max-time 4 "${BASE}dists/${CODENAME}/InRelease" >/dev/null 2>&1; then
            SRC=/tmp/exam_apt_mirror.list
            PARTS=/tmp/exam_apt_sourceparts
            mkdir -p "$PARTS"
            {
              printf 'deb %s %s main restricted universe multiverse\n' "$BASE" "$CODENAME"
              printf 'deb %s %s-updates main restricted universe multiverse\n' "$BASE" "$CODENAME"
              printf 'deb %s %s-security main restricted universe multiverse\n' "$BASE" "$CODENAME"
            } > "$SRC"
            $SUDO apt-get -o "Dir::Etc::sourcelist=$SRC" -o "Dir::Etc::sourceparts=$PARTS" update >/dev/null 2>&1 || true
            $SUDO DEBIAN_FRONTEND=noninteractive apt-get -o "Dir::Etc::sourcelist=$SRC" -o "Dir::Etc::sourceparts=$PARTS" install -y python3 >/dev/null 2>&1 || true
            command -v python3 >/dev/null 2>&1 && break
          fi
        done
      fi
    fi
  elif command -v dnf >/dev/null 2>&1; then
    $SUDO dnf install -y python3 >/dev/null 2>&1 || true
  elif command -v pacman >/dev/null 2>&1; then
    $SUDO pacman -Sy --noconfirm python >/dev/null 2>&1 || true
  elif command -v apk >/dev/null 2>&1; then
    $SUDO apk add --no-cache python3 >/dev/null 2>&1 || true
  fi
  hash -r 2>/dev/null || true
  find_python || {
    printf "  ${RED}✖${RESET} 自动安装 Python3 失败，请手动安装 python3（例如：sudo apt-get install -y python3）。\n"
    if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
    exit 1
  }
}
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
  if [ -f "$ROOT/bin/log_report.py" ]; then
    "$PY" "$ROOT/bin/log_report.py" --auto --open --reason "控制台启动失败" || true
  fi
  if [ -t 0 ]; then read -r -p "按回车键关闭窗口..." _; fi
fi
exit $RC
