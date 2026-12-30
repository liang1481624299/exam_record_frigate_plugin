#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""exam_record_frigate_plugin 自动更新与环境补齐（Windows / Linux / macOS 通用，仅标准库）

用法：
    python bin/update.py --on-start      启动前执行：拉取项目最新代码(GitHub→Gitee) + 确保 Docker 可用 + 补齐 Frigate 镜像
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
import json
import os
import socket
import subprocess
import sys
import time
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

DEFAULT_CONFIG = {
    "github_url": "https://github.com/liang1481624299/exam_record_frigate_plugin.git",
    "gitee_url": "",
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


def ensure_docker_path():
    extra = []
    if IS_MAC:
        extra = [
            os.path.expanduser("~/.kiri/bin"),
            "/Applications/Docker.app/Contents/Resources/bin",
            "/usr/local/bin",
            "/opt/homebrew/bin",
        ]
    elif IS_WIN:
        extra = [
            os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Docker", "Docker", "resources", "bin"),
            os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Docker", "Docker", "resources", "bin"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Docker", "Docker", "resources", "bin"),
        ]
    if extra:
        cur = os.environ.get("PATH", "")
        parts = cur.split(os.pathsep) if cur else []
        add = [p for p in extra if p and os.path.isdir(p) and p not in parts]
        if add:
            os.environ["PATH"] = os.pathsep.join(add + parts)


ensure_docker_path()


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
    except Exception as e:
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
                "message": "未找到 Git（项目便携版目录：bin/tools/git；Windows 可运行 bin/ensure_git.ps1）"}
    return {"ok": c.returncode == 0, "commit": (c.stdout or "").strip(),
            "branch": (b.stdout or "").strip(), "dirty": bool((st.stdout or "").strip())}


def git_update(cfg, log):
    info = {"ok": False, "updated": False, "before": "", "after": "", "source": "", "message": ""}
    if not cfg.get("auto_update_git", True):
        info["message"] = "已关闭自动更新代码"
        return info
    gi = git_info()
    info["before"] = info["after"] = gi.get("commit", "")
    if not gi.get("ok"):
        info["message"] = gi.get("message") or "不是 git 仓库，跳过"
        return info
    if gi.get("dirty"):
        info["message"] = "本地有未提交修改，已跳过代码更新"
        return info
    old_full = ""
    g = git_exe()
    try:
        old_full = run([g, "rev-parse", "HEAD"], timeout=10, cwd=PROJECT_ROOT).stdout.strip()
    except Exception:
        pass
    urls = []
    if cfg.get("github_url"):
        urls.append(("GitHub", cfg["github_url"]))
    if cfg.get("gitee_url"):
        urls.append(("Gitee", cfg["gitee_url"]))
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o ConnectTimeout=4"
    errs = []
    for name, url in urls:
        if not network_reachable(url):
            errs.append(f"{name}: 网络不可达")
            log(f"[更新] {name} 网络不可达，跳过")
            continue
        log(f"[更新] 尝试从 {name} 获取最新代码: {url}")
        r = run([g, "fetch", "--quiet", url, "main"], timeout=6, env=env, cwd=PROJECT_ROOT)
        if r.returncode != 0:
            msg = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or ["拉取失败"]
            errs.append(f"{name}: {msg[0][:160]}")
            log(f"[更新] {name} 拉取超时/失败，尝试下一个源")
            continue
        new = run([g, "rev-parse", "FETCH_HEAD"], timeout=10, cwd=PROJECT_ROOT)
        new_commit = (new.stdout or "").strip()
        if new_commit and new_commit != old_full:
            m = run([g, "merge", "--ff-only", "FETCH_HEAD"], timeout=10, cwd=PROJECT_ROOT)
            if m.returncode != 0:
                errs.append(f"{name}: 无法快进合并：{(m.stderr or m.stdout or '').strip()[:160]}")
                log(f"[更新] {name} 无法快进合并")
                continue
            after = git_info().get("commit", new_commit[:7])
            info.update({"ok": True, "updated": True, "source": name, "after": after,
                         "message": f"已从 {name} 更新 {gi.get('commit')} → {after}"})
            log(f"[更新] {info['message']}")
            return info
        info.update({"ok": True, "updated": False, "source": name, "after": gi.get("commit"),
                     "message": f"当前已是最新版本（{gi.get('commit')}）"})
        log(f"[更新] {info['message']}")
        return info
    info["message"] = "；".join(errs) if errs else "没有配置可用的更新源"
    log(f"[更新] {info['message']}")
    return info


def docker_ready():
    r = run(["docker", "info"], timeout=20)
    return r.returncode == 0, (r.stderr or r.stdout or "").strip()


def ensure_docker(cfg, log):
    out = {"ok": False, "started": False, "message": ""}
    ok, msg = docker_ready()
    if ok:
        out.update({"ok": True, "message": "Docker 服务可用"})
        return out
    if not cfg.get("auto_start_docker", True):
        out["message"] = "Docker 未运行，且已关闭自动启动"
        return out
    log("[更新] Docker 未运行，尝试自动启动...")
    try:
        if IS_WIN:
            candidates = [
                Path(r"C:\Program Files\Docker\Docker\Docker Desktop.exe"),
                Path(r"C:\Program Files\Docker\Docker\resources\bin\Docker Desktop.exe"),
            ]
            exe = next((p for p in candidates if p.exists()), None)
            if exe:
                subprocess.Popen([str(exe)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                out["started"] = True
            else:
                out["message"] = "未找到 Docker Desktop，请手动安装/启动 Docker"
                return out
        elif IS_MAC:
            # Docker Desktop 或 Kiri 均可
            run(["open", "-a", "Docker"], timeout=15)
            out["started"] = True
        else:
            run(["systemctl", "start", "docker"], timeout=25)
            out["started"] = True
    except Exception as e:
        out["message"] = f"尝试启动 Docker 失败: {e}"
        return out
    deadline = time.time() + (100 if IS_WIN else 60)
    while time.time() < deadline:
        time.sleep(3)
        ok, msg = docker_ready()
        if ok:
            out.update({"ok": True, "message": "Docker 已自动启动"})
            log("[更新] Docker 已就绪")
            return out
    out["message"] = "等待 Docker 服务起动超时，请检查 Docker Desktop/服务"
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


def pull_image(log, timeout=240):
    errs = []
    for c in IMAGE_CANDIDATES:
        if not network_reachable(c):
            errs.append(f"{c.split('/')[0]} 网络不可达")
            continue
        log(f"[更新] 正在拉取 Frigate 镜像: {c}")
        r = run(["docker", "pull", c], timeout=timeout)
        if r.returncode == 0:
            log(f"[更新] 镜像拉取成功: {c}")
            return c, errs
        tail = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or ["拉取失败"]
        errs.append(f"{c}: {tail[0][:140]}")
    return None, errs


def ensure_image(cfg, log, force=False):
    out = {"ok": False, "selected": "", "pulled": False, "message": ""}
    local = pick_local_image(cfg)
    if local and not force:
        out.update({"ok": True, "selected": local, "message": "使用本机已有镜像"})
        return out
    if local and force:
        # 后台刷新：按间隔检查远端
        st = load_status()
        last = float(st.get("last_image_pull") or 0)
        interval = float(cfg.get("image_pull_interval_hours") or 24) * 3600
        if time.time() - last < interval:
            out.update({"ok": True, "selected": local, "message": "镜像在检查间隔内，跳过拉取"})
            return out
    if not cfg.get("auto_pull_image", True) and local:
        out.update({"ok": True, "selected": local, "message": "已关闭自动更新镜像"})
        return out
    pulled, errs = pull_image(log, timeout=240 if not local else 180)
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
    for p in (DATA, ROOT / "exports", ROOT / "recordings", DATA / "config"):
        try:
            p.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass


def check_tools():
    tools = []
    for name in ("ffmpeg", "ffprobe", "mediamtx"):
        exe = name + (".exe" if IS_WIN else "")
        p = ROOT / "tools" / exe
        ok = p.exists()
        tools.append({"name": name, "ok": ok, "path": str(p) if ok else "未找到（放入 bin/tools/）"})
    return tools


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
        write_status(status)
        log("[更新] " + status["skipped"])
        return status
    gi = git_update(cfg, log)
    status["git"] = gi
    status["steps"].append(gi.get("message", ""))
    if gi.get("updated"):
        status["restart_required"] = True
        status["errors"].append("代码已更新，请重启控制台使新后端生效")
    dk = ensure_docker(cfg, log)
    status["docker"] = dk
    status["steps"].append(dk.get("message", ""))
    if not dk.get("ok"):
        status["errors"].append(dk.get("message", "Docker 不可用"))
    else:
        img = ensure_image(cfg, log, force=False)
        status["image"] = img
        status["steps"].append(img.get("message", ""))
        if not img.get("ok"):
            status["errors"].append(img.get("message", "Frigate 镜像不可用"))
    status["tools"] = check_tools()
    write_status(status)
    return status


def run_image_refresh(log):
    cfg = load_config()
    if exam_active():
        log("[更新] 考试进行中，跳过镜像后台更新")
        return
    if not cfg.get("auto_pull_image", True):
        return
    ok, _ = docker_ready()
    if not ok:
        return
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
    logf = DATA / "update.log"

    def log(msg):
        line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
        print(line)
        try:
            DATA.mkdir(parents=True, exist_ok=True)
            with open(logf, "a", encoding="utf-8") as fp:
                fp.write(line + "\n")
        except Exception:
            pass

    if "--check" in flags:
        cfg = load_config()
        st = load_status()
        st["config"] = {k: cfg.get(k) for k in ("github_url", "gitee_url", "auto_update_git",
                                               "auto_pull_image", "image_pull_interval_hours")}
        st["git_current"] = git_info()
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