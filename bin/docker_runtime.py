#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨平台容器运行时发现 / 拉起 / 架构探测（仅标准库）。

兼容：
- Docker Desktop（Windows / macOS，默认 context 或 ~/.docker/run/docker.sock）
- Kiri（macOS，~/.kiri/run/docker.sock，kiri context，轻量 Docker 替代）
- OrbStack（macOS，~/.orbstack/run/docker.sock）
- Colima（macOS / Linux，~/.colima/<profile>/docker.sock）
- 原生 Docker Engine（Linux，/var/run/docker.sock + systemctl）

发现成功后会把 DOCKER_HOST / DOCKER_CONTEXT 注入当前进程环境，
之后所有 docker / docker compose 子进程自动继承，无需修改用户全局 context。

直接运行可做诊断：python3 bin/docker_runtime.py
"""
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0

# 首次启动/安装后等待容器运行时就绪的最长秒数（Docker Desktop 首次初始化较慢）
DEFAULT_TIMEOUT = 240


def ensure_path():
    extra = []
    if IS_MAC:
        extra = [
            os.path.expanduser("~/.kiri/bin"),
            "/Applications/Docker.app/Contents/Resources/bin",
            "/Applications/OrbStack.app/Contents/MacOS",
            "/usr/local/bin",
            "/opt/homebrew/bin",
        ]
    elif IS_WIN:
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")
        extra = [
            os.path.join(pf, "Docker", "Docker", "resources", "bin"),
            os.path.join(pf86, "Docker", "Docker", "resources", "bin"),
            os.path.join(local, "Docker", "Docker", "resources", "bin"),
        ]
    else:
        extra = ["/usr/bin", "/usr/local/bin", os.path.expanduser("~/.docker/bin")]
    cur = os.environ.get("PATH", "")
    parts = cur.split(os.pathsep) if cur else []
    add = [p for p in extra if p and os.path.isdir(p) and p not in parts]
    if add:
        os.environ["PATH"] = os.pathsep.join(add + parts)


ensure_path()


def docker_exe():
    return shutil.which("docker") or ("docker.exe" if IS_WIN else "docker")


def run(cmd, timeout=20, env=None):
    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=env, creationflags=CREATE_NO_WINDOW)
        return r.returncode, (r.stdout or ""), (r.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "", "命令超时"
    except FileNotFoundError as e:
        return 127, "", str(e)
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)


# ---------------------------------------------------------------- 发现

def _info(env=None, timeout=15, context=None):
    cmd = [docker_exe()]
    if context:
        cmd += ["--context", context]
    cmd += ["info", "--format", "{{.ServerVersion}}|{{.Architecture}}|{{.OSType}}"]
    rc, out, err = run(cmd, timeout=timeout, env=env)
    if rc != 0:
        # 旧版 docker 不支持该 format，退回纯 info
        cmd = [docker_exe()]
        if context:
            cmd += ["--context", context]
        cmd += ["info"]
        rc, out, err = run(cmd, timeout=timeout, env=env)
        if rc != 0:
            return None
        return {"version": "", "arch": "", "os": "", "raw": out}
    parts = out.strip().split("|")
    return {
        "version": parts[0].strip() if len(parts) > 0 else "",
        "arch": parts[1].strip() if len(parts) > 1 else "",
        "os": parts[2].strip() if len(parts) > 2 else "",
        "raw": out,
    }


def socket_candidates():
    home = Path.home()
    cands = []
    env_host = os.environ.get("DOCKER_HOST", "")
    if env_host.startswith("unix://"):
        cands.append(env_host[len("unix://"):])
    if IS_MAC:
        cands += [
            str(home / ".docker/run/docker.sock"),
            "/var/run/docker.sock",
            str(home / ".kiri/run/docker.sock"),
            str(home / ".orbstack/run/docker.sock"),
        ]
    elif IS_LINUX:
        cands += [
            "/var/run/docker.sock",
            str(home / ".docker/run/docker.sock"),
            str(home / ".docker/desktop/docker.sock"),
        ]
    colima = home / ".colima"
    if colima.is_dir():
        cands += [str(p / "docker.sock") for p in sorted(colima.glob("*/docker.sock"))]
    seen = set()
    result = []
    for p in cands:
        if p and p not in seen and Path(p).exists():
            seen.add(p)
            result.append(p)
    return result


def list_contexts():
    rc, out, _ = run([docker_exe(), "context", "ls",
                      "--format", "{{.Name}}\t{{.DockerEndpoint}}"], timeout=10)
    rows = []
    if rc == 0:
        for line in out.splitlines():
            if "\t" in line:
                name, endpoint = line.split("\t", 1)
                rows.append((name.strip(), endpoint.strip()))
    return rows


def current_context():
    rc, out, _ = run([docker_exe(), "context", "show"], timeout=8)
    return out.strip() if rc == 0 else ""


def _kind_from(name="", endpoint="", sock=""):
    blob = " ".join([name, endpoint, sock]).lower()
    if "kiri" in blob:
        return "kiri"
    if "orbstack" in blob:
        return "orbstack"
    if "colima" in blob:
        return "colima"
    if "docker-desktop" in blob or "docker" in blob:
        return "docker-desktop"
    return "docker"


def find_runtime():
    """返回可用运行时信息 dict；不可用返回 None。"""
    # 1) 当前环境（默认 context / DOCKER_HOST）
    info = _info(os.environ.copy())
    if info:
        info.update(kind=_kind_from(current_context(), os.environ.get("DOCKER_HOST", "")),
                    host=os.environ.get("DOCKER_HOST", ""), context=current_context())
        return info

    # 2) 已配置的 docker context（Kiri 安装后会创建 kiri context）
    for name, endpoint in list_contexts():
        if name == "default" and not endpoint.startswith("unix://"):
            continue
        info = _info(os.environ.copy(), timeout=12, context=name)
        if info:
            host = endpoint if endpoint.startswith("unix://") else ""
            info.update(kind=_kind_from(name, endpoint), host=host, context=name)
            return info

    # 3) 已知 unix socket 路径逐个尝试（DOCKER_HOST 注入，不改动全局配置）
    for sock in socket_candidates():
        env = os.environ.copy()
        env["DOCKER_HOST"] = "unix://" + sock
        info = _info(env, timeout=12)
        if info:
            info.update(kind=_kind_from(sock=sock), host="unix://" + sock, context="")
            return info
    return None


def apply_runtime(info):
    """把发现结果固化到当前进程环境，供 docker compose 等子进程继承。"""
    if not info:
        return
    if info.get("host"):
        os.environ["DOCKER_HOST"] = info["host"]
    elif info.get("context"):
        os.environ["DOCKER_CONTEXT"] = info["context"]
    # 清掉可能指向错误 socket 的旧变量冲突
    if info.get("host") and os.environ.get("DOCKER_CONTEXT"):
        os.environ.pop("DOCKER_CONTEXT", None)


def describe(info):
    if not info:
        return "未检测到可用的容器运行时"
    arch = native_platform(info)
    ver = info.get("version") or "未知版本"
    return f"{info.get('kind', 'docker')} {ver}（{arch}）"


# ---------------------------------------------------------------- 拉起 / 安装

def _app_exists(name):
    if IS_MAC:
        return Path(f"/Applications/{name}.app").exists()
    return False


def _docker_desktop_exe():
    if IS_WIN:
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")
        for p in (
            os.path.join(pf, "Docker", "Docker", "Docker Desktop.exe"),
            os.path.join(pf86, "Docker", "Docker", "Docker Desktop.exe"),
            os.path.join(local, "Programs", "Docker", "Docker", "Docker Desktop.exe"),
        ):
            if p and Path(p).exists():
                return p
    elif IS_MAC:
        p = "/Applications/Docker.app/Contents/MacOS/Docker Desktop"
        if Path(p).exists():
            return p
    return None


def start_runtime(log=print):
    """尝试启动已安装但未运行的容器运行时。返回是否成功发起启动。"""
    if IS_MAC:
        kiri_cli = Path.home() / ".kiri" / "bin" / "kiri"
        if kiri_cli.exists():
            log("正在启动 Kiri 容器运行时…")
            run([str(kiri_cli), "start"], timeout=40)
            time.sleep(2)
            if find_runtime():
                return True
        if _app_exists("Kiri"):
            log("正在启动 Kiri…")
            subprocess.Popen(["open", "-a", "Kiri"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        if _app_exists("Docker"):
            log("正在启动 Docker Desktop（首次启动可能需要 1–3 分钟）…")
            subprocess.Popen(["open", "-a", "Docker"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        if _app_exists("OrbStack"):
            log("正在启动 OrbStack…")
            subprocess.Popen(["open", "-a", "OrbStack"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        if shutil.which("colima"):
            log("正在启动 Colima 虚拟机…")
            rc, _, err = run(["colima", "start"], timeout=300)
            if rc != 0:
                log("Colima 启动失败：" + (err or "")[-200:])
            return True
        return False

    if IS_LINUX:
        # 先尝试免密直接启动（root / polkit）；失败则通过 elevate 走 sudo 交互授权
        rc, _, _ = run(["systemctl", "start", "docker"], timeout=40)
        if rc == 0:
            return True
        try:
            import elevate
            if elevate.run_admin(["systemctl", "start", "docker"], timeout=60) == 0:
                return True
        except Exception:  # noqa: BLE001
            pass
        rc, _, _ = run(["service", "docker", "start"], timeout=40)
        return rc == 0

    if IS_WIN:
        exe = _docker_desktop_exe()
        if exe:
            log("正在启动 Docker Desktop…")
            subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        return False
    return False


def install_kiri(log=print):
    """macOS 上未安装任何运行时时，优先用 Homebrew 安装 Kiri（用户选定的轻量方案）。"""
    if not IS_MAC:
        return False
    brew = shutil.which("brew")
    if not brew:
        for p in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew"):
            if Path(p).exists():
                brew = p
                break
    if not brew:
        log("未检测到 Homebrew，正在打开 Kiri 官方下载页，请下载 Apple Silicon 版 .dmg 安装后重新运行…")
        try:
            subprocess.Popen(["open", "https://runkiri.com/releases/"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        return False
    log("未检测到容器运行时，使用 Homebrew 安装 Kiri（轻量 Docker 替代，仅几十 MB）…")
    rc, out, err = run([brew, "install", "--cask", "libracoder/kiri/kiri"], timeout=900)
    if rc != 0:
        log("Homebrew 安装 Kiri 失败：" + ((err or out) or "")[-300:])
        return False
    kiri = Path.home() / ".kiri" / "bin" / "kiri"
    if kiri.exists():
        run([str(kiri), "setup", "--use"], timeout=60)
    subprocess.Popen(["open", "-a", "Kiri"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def ensure_runtime(log=print, timeout=DEFAULT_TIMEOUT, auto_install=True):
    """总入口：发现 → 拉起 → 等待 →（macOS 无运行时时）安装 Kiri。成功返回 info。"""
    info = find_runtime()
    if info:
        apply_runtime(info)
        return info

    started = start_runtime(log)
    if not started and auto_install and IS_MAC:
        if install_kiri(log):
            start_runtime(log)

    deadline = time.time() + timeout
    last_log = 0
    while time.time() < deadline:
        time.sleep(4)
        info = find_runtime()
        if info:
            apply_runtime(info)
            log("容器运行时已就绪：" + describe(info))
            return info
        elapsed = int(timeout - (deadline - time.time()))
        if elapsed - last_log >= 15:
            log(f"等待容器运行时启动中…（已等待 {elapsed}s / 上限 {timeout}s）")
            last_log = elapsed
    return None


# ---------------------------------------------------------------- 架构

def native_platform(info=None):
    arch = ((info or {}).get("arch") or "").lower() or platform.machine().lower()
    if arch in ("aarch64", "arm64"):
        return "linux/arm64"
    return "linux/amd64"


def image_local_arch(image):
    rc, out, _ = run([docker_exe(), "image", "inspect", image,
                      "--format", "{{.Architecture}}"], timeout=20)
    if rc == 0 and out.strip():
        a = out.strip().lower()
        return "arm64" if a in ("arm64", "aarch64") else "amd64"
    return ""


def manifest_archs(image, timeout=45):
    """查询远端镜像 manifest 支持的架构集合；失败返回 None（不代表镜像不存在）。"""
    rc, out, err = run([docker_exe(), "manifest", "inspect", image], timeout=timeout)
    if rc != 0:
        return None
    try:
        data = json.loads(out)
    except Exception:
        return None
    archs = set()
    if isinstance(data, dict):
        if "manifests" in data:
            for m in data.get("manifests") or []:
                p = m.get("platform") or {}
                a = (p.get("architecture") or "").lower()
                if a and a != "unknown":
                    archs.add(a)
        elif data.get("architecture"):
            archs.add(str(data["architecture"]).lower())
    return archs or None


def diagnose():
    print("== 容器运行时诊断 ==")
    print("平台:", sys.platform, platform.machine())
    _cli_path = shutil.which("docker")
    print("docker CLI:", _cli_path if _cli_path
          else "未安装（PATH 中未找到 docker，可由启动器自动安装/拉起）")
    print("DOCKER_HOST:", os.environ.get("DOCKER_HOST", "(未设置)"))
    print("DOCKER_CONTEXT:", os.environ.get("DOCKER_CONTEXT", "(未设置)"))
    print("已知 socket:", socket_candidates() or "(无)")
    print("contexts:")
    for n, e in list_contexts():
        print(f"  - {n}: {e}")
    info = find_runtime()
    if info:
        print("当前可用运行时:", describe(info))
        print("host/context:", info.get("host") or info.get("context"))
        print("原生平台:", native_platform(info))
    else:
        print("当前没有可用的容器运行时；可执行 ensure_runtime() 自动拉起/安装。")
    return 0 if info else 1


if __name__ == "__main__":
    sys.exit(diagnose())
