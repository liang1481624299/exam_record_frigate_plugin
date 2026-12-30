#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""exam_record_frigate_plugin 跨平台启动主程序（Windows / Linux / macOS 通用）

用法：
    python launcher.py start               自动更新/补齐环境 → 启动 Frigate 容器 + 控制台服务(8899) + 采集，并打开浏览器
    python launcher.py start --no-capture  启动 Frigate 容器 + 控制台服务，不自动启动采集
    python launcher.py stop [--all]        停止采集与控制台服务（--all 同时停 Frigate 容器）
    python launcher.py status              查看运行状态

环境变量：
    FRIGATE_IMAGE       指定 Frigate 镜像（默认自动从本机已有镜像中选择）
    FRIGATE_NO_BROWSER  设为 1 时不自动打开浏览器
    EXAM_SKIP_UPDATE    设为 1 时跳过启动自动更新检查
"""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

# Windows 便携 Python 可能不把脚本目录加入 sys.path，手动补齐以便导入 bin/ui.py
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)
import ui
import progress
import docker_runtime

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
ROOT = Path(__file__).resolve().parent          # bin/：运行必需的程序与工具
PROJECT_ROOT = ROOT.parent                      # 仓库根目录（仅保留 bin/ 与各系统启动脚本）
DATA = ROOT / "data"                            # 运行期数据统一收在 bin/data，不暴露在根目录
SERVER_PID = DATA / "server.pid"
CAPTURE_PID = DATA / "capture.pid"
MEDIAMTX_PID = DATA / "mediamtx.pid"
# 允许用 EXAM_PORT 覆盖（多实例/排障测试）；默认 8899 不变
PORT = int(os.environ.get("EXAM_PORT", "8899"))
URL = f"http://127.0.0.1:{PORT}"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0


def ensure_docker_path():
    """补上 Docker Desktop / Kiri / OrbStack / Rancher / Podman 的 CLI 安装路径。"""
    try:
        docker_runtime.ensure_path()
    except Exception:
        pass


ensure_docker_path()


def ensure_git_path():
    """把项目自带便携 Git 放到 PATH 最前面（Windows 为 bin/tools/git 的 MinGit）。"""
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


ensure_git_path()

# 本机已有镜像的优先顺序（国内源）
IMAGE_CANDIDATES = [
    "docker.cnb.cool/frigate-cn/frigate:stable",
    "ghcr.dockerproxy.net/blakeblackshear/frigate:stable",
    "ghcr.io/blakeblackshear/frigate:stable",
    "blakeblackshear/frigate:stable",
]


class _Res:
    returncode = 127
    stdout = ""
    stderr = ""


def run(cmd, timeout=60, env=None, cwd=ROOT):
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            env=env, cwd=str(cwd), creationflags=CREATE_NO_WINDOW,
        )
    except FileNotFoundError:
        r = _Res()
        r.stderr = f"找不到命令: {cmd[0]}"
        return r
    except subprocess.TimeoutExpired:
        r = _Res()
        r.stderr = f"命令超时: {' '.join(cmd)}"
        return r


def pid_alive(pid):
    try:
        pid = int(pid)
        if pid <= 0:
            return False
        if IS_WIN:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not h:
                return False
            code = ctypes.c_ulong(0)
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return code.value == 259
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def kill_pid(pid):
    try:
        pid = int(pid)
        if IS_WIN:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, creationflags=CREATE_NO_WINDOW)
            return
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        for _ in range(25):
            time.sleep(0.1)
            try:
                os.kill(pid, 0)
            except OSError:
                return
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    except Exception:
        pass


def kill_pid_file(pid_file):
    try:
        if pid_file.exists():
            pid = int(pid_file.read_text().strip())
            if pid_alive(pid):
                kill_pid(pid)
            pid_file.unlink(missing_ok=True)
    except Exception:
        pass


def wait_port(port, timeout=20, host="127.0.0.1"):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except Exception:
            time.sleep(0.3)
    return False


COMPOSE_PROJECT = "bin"


def compose_cmd():
    r = run(["docker", "compose", "version"], timeout=15)
    if r.returncode == 0:
        base = ["docker", "compose"]
    else:
        r = run(["docker-compose", "version"], timeout=15)
        if r.returncode != 0:
            return None
        base = ["docker-compose"]
    return base + ["-p", COMPOSE_PROJECT, "-f", str(ROOT / "docker-compose.yml")]


def compose_up(comp, env):
    """启动 Compose；若旧容器占用固定名 frigate，清理旧容器后重试（宿主机数据不受影响）。"""
    cmd = comp + ["up", "-d"]
    r = run(cmd, timeout=300, env=env)
    if r.returncode == 0:
        return r
    msg = ((r.stderr or "") + "\n" + (r.stdout or "")).lower()
    if "already in use" in msg or "conflict" in msg:
        ui.info("检测到旧 frigate 容器占用名称，清理旧容器后重建（不影响宿主机录制与配置数据）")
        run(["docker", "rm", "-f", "frigate"], timeout=60)
        r = run(cmd, timeout=300, env=env)
    return r


def pick_image():
    env_img = (os.environ.get("FRIGATE_IMAGE") or "").strip()
    if env_img:
        return env_img
    r = run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"], timeout=25)
    have = [x.strip() for x in (r.stdout or "").splitlines() if x.strip()]
    for c in IMAGE_CANDIDATES:
        if c in have:
            return c
    for h in have:
        if "frigate" in h.lower():
            return h
    return None


def server_python():
    if IS_WIN:
        pw = ROOT / "tools" / "python" / "pythonw.exe"
        if pw.exists():
            return str(pw)
    return sys.executable or "python3"


def pull_missing_image():
    """本机没有 Frigate 镜像时，按国内源优先自动拉取（实时进度，arm64 失败回退 amd64）。"""
    runtime = docker_runtime.find_runtime()
    native = docker_runtime.native_platform(runtime)
    for c in IMAGE_CANDIDATES:
        ui.info("本机缺少镜像，正在拉取：" + c + f"（{native}）")
        if progress.run_live(["docker", "pull", "--platform", native, c], timeout=1200) == 0:
            ui.ok("镜像拉取完成：" + c)
            return c
        if native == "linux/arm64":
            ui.warn("原生 arm64 拉取失败，尝试 amd64 镜像（Kiri/Docker 可经 Rosetta 模拟运行）…")
            if progress.run_live(["docker", "pull", "--platform", "linux/amd64", c], timeout=1200) == 0:
                ui.ok("镜像拉取完成（amd64 兼容模式）：" + c)
                return c
        ui.warn("该源拉取失败，尝试下一个镜像源…")
    return None


def ensure_runtime_config():
    """全新 clone 时运行时配置不进 git，从 .example 模板补齐 Frigate / mediamtx 配置。"""
    cfg_dir = DATA / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    for example, target in (("config.yaml.example", "config.yaml"),
                            ("mediamtx.yml.example", "mediamtx.yml")):
        dst = cfg_dir / target
        src = cfg_dir / example
        if not dst.exists() and src.exists():
            shutil.copy2(src, dst)
            ui.info("已从模板生成 " + target)


def fix_shell_line_endings():
    """macOS/Linux 上根目录 .sh/.command 若被 Windows 转成 CRLF，启动后自愈为 LF（下次运行生效）。"""
    if IS_WIN:
        return
    try:
        for p in PROJECT_ROOT.glob("*"):
            if p.is_file() and p.suffix in (".sh", ".command"):
                data = p.read_bytes()
                if b"\r\n" in data:
                    p.write_bytes(data.replace(b"\r\n", b"\n"))
                    ui.warn(f"已将 {p.name} 换行符转为 LF（修复 macOS/Linux 的 ^M 报错）")
    except Exception:
        pass


def start_server():
    DATA.mkdir(parents=True, exist_ok=True)
    kill_pid_file(SERVER_PID)
    py = server_python()
    out = open(DATA / "server.out.log", "ab")
    err = open(DATA / "server.err.log", "ab")
    kw = {"stdout": out, "stderr": err, "stdin": subprocess.DEVNULL, "cwd": str(ROOT)}
    if IS_WIN:
        kw["creationflags"] = CREATE_NO_WINDOW
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen([py, str(ROOT / "server" / "app.py")], **kw)
    out.close()
    err.close()
    return p


def api_post(path, body=None, timeout=30):
    data = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(URL + path, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _clean_update_line(line):
    line = re.sub(r"^\[[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]+\]\s*", "", (line or "").strip())
    line = re.sub(r"^\[(更新|镜像)\]\s*", "", line)
    return line.strip()


def run_auto_update():
    """启动前自动更新项目（GitHub→加速源/Gitee）、确保容器运行时可用并补齐镜像与工具。

    子进程直接继承终端输出，git 克隆/拉取、docker pull、下载工具都能看到实时进度条。
    """
    upd = ROOT / "update.py"
    if not upd.exists():
        return
    ui.step(1, 4, "检查代码更新与运行环境")
    rc = 0
    try:
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        rc = subprocess.run([sys.executable, str(upd), "--on-start"],
                            cwd=str(ROOT), timeout=1800, env=env).returncode
    except subprocess.TimeoutExpired:
        rc = 124
    except Exception as e:  # noqa: BLE001
        ui.warn("自动更新检查异常，继续启动：" + str(e)[:160])
        return
    if rc == 124:
        ui.warn("启动前检查超时（代码拉取或镜像下载较慢），继续执行后续启动步骤")

    st_path = DATA / "update_status.json"
    st = {}
    try:
        if st_path.exists():
            st = json.loads(st_path.read_text(encoding="utf-8"))
    except Exception:
        st = {}
    if not st:
        return
    git = st.get("git") or {}
    dk = st.get("docker") or {}
    im = st.get("image") or {}
    if st.get("skipped"):
        ui.keyval("代码更新", st["skipped"])
    elif git:
        ui.keyval("代码更新", git.get("message") or ("完成" if git.get("ok") else "未更新"))
    if dk:
        ui.keyval("容器运行时", dk.get("message") or ("可用" if dk.get("ok") else "不可用"))
    if im:
        ui.keyval("Frigate 镜像", im.get("message") or ("可用" if im.get("ok") else "不可用"))
    tools = st.get("tools") or []
    missing_tools = [t.get("name") for t in tools if not t.get("ok")]
    if missing_tools:
        ui.keyval("待补齐工具", "、".join(missing_tools) + "（采集/视频功能可能受影响）")
    if st.get("restart_required"):
        ui.warn("代码已更新，本次启动后生效；如页面未刷新，请关闭窗口重新双击启动脚本")
    for msg in st.get("errors") or []:
        if msg and msg not in (git.get("message"), dk.get("message"), im.get("message")):
            ui.warn(msg)


def spawn_image_refresh():
    """启动后在后台刷新 Frigate 镜像，不阻塞考场机进入考试界面。"""
    upd = ROOT / "update.py"
    if not upd.exists():
        return
    try:
        kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "stdin": subprocess.DEVNULL,
              "cwd": str(ROOT)}
        if IS_WIN:
            kw["creationflags"] = CREATE_NO_WINDOW
        else:
            kw["start_new_session"] = True
        subprocess.Popen([sys.executable, str(upd), "--image-refresh"], **kw)
    except Exception:
        pass


def sync_frigate_admin_password():
    """首次创建 Frigate 数据库时，把随机生成的管理员密码同步为控制台设置中的密码。"""
    import http.cookiejar
    import ssl

    pwd = "admin12345678"
    settings_path = DATA / "settings.json"
    try:
        if settings_path.exists():
            st = json.loads(settings_path.read_text(encoding="utf-8"))
            pwd = str((st.get("frigate") or {}).get("password") or pwd)
    except Exception:
        pass
    if len(pwd) < 12:
        return

    deadline = time.time() + 90
    gen_pw = None
    while time.time() < deadline:
        r = run(["docker", "logs", "frigate"], timeout=15)
        text = (r.stdout or "") + "\n" + (r.stderr or "")
        found = re.findall(r"Password:\s*([0-9a-f]{32})", text)
        if found:
            gen_pw = found[-1]
            break
        time.sleep(2)
    if not gen_pw:
        return

    ctx = ssl._create_unverified_context()
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ctx),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )
    base = "https://localhost:8971"
    logged_in = False
    while time.time() < deadline:
        try:
            req = urllib.request.Request(
                base + "/api/login",
                data=json.dumps({"user": "admin", "password": gen_pw}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req, timeout=5) as resp:
                if resp.status == 200:
                    logged_in = True
                    break
        except Exception:
            time.sleep(2)
    if not logged_in:
        return

    try:
        req = urllib.request.Request(
            base + "/api/users/admin/password",
            data=json.dumps({"password": pwd}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with opener.open(req, timeout=10) as resp:
            if resp.status == 200:
                ui.ok("已初始化 Frigate 管理员密码")
    except Exception as e:
        ui.warn("初始化 Frigate 管理员密码失败：" + str(e)[:120])


def cmd_start(args):
    ui.banner("考试录像控制台", "跨平台启动器 · exam_record_frigate_plugin")
    if os.environ.get("EXAM_SKIP_UPDATE") not in ("1", "true", "True"):
        try:
            run_auto_update()
        except Exception as e:
            ui.warn("自动更新检查异常，继续启动：" + str(e)[:160])
    else:
        ui.step(1, 4, "跳过代码更新检查（EXAM_SKIP_UPDATE=1）")
        try:
            import tools_bootstrap
            tools_bootstrap.ensure_all(log=ui.info, names=["git", "ffmpeg", "ffprobe", "mediamtx"])
        except Exception as e:  # noqa: BLE001
            ui.warn("工具检查异常：" + str(e)[:120])

    # 控制台服务先启动：即使 Docker/Frigate 未就绪，也能打开页面做摄像头识别、
    # 设备设置与试录自检，避免考场机因容器问题完全无法操作。
    ui.step(2, 4, "启动控制台服务")
    start_server()
    if not wait_port(PORT, 25):
        ui.error(f"控制台服务未能在 {PORT} 端口启动")
        ui.info("请查看日志：bin/data/server.err.log")
        return 1
    ui.ok("控制台服务已就绪")
    if os.environ.get("FRIGATE_NO_BROWSER") not in ("1", "true", "True"):
        if open_browser(URL):
            ui.info("已打开控制台页面；若浏览器没有弹出，请手动访问 " + URL)
        else:
            ui.info("未能自动打开浏览器，请手动访问 " + URL)

    skip_docker = ("--no-docker" in args) or os.environ.get("EXAM_SKIP_DOCKER") in ("1", "true", "True")
    docker_ok = False
    ui.step(3, 4, "检查容器运行时并启动 Frigate 容器")
    if skip_docker:
        ui.keyval("容器", "已按 --no-docker / EXAM_SKIP_DOCKER=1 跳过，仅使用控制台与摄像头诊断")
    else:
        runtime = docker_runtime.ensure_runtime(log=ui.info, timeout=240, auto_install=True)
        if not runtime:
            ui.warn("无法连接容器运行时（Docker Desktop / Kiri / OrbStack / Colima / Rancher）")
            if IS_MAC:
                ui.info("未检测到已有运行时且自动安装未完成，请确认已安装官方 Docker Desktop 后重试")
            elif IS_WIN:
                ui.info("请启动 Docker Desktop（首次使用需等待 WSL2 与 Docker 初始化）后重试")
            else:
                ui.info("请启动 docker 服务：sudo systemctl start docker，并确认当前用户在 docker 组")
            ui.warn("控制台仍可用于摄像头识别、设备设置与试录自检；Frigate 录像/导出需容器恢复后重启本脚本。")
        else:
            ui.ok("容器运行时就绪：" + docker_runtime.describe(runtime))
            comp = compose_cmd()
            if not comp:
                ui.warn("未找到 docker compose（或 docker-compose），Frigate 容器未启动")
            else:
                img = pick_image()
                if not img:
                    img = pull_missing_image()
                if not img:
                    ui.warn("本机没有可用的 Frigate 镜像，自动拉取也失败")
                    ui.info("请检查网络后重试，或手动执行 docker pull docker.cnb.cool/frigate-cn/frigate:stable")
                else:
                    ui.keyval("使用镜像", img)
                    ensure_runtime_config()
                    env = os.environ.copy()
                    env["FRIGATE_IMAGE"] = img
                    # 让 compose 容器平台与本地镜像架构一致：Apple Silicon 原生 arm64，amd64 镜像走 Rosetta
                    img_arch = docker_runtime.image_local_arch(img)
                    if not img_arch:
                        img_arch = "arm64" if docker_runtime.native_platform(runtime).endswith("arm64") else "amd64"
                    env["DOCKER_DEFAULT_PLATFORM"] = "linux/" + img_arch
                    ui.keyval("容器平台", env["DOCKER_DEFAULT_PLATFORM"])
                    fresh_frigate_db = not (ROOT / "data" / "config" / "frigate.db").exists()
                    r = compose_up(comp, env)
                    if r.returncode != 0:
                        ui.warn("Frigate 容器启动失败")
                        ui.info((r.stderr or r.stdout or "").strip()[-600:])
                    else:
                        docker_ok = True
                        ui.ok("Frigate 容器已启动")
                        if fresh_frigate_db:
                            sync_frigate_admin_password()

    ui.step(4, 4, "启动摄像头采集")
    if not docker_ok:
        ui.keyval("采集", "Frigate 未就绪，已跳过自动采集；可在页面「设备设置」识别摄像头，容器恢复后重启脚本即可录像")
    elif "--no-capture" in args:
        ui.keyval("采集", "已跳过（--no-capture）")
    else:
        try:
            res = api_post("/api/capture/start")
            ui.keyval("采集", res.get("message") or res)
        except Exception as e:
            ui.warn("启动采集失败：" + str(e))

    if os.environ.get("EXAM_SKIP_UPDATE") not in ("1", "true", "True"):
        spawn_image_refresh()
    ui.finish(f"控制台地址：{URL}")
    if not docker_ok and not skip_docker:
        # 降级时保留终端窗口，让信息员能看到容器未就绪的提示（双击 .command 时尤其需要）
        try:
            input("控制台已在浏览器打开。按回车键关闭本窗口（后台服务继续运行）...")
        except Exception:
            pass
    return 0


def open_browser(url):
    """在桌面环境下打开默认浏览器，避免终端结束后子进程被一起关闭。"""
    if IS_WIN:
        try:
            os.startfile(url)  # type: ignore[attr-defined]
            return True
        except Exception:
            pass
    elif IS_MAC:
        try:
            if run(["open", url], timeout=10).returncode == 0:
                return True
        except Exception:
            pass
    else:
        for cmd in (["xdg-open", url], ["gio", "open", url]):
            try:
                subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
                return True
            except FileNotFoundError:
                continue
            except Exception:
                continue
    try:
        return bool(webbrowser.open(url, new=2))
    except Exception:
        return False


def cmd_stop(args):
    ui.banner("考试录像控制台", "正在停止服务")
    try:
        api_post("/api/capture/stop", timeout=3)
    except Exception:
        pass
    kill_pid_file(CAPTURE_PID)
    kill_pid_file(MEDIAMTX_PID)
    kill_pid_file(SERVER_PID)
    ui.ok("已停止采集与控制台服务")
    if "--all" in args:
        comp = compose_cmd()
        if comp:
            run(comp + ["down"], timeout=180)
            # 兼容旧版本或旧项目名遗留的 frigate 容器
            r = run(["docker", "ps", "-q", "-f", "name=^/frigate$"], timeout=15)
            if (r.stdout or "").strip():
                run(["docker", "rm", "-f", "frigate"], timeout=60)
            ui.ok("已停止 Frigate 容器")
    return 0


def cmd_status(args):
    ui.banner("考试录像控制台", "运行状态")
    r = run(["docker", "ps", "--filter", "name=frigate", "--format", "{{.Names}}\t{{.Status}}"], timeout=15)
    ui.keyval("Frigate 容器", (r.stdout or "").strip().replace("\n", " | ") or "未运行")
    try:
        with urllib.request.urlopen(URL + "/api/overview", timeout=5) as resp:
            info = json.loads(resp.read().decode("utf-8", "replace"))
        cap = info.get("capture", {})
        fr = info.get("frigate", {})
        ui.keyval("控制台服务", "运行中 (8899)")
        ui.keyval("采集", "运行中 pid=%s" % cap.get("pid") if cap.get("running") else "未运行")
        ui.keyval("Frigate", ("正常，版本 " + str(fr.get("version"))) if fr.get("ok") else ("未连接 " + str(fr.get("error", ""))))
    except Exception:
        ui.keyval("控制台服务", "未运行")
    return 0


def main(argv):
    cmd = (argv[1] if len(argv) > 1 else "start").lower()
    args = argv[2:]
    os.chdir(str(ROOT))
    fix_shell_line_endings()
    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if cmd in ("start", "up"):
        return cmd_start(args)
    if cmd in ("stop", "down"):
        return cmd_stop(args)
    if cmd == "restart":
        cmd_stop([])
        time.sleep(1)
        return cmd_start(args)
    if cmd == "status":
        return cmd_status(args)
    if cmd in ("doctor", "preflight", "check"):
        return subprocess.call([sys.executable, str(ROOT / "preflight.py")])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))