#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""exam_record_frigate_plugin 自动更新与环境补齐（Windows / Linux / macOS 通用，仅标准库）

用法：
    python bin/update.py --on-start      启动前执行：关联/拉取最新代码 + 确保容器运行时 + 补齐 Frigate 镜像与工具
    python bin/update.py --image-refresh 后台检查并更新 Frigate 镜像（不阻塞控制台启动）
    python bin/update.py --check         仅检查版本和状态，不执行拉取

配置：
    data/update.json（可选）:
    {
      "github_url": "https://github.com/liang1481624299/exam_record_frigate_plugin.git",
      "gitee_url": "",
      "auto_update_git": true,
      "auto_start_docker": true,
      "auto_pull_image": true,
      "image_pull_interval_hours": 24
    }
    也可用环境变量 GITHUB_REPO_URL / GITEE_REPO_URL / EXAM_AUTO_UPDATE=0 覆盖。
"""
import concurrent.futures
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent          # bin/
PROJECT_ROOT = ROOT.parent
DATA = ROOT / "data"
STATUS_FILE = DATA / "update_status.json"
CONFIG_FILE = DATA / "update.json"
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import progress          # noqa: E402
import docker_runtime    # noqa: E402
import tools_bootstrap   # noqa: E402
import log_paths         # noqa: E402

try:
    import ui            # noqa: E402
except Exception:        # noqa: BLE001
    class ui:  # 极端情况下 ui.py 缺失也不影响更新
        @staticmethod
        def ok(m): print("  [完成] " + m)
        @staticmethod
        def warn(m): print("  [警告] " + m)
        @staticmethod
        def error(m): print("  [错误] " + m)
        @staticmethod
        def info(m): print("      " + m)
        @staticmethod
        def note(m): print("  " + m)
        @staticmethod
        def keyval(k, v): print(f"      {k}: {v}")

DEFAULT_CONFIG = {
    "github_url": "https://github.com/liang1481624299/exam_record_frigate_plugin.git",
    # 国内备用源：GitHub 不可达时从 Gitee 镜像拉取源码
    "gitee_url": "https://gitee.com/liangdong_xu/exam_record_frigate_plugin.git",
    "auto_update_git": True,
    "auto_start_docker": True,
    "auto_pull_image": True,
    "image_pull_interval_hours": 24,
}

IMAGE_CANDIDATES = [
    "docker.cnb.cool/frigate-cn/frigate:stable",
    "ghcr.dockerproxy.net/blakeblackshear/frigate:stable",
    "ghcr.io/blakeblackshear/frigate:stable",
    "blakeblackshear/frigate:stable",
]

# 源码/文件下载优先走国内可用的 GitHub 加速前缀，直连只作为兜底
GITHUB_PROXIES = [
    "https://gh-proxy.org/",
    "https://gh-proxy.com/",
    "https://ghproxy.net/",
    "https://ghfast.top/",
]


def ensure_git_path():
    """优先使用项目自带的便携 Git（Windows 为 bin/tools/git 下的 MinGit），找不到再退回系统 git。"""
    candidates = [
        ROOT / "tools" / "git" / "cmd" / "git.exe",
        ROOT / "tools" / "git" / "bin" / "git.exe",
        ROOT / "tools" / "git" / "bin" / "git",
        ROOT / "tools" / "git" / "git.exe",
        ROOT / "tools" / "git" / "git",
        ROOT / "tools" / "git" / "mingw64" / "bin" / "git.exe",
    ]
    for exe in candidates:
        if exe.exists():
            d = str(exe.parent)
            cur = os.environ.get("PATH", "")
            parts = cur.split(os.pathsep) if cur else []
            if d not in parts:
                os.environ["PATH"] = d + os.pathsep + cur
            exec_path = ROOT / "tools" / "git" / "mingw64" / "libexec" / "git-core"
            if exec_path.exists():
                os.environ.setdefault("GIT_EXEC_PATH", str(exec_path))
            return str(exe)
    return None


def git_exe():
    return ensure_git_path() or "git"


ensure_git_path()


def run(cmd, timeout=30, env=None, cwd=None):
    kw = {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace",
          "timeout": timeout, "cwd": str(cwd or ROOT)}
    if IS_WIN:
        kw["creationflags"] = CREATE_NO_WINDOW
    try:
        return subprocess.run(cmd, env=env, **kw)
    except subprocess.TimeoutExpired:
        class R:
            returncode = 124
            stdout = ""
            stderr = "命令超时"
        return R()
    except Exception as e:  # noqa: BLE001
        class R:
            returncode = 127
            stdout = ""
            stderr = str(e)
        return R()


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            cur = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(cur, dict):
                cfg.update(cur)
        except Exception:
            pass
    if os.environ.get("GITHUB_REPO_URL"):
        cfg["github_url"] = os.environ["GITHUB_REPO_URL"]
    if os.environ.get("GITEE_REPO_URL"):
        cfg["gitee_url"] = os.environ["GITEE_REPO_URL"]
    if os.environ.get("EXAM_AUTO_UPDATE") in ("0", "false", "False"):
        cfg["auto_update_git"] = False
        cfg["auto_pull_image"] = False
    return cfg


def load_status():
    if STATUS_FILE.exists():
        try:
            return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def write_status(patch):
    DATA.mkdir(parents=True, exist_ok=True)
    cur = load_status()
    cur.update(patch)
    cur["checked_at"] = time.time()
    cur["checked_at_text"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    STATUS_FILE.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")


def exam_active():
    p = DATA / "exam_session.json"
    if not p.exists():
        return False
    try:
        s = json.loads(p.read_text(encoding="utf-8"))
        return s.get("phase") in ("preparing", "recording", "exporting") or bool(s.get("needs_recovery"))
    except Exception:
        return False


def git_info():
    if not (PROJECT_ROOT / ".git").exists():
        return {"ok": False, "commit": "", "branch": "", "dirty": False, "message": "不是 git 仓库"}
    g = git_exe()
    c = run([g, "rev-parse", "--short", "HEAD"], timeout=10, cwd=PROJECT_ROOT)
    b = run([g, "rev-parse", "--abbrev-ref", "HEAD"], timeout=10, cwd=PROJECT_ROOT)
    st = run([g, "status", "--porcelain"], timeout=10, cwd=PROJECT_ROOT)
    if c.returncode == 127:
        return {"ok": False, "commit": "", "branch": "", "dirty": False,
                "message": "未找到 Git（Windows 可运行 bin/ensure_git.ps1，macOS 请安装 Xcode 命令行工具）"}
    # 只把“已跟踪文件”的改动视为 dirty；未跟踪文件（??，如新增模块/用户自备文件）不阻断更新
    tracked_dirty = any(
        ln.strip() and not ln.startswith("??")
        for ln in (st.stdout or "").splitlines()
    )
    return {"ok": c.returncode == 0, "commit": (c.stdout or "").strip(),
            "branch": (b.stdout or "").strip(), "dirty": tracked_dirty}


def _git_env():
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o ConnectTimeout=4"
    env.setdefault("GIT_HTTP_LOW_SPEED_LIMIT", "8192")
    env.setdefault("GIT_HTTP_LOW_SPEED_TIME", "12")
    return env


def _backup_code_files(log):
    """首次关联仓库前，完整备份代码与启动脚本（排除 tools/data/录像等大目录），防止 zip 内手改被覆盖。"""
    try:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = DATA / "backup" / ("pre-git-init-" + stamp)
        backup_dir.mkdir(parents=True, exist_ok=True)
        ignore = shutil.ignore_patterns(
            "tools", "data", "log", "recordings", "exports", ".git", "__pycache__",
            "*.mp4", "*.mkv", "*.mov", "*.zip", "*.part", "*.db", "*.log")
        shutil.copytree(PROJECT_ROOT, backup_dir, ignore=ignore, dirs_exist_ok=True)
        log(f"  现有代码与启动脚本已备份到 {backup_dir.relative_to(PROJECT_ROOT)}")
    except Exception as e:  # noqa: BLE001
        log("  代码备份失败（继续）：" + str(e)[:120])


def ensure_git_repo(cfg, log):
    """压缩包解压（无 .git）时：git init + 关联远程 + 拉取 main 并对齐，使后续可自动更新。"""
    if (PROJECT_ROOT / ".git").exists():
        return True
    g = git_exe()
    env = _git_env()
    github_url = (cfg.get("github_url") or "").strip()
    gitee_url = (cfg.get("gitee_url") or "").strip()
    source_url = github_url or gitee_url
    if not source_url:
        log("  未配置仓库地址，无法关联源码。")
        return False

    looks_like_source = (PROJECT_ROOT / "bin" / "launcher.py").exists()
    if not looks_like_source:
        log("  首次运行：正在克隆源码仓库…")
        clone_sources = []
        if gitee_url:
            clone_sources.append(("Gitee 国内源", gitee_url))
        if github_url:
            clone_sources.append(("GitHub", github_url))
        for name, url in clone_sources:
            rc = progress.run_live([g, "clone", "--depth", "1", "--progress", url,
                                    str(PROJECT_ROOT)], env=env, timeout=900)
            if rc == 0:
                return True
            log(f"  {name} 克隆失败，尝试下一个源…")
        return False

    log("  当前目录是压缩包解压版（无 .git），首次启动需要克隆/关联最新源码（仅拉取最新版本，下方实时显示下载进度）…")
    _backup_code_files(log)
    # 初始化仓库（旧版 git 不支持 init -b main，失败后用 symbolic-ref 兜底）
    rc = run([g, "init", "-b", "main"], timeout=20, cwd=PROJECT_ROOT, env=env).returncode
    if rc != 0:
        run([g, "init"], timeout=20, cwd=PROJECT_ROOT, env=env)
        run([g, "symbolic-ref", "HEAD", "refs/heads/main"], timeout=10, cwd=PROJECT_ROOT)
    run([g, "remote", "remove", "origin"], timeout=10, cwd=PROJECT_ROOT)
    run([g, "remote", "add", "origin", source_url], timeout=10, cwd=PROJECT_ROOT)

    # 压缩包版：Gitee 国内源 + GitHub 加速/直连 测速后择优
    candidates = []
    if gitee_url:
        candidates.append(("Gitee", gitee_url))
    if github_url:
        for px in GITHUB_PROXIES:
            candidates.append(("GitHub 加速 " + px.split("//")[1].split("/")[0], px + github_url))
        candidates.append(("GitHub 直连", github_url))
    candidates = _order_sources(candidates, log)

    fetched = False
    for name, url in candidates:
        log(f"  正在从 {name} 克隆最新源码（main 分支，下载进度见下）…")
        # 临时把 origin 指向当前源，使 fetch 更新 refs/remotes/origin/main；成功后恢复官方地址
        run([g, "remote", "set-url", "origin", url], timeout=10, cwd=PROJECT_ROOT, env=env)
        rc = progress.run_live([g, "fetch", "--depth", "1", "--progress", "origin", "main"],
                               env=env, cwd=PROJECT_ROOT, timeout=600)
        if rc == 0:
            fetched = True
            break
        log(f"  {name} 获取失败，尝试下一个源…")
    run([g, "remote", "set-url", "origin", source_url], timeout=10,
        cwd=PROJECT_ROOT, env=env)
    if not fetched:
        log("  所有源码源均不可达，本次以当前压缩包版本继续运行（不影响启动）。")
        return False

    # zip 内源码在 git 看来都是未跟踪文件，checkout 会因覆盖未跟踪文件失败；
    # reset --hard 强制对齐 FETCH_HEAD 并建立 main 分支，同时保留被忽略的 tools/data/录像目录。
    rc = run([g, "reset", "--hard", "FETCH_HEAD"], timeout=60,
             cwd=PROJECT_ROOT, env=env).returncode
    if rc != 0:
        run([g, "checkout", "-f", "-B", "main", "FETCH_HEAD"], timeout=60,
            cwd=PROJECT_ROOT, env=env)
    run([g, "branch", "--set-upstream-to=origin/main", "main"], timeout=10,
        cwd=PROJECT_ROOT, env=env)
    log("  源码仓库关联完成，后续启动可自动更新。")
    return True


def _is_crlf_noise(g):
    """已跟踪文件有改动，但忽略 CR 差异后没有实质内容变化（Windows autocrlf / 行尾归一化造成的假脏）。"""
    st = run([g, "status", "--porcelain"], timeout=10, cwd=PROJECT_ROOT)
    tracked = [ln for ln in (st.stdout or "").splitlines()
               if ln.strip() and not ln.startswith("??")]
    if not tracked:
        return False
    # 与 HEAD 比较可同时覆盖已暂存与未暂存改动；忽略 CR 后若为空，说明只是行尾差异
    d = run([g, "diff", "HEAD", "--ignore-cr-at-eol", "--name-only"],
            timeout=10, cwd=PROJECT_ROOT)
    return not (d.stdout or "").strip()


def _probe_git_latency(url, timeout=5):
    """用 git smart-http 的 info/refs 探测仓库源响应耗时，返回秒数；失败返回 None。"""
    probe_url = url.rstrip("/") + "/info/refs?service=git-upload-pack"
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(probe_url, headers={
            "User-Agent": "git/2.40.0",
            "Accept": "*/*",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) >= 400:
                return None
            resp.read(512)
        return time.monotonic() - t0
    except Exception:
        return None


def _order_sources(candidates, log):
    """并行探测各代码源延迟，快的排前面；全部探测失败时保持原顺序兜底。"""
    if len(candidates) <= 1:
        return candidates
    probed = []
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(candidates)))
    futs = {pool.submit(_probe_git_latency, url): (name, url) for name, url in candidates}
    done, pending = concurrent.futures.wait(futs, timeout=4.0)
    for fut in done:
        name, url = futs[fut]
        try:
            dt = fut.result()
        except Exception:
            dt = None
        probed.append((dt, name, url))
    for fut in pending:
        fut.cancel()
        name, url = futs[fut]
        probed.append((None, name, url))
    pool.shutdown(wait=False, cancel_futures=True)
    probed.sort(key=lambda x: (x[0] is None, x[0] if x[0] is not None else 0))
    parts = []
    for dt, name, _ in probed:
        parts.append(f"{name} 不可达" if dt is None else f"{name} {dt:.2f}s")
    log("  [测速] " + "  |  ".join(parts))
    return [(name, url) for _, name, url in probed]


def _fetch_sources(cfg, g, env, log):
    """按测速排序从 Gitee / GitHub 加速代理 / GitHub 直连 fetch main，返回 (ok, source_name, error)。"""
    candidates = []
    if cfg.get("gitee_url"):
        candidates.append(("Gitee", cfg["gitee_url"]))
    if cfg.get("github_url"):
        for px in GITHUB_PROXIES:
            candidates.append(("GitHub 加速 " + px.split("//")[1].split("/")[0],
                              px + cfg["github_url"]))
        candidates.append(("GitHub 直连", cfg["github_url"]))
    candidates = _order_sources(candidates, log)
    errs = []
    for name, url in candidates:
        log(f"[更新] 尝试从 {name} 获取最新代码…")
        rc = progress.run_live([g, "fetch", "--progress", url, "main"],
                               env=env, cwd=PROJECT_ROOT, timeout=300)
        if rc == 0:
            return True, name, ""
        errs.append(f"{name}: fetch 失败")
    return False, "", "；".join(errs)


def git_update(cfg, log):
    info = {"ok": False, "updated": False, "before": "", "after": "", "source": "", "message": ""}
    if not cfg.get("auto_update_git", True):
        info["message"] = "已关闭自动更新代码"
        return info

    # 启动脚本第 1 步已经在打开脚本的第一时间拉取过最新源码（含脚本自身）。
    if os.environ.get("EXAM_SOURCE_PREUPDATED") == "1":
        gi0 = git_info()
        sha = gi0.get("commit") or "unknown"
        info.update({"ok": True, "updated": False, "before": sha, "after": sha,
                     "source": "startup-script",
                     "message": f"启动脚本第 1 步已拉取最新源码（{sha}）"})
        log("[更新] " + info["message"])
        return info

    gi = git_info()
    if not gi.get("ok"):
        # 压缩包解压版：先尝试首次关联，再重新检查
        if ensure_git_repo(cfg, log):
            gi = git_info()
        else:
            info["message"] = gi.get("message") or "不是 git 仓库，跳过代码更新"
            return info

    g = git_exe()
    env = _git_env()
    info["before"] = info["after"] = gi.get("commit", "")

    old_full = run([g, "rev-parse", "HEAD"], timeout=10, cwd=PROJECT_ROOT).stdout.strip()
    ok, source, err = _fetch_sources(cfg, g, env, log)
    if not ok:
        # fetch 只读远程、不修改工作区，无需恢复本地改动
        info["message"] = err or "所有更新源均不可达，保留当前版本"
        log("[更新] " + info["message"])
        return info

    new = run([g, "rev-parse", "FETCH_HEAD"], timeout=10, cwd=PROJECT_ROOT)
    new_commit = (new.stdout or "").strip()
    if not new_commit or new_commit == old_full:
        # 远程没有新提交：完全不触碰工作区，避免对本地未提交改动做无谓的备份/stash
        info.update({"ok": True, "updated": False, "source": source,
                     "after": gi.get("commit"),
                     "message": f"当前已是最新版本（{gi.get('commit')}）"})
        log("[更新] " + info["message"])
        return info

    # 远程提交是本地 HEAD 的祖先（本地领先/分叉）：不算有新版本，不 stash、不动工作区
    anc = run([g, "merge-base", "--is-ancestor", new_commit, "HEAD"],
              timeout=10, cwd=PROJECT_ROOT)
    if anc.returncode == 0:
        info.update({"ok": True, "updated": False, "source": source,
                     "after": gi.get("commit"),
                     "message": f"本地分支领先于远端（{gi.get('commit')}），跳过自动更新"})
        log("[更新] " + info["message"])
        return info

    # —— 远程确有新版本、需要合并；此时才处理会阻挡更新的本地改动 ——

    # 1) 换行符噪声：直接还原，避免 Windows 检出的 CRLF 挡住更新
    if gi.get("dirty") and _is_crlf_noise(g):
        log("[更新] 检测到 CRLF/LF 换行符差异，自动规范化…")
        run([g, "checkout", "--", "."], timeout=20, cwd=PROJECT_ROOT, env=env)
        gi = git_info()

    # 2) 真实本地修改：备份 patch + stash，更新后尝试恢复；冲突则以远程为准并保留备份
    stashed = False
    if gi.get("dirty"):
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = DATA / "backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        patch_file = backup_dir / f"local-changes-{ts}.patch"
        diff = run([g, "diff", "HEAD"], timeout=20, cwd=PROJECT_ROOT)
        if (diff.stdout or "").strip():
            try:
                patch_file.write_text(diff.stdout, encoding="utf-8")
            except Exception:
                pass
        log(f"[更新] 检测到本地修改，已备份 patch 到 {patch_file.relative_to(PROJECT_ROOT)}，暂存后更新…")
        st = run([g, "stash", "push", "-m", f"auto-update-backup-{ts}"],
                 timeout=30, cwd=PROJECT_ROOT, env=env)
        stashed = st.returncode == 0
        gi = git_info()

    # 3) 快进合并；失败且本地无独有提交时，备份已在 stash/patch，直接对齐远程
    m = run([g, "merge", "--ff-only", "FETCH_HEAD"], timeout=60,
            cwd=PROJECT_ROOT, env=env)
    if m.returncode != 0:
        ahead = run([g, "rev-list", "--count", "FETCH_HEAD..HEAD"],
                    timeout=10, cwd=PROJECT_ROOT).stdout.strip()
        if ahead == "0":
            log("[更新] 无法快进合并，按远程版本对齐（本地改动已备份）…")
            run([g, "reset", "--hard", "FETCH_HEAD"], timeout=60,
                cwd=PROJECT_ROOT, env=env)
        else:
            if stashed:
                run([g, "stash", "pop"], timeout=30, cwd=PROJECT_ROOT, env=env)
            info["message"] = "本地存在独有提交，为避免覆盖已跳过自动更新，请手动处理 git 合并"
            log("[更新] " + info["message"])
            return info

    # 4) 恢复更新前暂存的本地修改；冲突时以远程为准，stash 与 patch 保留
    if stashed:
        pop = run([g, "stash", "pop"], timeout=30, cwd=PROJECT_ROOT, env=env)
        if pop.returncode != 0:
            run([g, "reset", "--hard", "HEAD"], timeout=20, cwd=PROJECT_ROOT)
            log("[更新] 本地修改与新版冲突，已使用远程版本；原改动保留在 git stash 与 bin/data/backup/。")

    after = git_info().get("commit", new_commit[:7])
    info.update({"ok": True, "updated": True, "source": source, "after": after,
                 "message": f"已从 {source} 更新 {gi.get('commit')} → {after}"})
    log("[更新] " + info["message"])
    return info


# ---------------------------------------------------------------- Docker

def docker_ready():
    info = docker_runtime.find_runtime()
    if info:
        docker_runtime.apply_runtime(info)
        return True, docker_runtime.describe(info)
    return False, "未连接到容器运行时"


def ensure_wsl_updated(log=print):
    """Windows：源码更新完成后执行 wsl --update，避免 Docker Desktop 因 WSL 过旧起不来。"""
    if not IS_WIN:
        return {"ok": True, "message": "非 Windows，跳过 WSL 更新"}
    # 启动脚本第 2 步（bootstrap_env.ps1）已先检查/更新过 WSL（优先国内镜像），
    # 10 分钟内不重复触发 wsl --update / 提权。
    try:
        marker = DATA / "wsl_update.json"
        if marker.exists():
            st = json.loads(marker.read_text(encoding="utf-8-sig"))
            age = time.time() - float(st.get("ts", 0))
            if 0 <= age <= 600 and st.get("status") in ("ok", "skip"):
                msg = st.get("message") or "启动脚本已检查 WSL"
                log("[更新] " + msg + "（启动脚本已处理，跳过重复更新）")
                return {"ok": True, "message": msg, "from_bootstrap": True}
    except Exception:
        pass
    wsl = shutil.which("wsl.exe") or shutil.which("wsl")
    if not wsl:
        log("[更新] 未检测到 wsl.exe，跳过 WSL 更新（将由 Docker Desktop 安装流程处理）")
        return {"ok": False, "message": "未检测到 WSL"}

    last_text = [""]

    def _run_wsl(args, timeout=300):
        try:
            r = subprocess.run([wsl] + args, capture_output=True, timeout=timeout,
                               creationflags=CREATE_NO_WINDOW)
            raw = (r.stdout or b"") + b"\n" + (r.stderr or b"")
            # wsl.exe 在 Windows 上输出 UTF-16LE；按字节读取后判断编码，避免解码出 NUL 乱码
            if raw.count(b"\x00") > max(4, len(raw) // 8):
                text = raw.decode("utf-16-le", errors="replace")
            else:
                text = raw.decode("utf-8", errors="replace")
            text = text.replace("\x00", "").strip()
            last_text[0] = text
            if r.returncode != 0:
                for line in text.splitlines():
                    line = line.strip()
                    if line:
                        log("  " + line)
            return r.returncode
        except subprocess.TimeoutExpired:
            log("  wsl " + " ".join(args) + " 超时")
            return 124
        except Exception as e:  # noqa: BLE001
            log("  wsl 执行失败：" + str(e)[:120])
            return 1

    log("[更新] 检查 WSL 更新（wsl --update），确保 Docker Desktop 可正常启动…")
    rc = _run_wsl(["--update"])
    if rc != 0:
        log(f"  wsl --update 返回 {rc}，尝试 --web-download…")
        rc = _run_wsl(["--update", "--web-download"])
    if rc == 0:
        low = last_text[0].lower()
        msg = "WSL 已是最新版本" if ("already installed" in low or "最新版本" in last_text[0]) else "WSL 已更新"
        log("[更新] " + msg)
        return {"ok": True, "message": msg}

    # 非管理员终端可能没有权限更新 WSL：按需请求一次提权
    try:
        import elevate
        log("  需要管理员权限更新 WSL，正在请求授权…")
        rc = elevate.run_admin([wsl, "--update"], timeout=300)
        if rc != 0:
            rc = elevate.run_admin([wsl, "--update", "--web-download"], timeout=300)
        if rc == 0:
            log("[更新] WSL 已更新（管理员）")
            return {"ok": True, "message": "WSL 已更新（管理员）"}
    except Exception as e:  # noqa: BLE001
        log("  提权更新 WSL 失败：" + str(e)[:120])
    log("[警告] WSL 更新未成功（可能是网络或已是最新），继续尝试启动 Docker")
    return {"ok": False, "message": "WSL 更新失败"}


def ensure_docker(cfg, log):
    out = {"ok": False, "started": False, "message": ""}
    if not cfg.get("auto_start_docker", True):
        ok, msg = docker_ready()
        if ok:
            out.update({"ok": True, "message": msg})
        else:
            out["message"] = "容器运行时未运行，且已关闭自动启动"
        return out
    info = docker_runtime.ensure_runtime(log=log, timeout=240, auto_install=True)
    if info:
        out.update({"ok": True, "started": True, "message": docker_runtime.describe(info)})
        log("[更新] 容器运行时已就绪：" + out["message"])
    else:
        out["message"] = "无法连接容器运行时（Docker Desktop / Kiri / OrbStack / Colima / Rancher），请先启动后重试"
        log("[更新] " + out["message"])
    return out


def local_images():
    r = run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"], timeout=20)
    return [x.strip() for x in (r.stdout or "").splitlines() if x.strip()]


def pick_local_image(cfg):
    env_img = (os.environ.get("FRIGATE_IMAGE") or "").strip()
    if env_img:
        return env_img
    have = local_images()
    for c in IMAGE_CANDIDATES:
        if c in have:
            return c
    for h in have:
        if "frigate" in h.lower():
            return h
    return None


def network_reachable(url):
    try:
        if "://" in url:
            host = url.split("://", 1)[1].split("/", 1)[0].split("@")[-1].split(":")[0]
        else:
            host = url.split("//", 1)[-1].split("/", 1)[0].split(":")[0]
        with socket.create_connection((host, 443), timeout=2):
            return True
    except Exception:
        return False


def _docker_pull(image, platform, log):
    # 优先用 Range 分片并发下载 + docker load：国内源单连接 docker pull 往往只有
    # 0.4MB/s，2GB 镜像会超过 20 分钟超时；加速失败再回退原生 docker pull。
    try:
        import image_bootstrap
        if image_bootstrap.pull_image_accelerated(image, platform, log=log):
            return 0
    except Exception as e:  # noqa: BLE001
        log("[警告] 镜像并行加速下载失败，回退原生 docker pull：" + str(e)[:160])
    cmd = ["docker", "pull", "--platform", platform, image]
    return progress.run_live(cmd, timeout=1200)


def pull_image(log, timeout=1200):
    """按候选源拉取；优先宿主原生架构，arm64 失败时回退 amd64（Rosetta 模拟）。"""
    runtime = docker_runtime.find_runtime()
    native = docker_runtime.native_platform(runtime)
    errs = []
    for c in IMAGE_CANDIDATES:
        if not network_reachable(c):
            errs.append(f"{c.split('/')[0]} 网络不可达")
            continue
        log(f"[更新] 正在拉取 Frigate 镜像：{c}（{native}）")
        if _docker_pull(c, native, log) == 0:
            log(f"[更新] 镜像拉取成功：{c}")
            return c, errs
        if native == "linux/arm64":
            log("[更新] 原生 arm64 拉取失败，尝试 amd64 镜像（Kiri/Docker 可经 Rosetta 模拟运行）…")
            if _docker_pull(c, "linux/amd64", log) == 0:
                log(f"[更新] 已通过 amd64 兼容模式拉取：{c}")
                return c, errs
        errs.append(f"{c}: 拉取失败（见上方输出）")
    return None, errs


def ensure_image(cfg, log, force=False):
    out = {"ok": False, "selected": "", "pulled": False, "message": ""}
    local = pick_local_image(cfg)
    if local and not force:
        out.update({"ok": True, "selected": local, "message": "使用本机已有镜像"})
        return out
    if local and force:
        st = load_status()
        last = float(st.get("last_image_pull") or 0)
        interval = float(cfg.get("image_pull_interval_hours") or 24) * 3600
        if time.time() - last < interval:
            out.update({"ok": True, "selected": local, "message": "镜像在检查间隔内，跳过拉取"})
            return out
    if not cfg.get("auto_pull_image", True) and local:
        out.update({"ok": True, "selected": local, "message": "已关闭自动更新镜像"})
        return out
    pulled, errs = pull_image(log, timeout=1200 if not local else 600)
    if pulled:
        out.update({"ok": True, "selected": pulled, "pulled": True,
                    "message": "已拉取最新 Frigate 镜像"})
        write_status({"last_image_pull": time.time(),
                      "last_image_pull_text": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        return out
    if local:
        out.update({"ok": True, "selected": local,
                    "message": "镜像更新失败，继续使用本机镜像（" + "；".join(errs[:2]) + "）"})
        return out
    out["message"] = "没有本机镜像且拉取失败：" + "；".join(errs[:2])
    return out


def ensure_dirs():
    for p in (DATA, ROOT / "exports", ROOT / "recordings", DATA / "config", DATA / "backup"):
        try:
            p.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass


def check_tools():
    try:
        return tools_bootstrap.check_all()
    except Exception:
        return []


def run_on_start(log, manual=False):
    cfg = load_config()
    ensure_dirs()
    status = {"available": True, "manual": bool(manual), "steps": [], "errors": [],
              "skipped": "", "restart_required": False}
    if exam_active():
        status["skipped"] = "考试进行中或存在待恢复考试，已跳过自动更新"
        status["git"] = {"ok": False, "message": status["skipped"]}
        status["docker"] = {"ok": False, "message": "已跳过"}
        status["image"] = {"ok": False, "message": "已跳过"}
        status["tools"] = check_tools()
        write_status(status)
        log("[更新] " + status["skipped"])
        return status

    # 先确保 Git 可用（Windows 首次运行会自动从国内高校镜像补齐便携 MinGit）
    if tools_bootstrap.find_tool("git") is None:
        log("[更新] 未检测到 Git，先自动补齐（国内镜像测速优先）…")
        tools_bootstrap.ensure_all(log=log, names=["git"])

    gi = git_update(cfg, log)
    status["git"] = gi
    status["steps"].append(gi.get("message", ""))
    if gi.get("updated"):
        status["restart_required"] = True
        status["errors"].append("代码已更新，请重启控制台使新后端生效")

    # Windows：源码更新完成后再更新 WSL，否则 Docker Desktop 可能因 WSL 过旧无法启动
    if IS_WIN:
        status["wsl"] = ensure_wsl_updated(log)

    # 工具版本检查与缺失补齐：FFmpeg 走 npmmirror 高速镜像，避免慢速源卡住
    try:
        tools = tools_bootstrap.ensure_all(log=log)
        status["tools"] = tools
    except Exception as e:  # noqa: BLE001
        status["tools"] = check_tools()
        log("[更新] 工具检查异常：" + str(e)[:120])

    # 采集硬依赖未就绪时不再继续安装/拉取 Docker 与镜像，交给 launcher 统一中止启动
    missing_required = []
    for req in ("ffmpeg", "ffprobe", "mediamtx"):
        row = next((r for r in (status.get("tools") or []) if r.get("name") == req), None)
        if not row or not row.get("ok") or not row.get("version"):
            missing_required.append(req)
    if missing_required:
        msg = "启动已中止：必需组件未就绪：" + "、".join(missing_required)
        status["docker"] = {"ok": False, "message": "已跳过（必需组件未就绪）"}
        status["image"] = {"ok": False, "message": "已跳过（必需组件未就绪）"}
        status["errors"].append(msg)
        log("[错误] " + msg)
        write_status(status)
        return status

    dk = ensure_docker(cfg, log)
    status["docker"] = dk
    status["steps"].append(dk.get("message", ""))
    if not dk.get("ok"):
        status["errors"].append(dk.get("message", "容器运行时不可用"))
    else:
        img = ensure_image(cfg, log, force=False)
        status["image"] = img
        status["steps"].append(img.get("message", ""))
        if not img.get("ok"):
            status["errors"].append(img.get("message", "Frigate 镜像不可用"))

    write_status(status)
    return status


def run_image_refresh(log):
    cfg = load_config()
    if exam_active():
        log("[更新] 考试进行中，跳过镜像后台更新")
        return
    if not cfg.get("auto_pull_image", True):
        return
    info = docker_runtime.find_runtime()
    if not info:
        return
    docker_runtime.apply_runtime(info)
    img = ensure_image(cfg, log, force=True)
    st = load_status()
    st["image"] = img
    steps = list(st.get("steps") or [])
    steps.append(img.get("message", ""))
    st["steps"] = steps[-12:]
    write_status(st)
    log("[更新] 镜像检查：" + img.get("message", ""))


def main(argv):
    flags = set(argv[1:])
    logf = log_paths.get_path("startup", "update.log")

    def log(msg):
        line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
        try:
            logf.parent.mkdir(parents=True, exist_ok=True)
            with open(logf, "a", encoding="utf-8") as fp:
                fp.write(line + "\n")
        except Exception:
            pass
        # 终端不显示时间戳，按窗口宽度自动换行，避免一条日志折成好几行
        text = str(msg or "").strip()
        for raw in text.splitlines():
            ln = raw.strip()
            if not ln:
                continue
            if ln.startswith("[测速] "):
                ui.pack("  [测速] ", ln[len("[测速] "):].split("  |  "), sep="  ·  ")
            elif ln.startswith("[更新] "):
                ui.info(ln[len("[更新] "):])
            elif ln.startswith("[工具] "):
                ui.info(ln[len("[工具] "):])
            elif ln.startswith("[警告] "):
                ui.warn(ln[len("[警告] "):])
            elif ln.startswith("[错误] "):
                ui.error(ln[len("[错误] "):])
            elif ln.startswith("[完成] "):
                ui.ok(ln[len("[完成] "):])
            else:
                ui.note(ln)

    if "--check" in flags:
        cfg = load_config()
        st = load_status()
        st["config"] = {k: cfg.get(k) for k in ("github_url", "gitee_url", "auto_update_git",
                                               "auto_pull_image", "image_pull_interval_hours")}
        st["git_current"] = git_info()
        st["docker"] = (lambda i: {"ok": bool(i), "message": docker_runtime.describe(i)})(
            docker_runtime.find_runtime())
        st["tools"] = check_tools()
        st["available"] = True
        write_status(st)
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0
    if "--image-refresh" in flags:
        run_image_refresh(log)
        return 0
    if "--on-start" in flags:
        st = run_on_start(log, manual="--manual" in flags)
        if st.get("errors"):
            return 0  # 不阻塞启动，由启动器根据 docker 状态提示
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
