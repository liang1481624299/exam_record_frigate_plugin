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
import urllib.request
from pathlib import Path

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0

try:
    import log_paths
except Exception:  # noqa: BLE001
    log_paths = None

# 首次启动/安装后等待容器运行时就绪的最长秒数（Docker Desktop 首次初始化较慢）
DEFAULT_TIMEOUT = 240


def ensure_path():
    extra = []
    if IS_MAC:
        extra = [
            os.path.expanduser("~/.kiri/bin"),
            "/Applications/Kiri.app/Contents/MacOS",
            "/Applications/Kiri.app/Contents/Resources/bin",
            "/Applications/Docker.app/Contents/Resources/bin",
            "/Applications/OrbStack.app/Contents/MacOS",
            "/Applications/OrbStack.app/Contents/Resources/bin",
            "/Applications/Rancher Desktop.app/Contents/Resources/resources/darwin/bin",
            "/Applications/Podman Desktop.app/Contents/Resources/bin",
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
            os.path.join(local, "Programs", "Docker", "Docker", "resources", "bin"),
            os.path.join(local, "Programs", "Rancher Desktop", "resources", "resources", "win32", "bin"),
            os.path.join(pf, "Rancher Desktop", "resources", "resources", "win32", "bin"),
            os.path.join(local, "Programs", "Podman", "bin"),
            os.path.expanduser(r"~\.kiri\bin"),
        ]
    else:
        extra = ["/usr/bin", "/usr/local/bin", "/snap/bin", os.path.expanduser("~/.docker/bin"),
                 os.path.expanduser("~/.rd/bin")]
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
            str(home / ".rd/docker.sock"),
            str(home / ".docker/desktop/docker.sock"),
        ]
    elif IS_LINUX:
        cands += [
            "/var/run/docker.sock",
            str(home / ".docker/run/docker.sock"),
            str(home / ".docker/desktop/docker.sock"),
            str(home / ".rd/docker.sock"),
            str(home / ".podman/podman.sock"),
            "/run/podman/podman.sock",
            os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/run/user/%s" % os.getuid()),
                         "podman/podman.sock"),
        ]
    colima = home / ".colima"
    if colima.is_dir():
        cands += [str(p / "docker.sock") for p in sorted(colima.glob("*/docker.sock"))]
    # Lima / Colima 新版 socket 位于 ~/.lima/<name>/sock/docker.sock
    lima = home / ".lima"
    if lima.is_dir():
        cands += [str(p) for p in sorted(lima.glob("*/sock/docker.sock"))]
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
    if "colima" in blob or "lima" in blob:
        return "colima"
    if "rancher" in blob or "/.rd/" in blob:
        return "rancher"
    if "podman" in blob:
        return "podman"
    if "docker-desktop" in blob or "/.docker/" in blob or "docker_engine" in blob:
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
        for p in (
            "/Applications/Docker.app/Contents/MacOS/Docker Desktop",
            "/Applications/Kiri.app/Contents/MacOS/Kiri",
            "/Applications/OrbStack.app/Contents/MacOS/OrbStack",
            "/Applications/Rancher Desktop.app/Contents/MacOS/Rancher Desktop",
            "/Applications/Podman Desktop.app/Contents/MacOS/Podman Desktop",
        ):
            if Path(p).exists():
                return p
    return None


def start_runtime(log=print):
    """尝试启动已安装但未运行的容器运行时（Kiri / Docker Desktop / OrbStack / Rancher / Podman / Colima）。"""
    if IS_MAC:
        kiri_cli = Path.home() / ".kiri" / "bin" / "kiri"
        if kiri_cli.exists():
            log("正在启动 Kiri 容器运行时…")
            run([str(kiri_cli), "start"], timeout=40)
            time.sleep(2)
            if find_runtime():
                return True
        for app in ("Kiri", "Docker", "OrbStack", "Rancher Desktop", "Podman Desktop"):
            if _app_exists(app):
                label = "Docker Desktop（首次启动可能需要 1–3 分钟）" if app == "Docker" else app
                log(f"正在启动 {label}…")
                try:
                    subprocess.Popen(["open", "-a", app],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except Exception:
                    continue
                return True
        if shutil.which("colima"):
            log("正在启动 Colima 虚拟机…")
            rc, _, err = run(["colima", "start"], timeout=300)
            if rc != 0:
                log("Colima 启动失败：" + (err or "")[-200:])
            return rc == 0
        return False

    if IS_LINUX:
        # 先尝试免密直接启动（root / systemd / service）；失败则通过 elevate 走 sudo 授权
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
        if rc == 0:
            return True
        # 容器/无 systemd 环境兜底：直接后台启动 dockerd（先默认，失败再用无桥接/VFS 兼容参数）
        dockerd = shutil.which("dockerd") or ("/usr/bin/dockerd" if Path("/usr/bin/dockerd").exists() else None)
        if dockerd:
            if log_paths is not None:
                log_path = log_paths.get_path("docker", "dockerd.log")
            else:
                log_path = Path.home() / ".exam_dockerd.log"
            base_cmd = [dockerd]
            if os.geteuid() != 0:
                sudo = shutil.which("sudo")
                if sudo:
                    check = subprocess.run([sudo, "-n", "true"], capture_output=True, timeout=5)
                    if check.returncode == 0:
                        base_cmd = [sudo, "-n", dockerd]
                    else:
                        try:
                            import elevate
                            # 非免密场景直接交给后续等待/提权提示，不在此处阻塞
                            pass
                        except Exception:
                            pass

            def try_launch(extra_args, label):
                cmd = base_cmd + list(extra_args)
                log(f"未检测到 systemd，尝试直接后台启动 dockerd（{label}）…")
                try:
                    with open(log_path, "ab") as fp:
                        subprocess.Popen(cmd, stdout=fp, stderr=fp, stdin=subprocess.DEVNULL,
                                         start_new_session=True)
                except Exception as e:  # noqa: BLE001
                    log("直接启动 dockerd 失败：" + str(e)[:160])
                    return False
                for _ in range(6):
                    time.sleep(1)
                    if find_runtime():
                        return True
                    if Path("/var/run/docker.sock").exists() and _grant_docker_socket_access(log):
                        return True
                return False

            if try_launch([], "默认"):
                return True
            # 无特权容器里默认 bridge/iptables 会被内核拒绝：关闭桥接与 iptables。
            # 存储驱动优先 fuse-overlayfs（支持 /dev/fuse 且系统已装时），否则退回 vfs；
            # vfs 会按层展开整份镜像，解压与容器启动都很慢。
            base_compat = ["--bridge=none", "--iptables=false", "--ip6tables=false",
                           "--feature", "containerd-snapshotter=false"]
            home_free = shutil.disk_usage(str(Path.home())).free
            var_free = shutil.disk_usage("/var/lib").free
            use_home = home_free > var_free + 512 * 1024 * 1024
            has_fuse = bool(shutil.which("fuse-overlayfs")) and Path("/dev/fuse").exists()
            attempts = []
            if has_fuse:
                attempts.append(("fuse-overlayfs", Path.home() / ".exam_docker_overlay",
                                 "容器兼容模式：no-bridge + fuse-overlayfs"))
            attempts.append(("vfs", Path.home() / ".exam_docker_data",
                             "容器兼容模式：no-bridge + vfs"))
            for driver, home_root, label in attempts:
                compat_args = ["--storage-driver=" + driver] + list(base_compat)
                try:
                    if use_home:
                        mkdir_cmd = (base_cmd[:-1] if base_cmd and base_cmd[-1] == dockerd else []) + \
                                    ["mkdir", "-p", str(home_root)]
                        subprocess.run(mkdir_cmd, capture_output=True, timeout=10)
                        compat_args = ["--data-root", str(home_root)] + compat_args
                        log(f"使用 Docker 数据目录：{home_root}")
                except Exception:
                    pass
                if try_launch(compat_args, label):
                    return True
            log("请查看日志：" + str(log_path))
        return False

    if IS_WIN:
        exe = _docker_desktop_exe()
        if exe and "Docker Desktop.exe" in exe:
            log("正在启动 Docker Desktop…")
            subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        # 其他兼容运行时（Rancher Desktop / Podman Desktop / Kiri）
        local = os.environ.get("LOCALAPPDATA", "")
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        for p in (
            os.path.join(local, "Programs", "Rancher Desktop", "Rancher Desktop.exe"),
            os.path.join(local, "Programs", "Kiri", "Kiri.exe"),
            os.path.join(pf, "Rancher Desktop", "Rancher Desktop.exe"),
        ):
            if p and Path(p).exists():
                log("正在启动 " + Path(p).stem + "…")
                subprocess.Popen([p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
        return False
    return False


def _docker_desktop_url():
    if IS_WIN:
        return "https://desktop.docker.com/win/main/amd64/Docker%20Desktop%20Installer.exe"
    if IS_MAC:
        m = platform.machine().lower()
        arch = "arm64" if m in ("arm64", "aarch64") else "amd64"
        return f"https://desktop.docker.com/mac/main/{arch}/Docker.dmg"
    return ""


def _install_docker_desktop_mac(log=print):
    """macOS 无任何可用容器运行时：下载并安装官方 Docker Desktop。"""
    url = _docker_desktop_url()
    dmg = Path.home() / "Downloads" / "Docker.dmg"
    try:
        import progress
        log("未检测到任何容器运行时，正在从 Docker 官方下载 Docker Desktop（约 500 MB）…")
        progress.download(url, dmg, label="Docker Desktop (官方)", timeout=60)
        mount = Path("/tmp/exam_docker_dmg")
        run(["hdiutil", "detach", str(mount), "-quiet"], timeout=20)
        mount.mkdir(parents=True, exist_ok=True)
        rc, _, err = run(["hdiutil", "attach", "-nobrowse", "-mountpoint", str(mount), str(dmg)], timeout=120)
        if rc != 0:
            log("挂载 Docker.dmg 失败：" + (err or "")[-200:])
            return False
        src = mount / "Docker.app"
        dest = Path("/Applications/Docker.app")
        try:
            if dest.exists():
                shutil.rmtree(dest, ignore_errors=True)
            subprocess.run(["ditto", str(src), str(dest)], check=True, capture_output=True)
        except Exception:
            try:
                import elevate
                elevate.run_admin(["ditto", str(src), str(dest)], timeout=300)
            except Exception as e:  # noqa: BLE001
                log("复制 Docker.app 到 /Applications 失败：" + str(e)[:160])
                log("已打开 Docker.dmg，请把 Docker 拖入 Applications 后重新运行启动脚本。")
                subprocess.Popen(["open", str(dmg)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                run(["hdiutil", "detach", str(mount), "-quiet"], timeout=20)
                return False
        finally:
            run(["hdiutil", "detach", str(mount), "-quiet"], timeout=20)
        subprocess.Popen(["open", "-a", "Docker"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception as e:  # noqa: BLE001
        log("下载/安装 Docker Desktop 失败：" + str(e)[:200])
        log("请手动从 https://www.docker.com/products/docker-desktop/ 安装后重试。")
        return False


def _install_docker_desktop_win(log=print):
    winget = shutil.which("winget")
    if winget:
        log("未检测到容器运行时，正在通过 winget 安装官方 Docker Desktop…")
        rc = subprocess.run([winget, "install", "--id", "Docker.DockerDesktop", "-e",
                             "--silent", "--accept-package-agreements",
                             "--accept-source-agreements"], timeout=1800).returncode
        if rc == 0:
            subprocess.Popen([_docker_desktop_exe() or "Docker Desktop.exe"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    exe = Path(os.environ.get("TEMP", str(Path.home()))) / "DockerDesktopInstaller.exe"
    try:
        import progress
        log("正在从 Docker 官方下载 Docker Desktop 安装包（约 500 MB）…")
        progress.download(_docker_desktop_url(), exe, label="Docker Desktop (官方)", timeout=60)
        args = [str(exe), "install", "--quiet", "--accept-license"]
        try:
            import elevate
            rc = elevate.run_admin(args, timeout=1800)
        except Exception:
            rc = subprocess.run(args, timeout=1800).returncode
        if rc == 0:
            subprocess.Popen([_docker_desktop_exe() or "Docker Desktop.exe"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    except Exception as e:  # noqa: BLE001
        log("安装 Docker Desktop 失败：" + str(e)[:200])
    log("请手动安装 Docker Desktop：https://www.docker.com/products/docker-desktop/")
    return False


def _ubuntu_codename():
    """读取 /etc/os-release，返回 (代号, 临时 apt 源文件, 空 sourceparts 目录)；非 Ubuntu 返回 None。"""
    try:
        kv = {}
        for line in Path("/etc/os-release").read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                kv[k.strip()] = v.strip().strip('"').strip("'")
        if kv.get("ID", "").lower() != "ubuntu":
            return None
        codename = kv.get("VERSION_CODENAME") or kv.get("UBUNTU_CODENAME") or ""
        if not codename:
            return None
    except Exception:
        return None
    return codename


def _apt_probe(url, timeout=4):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "exam-record-launcher/2.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read(128)
            return 200 <= getattr(resp, "status", 200) < 400
    except Exception:
        return False


def _install_docker_engine_linux(log=print):
    """Linux 服务器无运行时：通过系统包管理器安装 Docker Engine / Compose 插件。"""
    log("未检测到容器运行时，正在安装 Docker Engine（Linux 服务器标准方案）…")
    try:
        import tools_bootstrap
        if shutil.which("apt-get"):
            if not tools_bootstrap.apt_install_with_fallback(["docker.io"], log):
                return False
            # Compose v2 插件（不同发行版包名不同，失败不致命，启动器也会兼容 docker-compose）
            tools_bootstrap.apt_install_with_fallback(["docker-compose-v2"], log)
            # 无特权容器里改用 fuse-overlayfs 存储驱动（失败不致命，会自动退回 vfs）
            tools_bootstrap.apt_install_with_fallback(["fuse-overlayfs"], log)
            return True
        if shutil.which("dnf"):
            return tools_bootstrap._admin_live(["dnf", "install", "-y", "docker", "docker-compose"], log) == 0
        if shutil.which("pacman"):
            return tools_bootstrap._admin_live(["pacman", "-S", "--noconfirm", "docker", "docker-compose"], log) == 0
        if shutil.which("apk"):
            return tools_bootstrap._admin_live(["apk", "add", "docker", "docker-cli-compose"], log) == 0
    except Exception as e:  # noqa: BLE001
        log("安装 Docker Engine 失败：" + str(e)[:200])
    return False


def install_docker_desktop(log=print):
    """没有任何可用运行时时：Mac/Windows 默认下载官方 Docker Desktop；Linux 安装 Docker Engine。"""
    if IS_MAC:
        return _install_docker_desktop_mac(log)
    if IS_WIN:
        return _install_docker_desktop_win(log)
    if IS_LINUX:
        return _install_docker_engine_linux(log)
    return False


def _grant_docker_socket_access(log=print):
    """Linux 下 Docker 由 root 启动时，让当前用户立即能访问 /var/run/docker.sock。"""
    if not IS_LINUX or os.geteuid() == 0:
        return False
    sock = Path("/var/run/docker.sock")
    if not sock.exists():
        return False
    if os.access(str(sock), os.R_OK | os.W_OK) and find_runtime():
        return True
    sudo = shutil.which("sudo")
    if not sudo:
        return False
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    try:
        check = subprocess.run([sudo, "-n", "true"], capture_output=True, timeout=5)
        if check.returncode != 0:
            return False
        if user:
            subprocess.run([sudo, "-n", "usermod", "-aG", "docker", user],
                           capture_output=True, timeout=15)
        # 当前会话尚未重新登录、拿不到新附加组；把 socket 所有者设为当前用户并保留 docker 组读写
        subprocess.run([sudo, "-n", "chown", f"{user}:docker", str(sock)],
                       capture_output=True, timeout=10)
        subprocess.run([sudo, "-n", "chmod", "660", str(sock)],
                       capture_output=True, timeout=10)
        time.sleep(0.3)
        ok = find_runtime() is not None
        if ok:
            log("已授予当前用户 Docker socket 访问权限（并加入 docker 组，重新登录后持续生效）")
        return ok
    except Exception:
        return False


def ensure_runtime(log=print, timeout=DEFAULT_TIMEOUT, auto_install=True):
    """总入口：发现 → 拉起已安装运行时 → 等待 → 都没有时安装官方 Docker Desktop / Engine。成功返回 info。"""
    ensure_path()
    info = find_runtime()
    if not info and IS_LINUX:
        # 守护进程可能已在运行，只是当前用户没有 socket 权限
        if _grant_docker_socket_access(log):
            info = find_runtime()
    if info:
        apply_runtime(info)
        return info

    started = start_runtime(log)
    if not started and auto_install:
        if install_docker_desktop(log):
            # 安装后刷新 PATH 与 CLI，并尝试拉起（部分安装器会自动启动）
            ensure_path()
            start_runtime(log)

    deadline = time.time() + timeout
    last_log = 0
    while time.time() < deadline:
        time.sleep(4)
        ensure_path()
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
