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
    EXAM_CAPTURE_RETRIES  采集启动失败时启动脚本自动重试次数（默认 6）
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
import log_paths

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
ROOT = Path(__file__).resolve().parent          # bin/：运行必需的程序与工具
PROJECT_ROOT = ROOT.parent                      # 仓库根目录（仅保留 bin/ 与各系统启动脚本）
DATA = ROOT / "data"                            # 运行期数据统一收在 bin/data，不暴露在根目录
SERVER_PID = DATA / "server.pid"
CAPTURE_PID = DATA / "capture.pid"
MEDIAMTX_PID = DATA / "mediamtx.pid"
WATCHDOG_PID = DATA / "watchdog.pid"
FRIGATE_LOG_PID = DATA / "frigate_log.pid"
SESSION_FILE = DATA / "run_session.json"
LAUNCHER_LOG = log_paths.get_path("startup", "launcher.log")
SERVER_OUT_LOG = log_paths.get_path("python", "server.out.log")
SERVER_ERR_LOG = log_paths.get_path("python", "server.err.log")
# 允许用 EXAM_PORT 覆盖（多实例/排障测试）；默认 8899 不变
PORT = int(os.environ.get("EXAM_PORT", "8899"))
URL = f"http://127.0.0.1:{PORT}"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0


class _Tee:
    """同时写控制台和 launcher.log，保证每次运行的控制台输出也能随日志上报。"""

    def __init__(self, stream, fp):
        self._stream = stream
        self._fp = fp

    def write(self, data):
        if data is None:
            return 0
        text = data if isinstance(data, str) else str(data)
        try:
            self._stream.write(text)
        except Exception:
            pass
        try:
            self._fp.write(text)
            self._fp.flush()
        except Exception:
            pass
        return len(text)

    def flush(self):
        for obj in (self._stream, self._fp):
            try:
                obj.flush()
            except Exception:
                pass

    def isatty(self):
        try:
            return self._stream.isatty()
        except Exception:
            return False

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _init_launcher_log():
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        log_paths.migrate_legacy_logs()
        LAUNCHER_LOG.parent.mkdir(parents=True, exist_ok=True)
        fp = open(LAUNCHER_LOG, "w", encoding="utf-8", errors="replace")
        fp.write(f"=== launcher start {time.strftime('%Y-%m-%d %H:%M:%S')} | port={PORT} ===\n")
        fp.flush()
        sys.stdout = _Tee(sys.stdout, fp)
        sys.stderr = _Tee(sys.stderr, fp)
    except Exception:
        pass


def _auto_report_enabled():
    return os.environ.get("EXAM_AUTO_REPORT", "1").lower() not in ("0", "false", "no")


def trigger_log_report(reason, open_browser=False, wait=False):
    """调用 log_report.py 自动提交本次运行日志；有 token 时直接创建 GitHub Issue。"""
    if not _auto_report_enabled():
        return False
    reporter = ROOT / "log_report.py"
    if not reporter.exists():
        return False
    cmd = [sys.executable, str(reporter), "--auto", "--reason", reason]
    if open_browser:
        cmd.append("--open")
    try:
        if wait:
            return subprocess.run(cmd, cwd=str(ROOT), timeout=120).returncode == 0
        kw = {"cwd": str(ROOT), "stdin": subprocess.DEVNULL}
        if IS_WIN:
            kw["creationflags"] = CREATE_NO_WINDOW
        subprocess.Popen(cmd, **kw)
        return True
    except Exception as e:  # noqa: BLE001
        try:
            ui.warn("自动日志上报启动失败：" + str(e)[:120])
        except Exception:
            pass
        return False


def write_run_session(state="running", degraded_msg=""):
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        started_at = time.time()
        started_at_text = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            if SESSION_FILE.exists():
                old = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
                started_at = old.get("started_at", started_at)
                started_at_text = old.get("started_at_text", started_at_text)
        except Exception:
            pass
        info = {
            "started_at": started_at,
            "started_at_text": started_at_text,
            "updated_at": time.time(),
            "port": PORT,
            "state": state,
            "degraded": degraded_msg,
        }
        SESSION_FILE.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def spawn_watchdog():
    script = ROOT / "run_watchdog.py"
    if not script.exists():
        return
    try:
        kill_pid_file(WATCHDOG_PID)
        env = os.environ.copy()
        env["EXAM_PORT"] = str(PORT)
        kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
              "stdin": subprocess.DEVNULL, "cwd": str(ROOT), "env": env}
        if IS_WIN:
            kw["creationflags"] = CREATE_NO_WINDOW
        else:
            kw["start_new_session"] = True
        subprocess.Popen([sys.executable, str(script), "--port", str(PORT)], **kw)
    except Exception as e:  # noqa: BLE001
        try:
            ui.warn("看门狗启动失败：" + str(e)[:120])
        except Exception:
            pass


def spawn_frigate_log():
    script = ROOT / "run_frigate_log.py"
    if not script.exists():
        return
    try:
        kill_pid_file(FRIGATE_LOG_PID)
        log_paths.ensure_log_dirs()
        kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
              "stdin": subprocess.DEVNULL, "cwd": str(ROOT)}
        if IS_WIN:
            kw["creationflags"] = CREATE_NO_WINDOW
        else:
            kw["start_new_session"] = True
        subprocess.Popen([sys.executable, str(script)], **kw)
    except Exception as e:  # noqa: BLE001
        try:
            ui.warn("Frigate 日志采集启动失败：" + str(e)[:120])
        except Exception:
            pass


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


def compose_cmd(hostnet=False):
    r = run(["docker", "compose", "version"], timeout=15)
    if r.returncode == 0:
        base = ["docker", "compose"]
    else:
        r = run(["docker-compose", "version"], timeout=15)
        if r.returncode != 0:
            return None
        base = ["docker-compose"]
    cmd = base + ["-p", COMPOSE_PROJECT, "-f", str(ROOT / "docker-compose.yml")]
    if hostnet:
        override = ROOT / "docker-compose.hostnet.yml"
        if override.exists():
            cmd += ["-f", str(override)]
    return cmd


def detect_host_gateway_ipv4(img, env):
    """解析 host-gateway 的 IPv4 地址。Docker Desktop 会同时给 host.docker.internal 注入 IPv6，
    Frigate 内置 FFmpeg 会优先尝试不可达的 IPv6 而报 Network is unreachable；把 IPv4 显式写进
    compose 的 extra_hosts 可保证 Windows/macOS/Linux 都由 IPv4 连到宿主机 MediaMTX。"""
    try:
        r = run(["docker", "run", "--rm", "--network", "bridge",
                 "--add-host", "host.docker.internal:host-gateway",
                 "--entrypoint", "/bin/sh", img, "-c",
                 "getent ahostsv4 host.docker.internal 2>/dev/null | awk 'NR==1{print $1}'"],
                timeout=30, env=env)
        for line in (r.stdout or "").splitlines():
            ip = line.strip()
            if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", ip):
                return ip
    except Exception:
        pass
    return ""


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
    if IS_MAC:
        # macOS 上 Frigate 重启极慢：固定连续保留配置，由控制台在考试开始/结束时用运行时接口开关录像
        cfg = cfg_dir / "config.yaml"
        try:
            if cfg.exists():
                txt = cfg.read_text(encoding="utf-8")
                new_txt = re.sub(r"(?m)^(\s{2}continuous:\s*\n\s{4}days:\s*)0\s*$", r"\g<1>3", txt)
                if new_txt != txt:
                    cfg.write_text(new_txt, encoding="utf-8")
        except Exception:
            pass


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
    log_paths.ensure_log_dirs()
    kill_pid_file(SERVER_PID)
    py = server_python()
    out = open(SERVER_OUT_LOG, "ab")
    err = open(SERVER_ERR_LOG, "ab")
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


def _required_tools_bad():
    """返回未就绪的启动硬依赖列表；FFmpeg/FFprobe/MediaMTX 缺一不可。"""
    try:
        import tools_bootstrap
        rows = tools_bootstrap.check_all()
    except Exception as e:  # noqa: BLE001
        return ["工具检查异常：" + str(e)[:120]]
    by_name = {r.get("name"): r for r in rows}
    bad = []
    for name in ("ffmpeg", "ffprobe", "mediamtx"):
        row = by_name.get(name) or {}
        if not row.get("ok") or not row.get("version"):
            detail = "未找到" if not row.get("ok") else "无法运行"
            bad.append(f"{name}（{detail}）")
    return bad


def _tool_log(msg):
    """把 tools_bootstrap 的原始标签日志映射成统一的终端状态行。"""
    text = str(msg or "").strip()
    for tag, fn in (("[工具] ", ui.info), ("[警告] ", ui.warn), ("[错误] ", ui.error),
                    ("[完成] ", ui.ok)):
        if text.startswith(tag):
            fn(text[len(tag):])
            return
    if text:
        ui.note(text)


def ensure_required_tools(retry=True):
    """启动硬门禁：必需工具未就绪时不允许继续启动。retry=False 时仅校验（更新步骤已尝试补齐）。"""
    if retry:
        try:
            import tools_bootstrap
            tools_bootstrap.ensure_all(log=_tool_log, names=["ffmpeg", "ffprobe", "mediamtx"])
        except Exception as e:  # noqa: BLE001
            ui.warn("必需工具检查异常：" + str(e)[:160])
    bad = _required_tools_bad()
    if bad:
        ui.error("启动已中止：必需组件未就绪：" + "、".join(bad))
        ui.info("FFmpeg / FFprobe 负责采集与校验，MediaMTX 负责 RTSP 转发；缺少任一组件都无法录制有效画面。")
        ui.info("请检查网络后重新双击启动脚本，或使用离线部署包补齐 bin/tools/。")
        return False
    return True


def capture_error_retryable(msg):
    """判断采集启动失败是否属于摄像头短暂未就绪，可自动重试。"""
    low = str(msg or "").lower()
    fatal = (
        "尚未选择摄像头",
        "找不到 ffmpeg",
        "找不到 ffprobe",
        "找不到 mediamtx",
        "未检测到可用硬件编码器",
        "仅硬件编码",
    )
    if any(k in low for k in fatal):
        return False
    transient = (
        "找不到所选摄像头",
        "摄像头打不开",
        "directshow",
        "引脚连接失败",
        "renderstream",
        "connect pins",
        "设备连接不稳定",
        "bindtoobject",
        "画面读取超时",
        "正被其他程序占用",
        "device is busy",
        "already in use",
        "i/o error",
        "采集进程启动后立即退出",
        "ffmpeg 已启动但未向 mediamtx 发布",
        "rtsp 转发端口",
    )
    return any(k in low for k in transient)


def capture_runtime_ready():
    """确认采集进程和 MediaMTX RTSP 转发确实都在运行。"""
    try:
        with urllib.request.urlopen(URL + "/api/overview", timeout=20) as resp:
            info = json.loads(resp.read().decode("utf-8", "replace"))
        return bool((info.get("capture") or {}).get("running")
                    and (info.get("mediamtx") or {}).get("listening")), info
    except Exception:
        return False, {}


def wait_frigate_running(timeout=90):
    """等待 Frigate 容器进入 running/healthy 状态，避免前置容器没起来就继续启动控制台。"""
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        r = run([
            "docker", "inspect", "-f",
            "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}}",
            "frigate",
        ], timeout=10)
        line = (r.stdout or "").strip()
        if line:
            last = line
            status, _, health = line.partition("|")
            if status == "running" and health in ("healthy", "-"):
                return True, line
        time.sleep(2)
    return False, last or "容器未找到"


def stop_capture_stack():
    """只停止采集与 MediaMTX 转发，不回滚已经启动成功的控制台和 Frigate。"""
    try:
        api_post("/api/capture/stop", timeout=5)
    except Exception:
        pass
    kill_pid_file(CAPTURE_PID)
    kill_pid_file(MEDIAMTX_PID)


def cleanup_after_failed_start():
    """仅用于 Docker/Frigate 这一层启动失败时回滚本次已拉起的容器与进程。"""
    try:
        api_post("/api/capture/stop", timeout=5)
    except Exception:
        pass
    kill_pid_file(FRIGATE_LOG_PID)
    kill_pid_file(CAPTURE_PID)
    kill_pid_file(MEDIAMTX_PID)
    kill_pid_file(SERVER_PID)
    comp = compose_cmd()
    if comp:
        try:
            run(comp + ["down"], timeout=120)
        except Exception:
            pass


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
        ui.keyval("待补齐工具", "、".join(missing_tools) + "（必需组件，启动将中止）")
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
    _init_launcher_log()
    ui.banner("考试录像控制台", "跨平台启动器 · exam_record_frigate_plugin")
    tools_retry = True
    if os.environ.get("EXAM_SKIP_UPDATE") not in ("1", "true", "True"):
        try:
            run_auto_update()
            tools_retry = False
        except Exception as e:
            ui.warn("自动更新检查异常，继续启动：" + str(e)[:160])
    else:
        ui.step(1, 4, "跳过代码更新检查（EXAM_SKIP_UPDATE=1）")

    # 启动硬门禁：FFmpeg/FFprobe/MediaMTX 任一未就绪都不得继续，避免无画面却显示启动成功
    if not ensure_required_tools(retry=tools_retry):
        return 1

    skip_docker = ("--no-docker" in args) or os.environ.get("EXAM_SKIP_DOCKER") in ("1", "true", "True")
    docker_ok = False
    ui.step(2, 4, "检查容器运行时并启动 Frigate 容器")
    if skip_docker:
        ui.keyval("容器", "已按 --no-docker / EXAM_SKIP_DOCKER=1 跳过（仅诊断模式）")
    else:
        runtime = docker_runtime.ensure_runtime(log=ui.info, timeout=240, auto_install=True)
        if not runtime:
            ui.error("启动已中止：无法连接容器运行时（Docker Desktop / Kiri / OrbStack / Colima / Rancher）")
            if IS_MAC:
                ui.info("请确认已安装并启动 Docker Desktop 后重新运行启动脚本")
            elif IS_WIN:
                ui.info("请启动 Docker Desktop（首次使用需等待 WSL2 与 Docker 初始化）后重新运行启动脚本")
            else:
                ui.info("请启动 docker 服务：sudo systemctl start docker，并确认当前用户在 docker 组")
            return 1
        ui.ok("容器运行时就绪：" + docker_runtime.describe(runtime))
        comp = compose_cmd()
        if not comp:
            ui.error("启动已中止：未找到 docker compose（或 docker-compose）")
            return 1
        img = pick_image()
        if not img:
            img = pull_missing_image()
        if not img:
            ui.error("启动已中止：本机没有可用的 Frigate 镜像，自动拉取也失败")
            ui.info("请检查网络后重试，或手动执行 docker pull docker.cnb.cool/frigate-cn/frigate:stable")
            return 1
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
        gateway_ip = detect_host_gateway_ipv4(img, env)
        env["FRIGATE_HOST_GATEWAY"] = gateway_ip or "host-gateway"
        if gateway_ip:
            ui.keyval("宿主机网关", gateway_ip)
        fresh_frigate_db = not (ROOT / "data" / "config" / "frigate.db").exists()
        r = compose_up(comp, env)
        if r.returncode != 0:
            err_text = ((r.stderr or "") + "\n" + (r.stdout or "")).lower()
            # 无特权容器里 dockerd 只能以 no-bridge 模式运行，无法创建 compose bridge 网络；
            # 此时改用 host 网络模式（Frigate 直接监听宿主机端口），并让采集地址走 127.0.0.1。
            if any(k in err_text for k in ("bridge", "netlink", "operation not permitted",
                                           "failed to create network", "iptables")):
                ui.warn("当前容器环境无法创建 bridge 网络，改用 host 网络模式重试…")
                os.environ["EXAM_FRIGATE_RTSP_HOST"] = "127.0.0.1"
                cfg = ROOT / "data" / "config" / "config.yaml"
                try:
                    if cfg.exists():
                        txt = cfg.read_text(encoding="utf-8")
                        txt = txt.replace("host.docker.internal", "127.0.0.1")
                        cfg.write_text(txt, encoding="utf-8")
                except Exception:
                    pass
                run(["docker", "rm", "-f", "frigate"], timeout=60)
                comp = compose_cmd(hostnet=True)
                r = compose_up(comp, env)
        if r.returncode != 0:
            ui.error("启动已中止：Frigate 容器启动失败")
            ui.info((r.stderr or r.stdout or "").strip()[-600:])
            cleanup_after_failed_start()
            return 1
        docker_ok = True
        ui.ok("Frigate 容器已启动")
        fr_ok, fr_state = wait_frigate_running(timeout=240 if IS_MAC else 90)
        if not fr_ok:
            ui.error("启动已中止：Frigate 容器未进入就绪状态（" + str(fr_state) + "）")
            cleanup_after_failed_start()
            return 1
        ui.keyval("容器状态", fr_state)
        if fresh_frigate_db:
            sync_frigate_admin_password()

    ui.step(3, 4, "启动控制台服务")
    start_server()
    if not wait_port(PORT, 25):
        ui.error(f"启动已中止：控制台服务未能在 {PORT} 端口启动")
        ui.info("请查看日志：log/python/server.err.log")
        kill_pid_file(SERVER_PID)
        ui.info("Frigate 容器保持运行，不会被一并停止")
        return 1
    ui.ok("控制台服务已就绪")

    # 先写入本次运行会话并启动看门狗：正常停止时上传整轮日志，卡住时自动上报
    write_run_session("starting")
    spawn_watchdog()
    if docker_ok:
        spawn_frigate_log()

    degraded_msg = ""
    ui.step(4, 4, "启动摄像头采集")
    if "--no-capture" in args:
        ui.keyval("采集", "已跳过（--no-capture）")
    elif not docker_ok:
        ui.keyval("采集", "已按 --no-docker 跳过（仅诊断，不用于正式录像）")
    else:
        try:
            retries = int(os.environ.get("EXAM_CAPTURE_RETRIES", "6"))
        except ValueError:
            retries = 6
        retries = max(1, min(retries, 12))
        res = {}
        attempted = 0
        for attempt in range(1, retries + 1):
            attempted = attempt
            try:
                res = api_post("/api/capture/start", timeout=60)
            except Exception as e:
                res = {"ok": False, "message": str(e)}
            if res.get("ok"):
                break
            msg = str(res.get("message") or "采集未启动")
            if attempt < retries and capture_error_retryable(msg):
                delay = min(1.0 + attempt * 0.5, 3.5)
                ui.keyval("采集", f"第 {attempt}/{retries} 次暂未就绪，{delay:.1f} 秒后自动重试")
                ui.note(msg)
                time.sleep(delay)
                continue
            break
        if not res.get("ok"):
            msg = str(res.get("message") or "采集未启动")
            extra = f"（启动脚本已自动尝试 {attempted} 次）" if attempted > 1 else ""
            degraded_msg = msg + extra
            stop_capture_stack()
            ui.warn("摄像头采集暂未就绪：" + degraded_msg)
            ui.info("控制台与 Frigate 已保留运行，不回滚 Docker/前端；可在页面查看状态并在摄像头恢复后重试。")
        else:
            deadline = time.time() + 30
            ready = False
            while time.time() < deadline:
                ready, _info = capture_runtime_ready()
                if ready:
                    break
                time.sleep(0.5)
            if not ready:
                degraded_msg = "采集或 MediaMTX 未通过运行检查"
                stop_capture_stack()
                ui.warn("采集运行检查未通过，控制台与 Frigate 保持运行")
                ui.info("请查看 log/capture/capture.log 与 log/mediamtx/mediamtx.log；控制台仍可打开。")
            else:
                ui.keyval("采集", res.get("message") or res)

    if os.environ.get("EXAM_SKIP_UPDATE") not in ("1", "true", "True"):
        spawn_image_refresh()
    if os.environ.get("FRIGATE_NO_BROWSER") not in ("1", "true", "True"):
        if open_browser(URL):
            ui.info("已打开控制台页面；若浏览器没有弹出，请手动访问 " + URL)
        else:
            ui.info("未能自动打开浏览器，请手动访问 " + URL)
    if degraded_msg:
        write_run_session("degraded", degraded_msg)
        ui.keyval("控制台", URL)
        ui.info("Frigate 与控制台保持运行；页面会显示采集状态，摄像头恢复后重新点“开始考试”会自动重试采集。")
        if _auto_report_enabled():
            if trigger_log_report("启动时摄像头采集未就绪", open_browser=True, wait=False):
                ui.info("已触发自动日志上报，报告链接/浏览器页面稍后出现；也可手动运行 bin/log_report.py")
    else:
        write_run_session("running")
    ui.finish(f"控制台地址：{URL}")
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
    # 先停看门狗/Frigate 日志采集并标记会话结束，避免正常停止被误判为“卡住”
    kill_pid_file(WATCHDOG_PID)
    kill_pid_file(FRIGATE_LOG_PID)
    had_session = SESSION_FILE.exists()
    try:
        SESSION_FILE.unlink(missing_ok=True)
    except Exception:
        pass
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
    if had_session and _auto_report_enabled():
        time.sleep(0.5)
        ui.info("正在把本次运行日志上传到 GitHub Issue…")
        if trigger_log_report("运行结束自动上报（正常停止）", open_browser=False, wait=True):
            ui.ok("本次运行日志已自动上传")
        else:
            ui.warn("自动日志上传未完成，本地报告保存在 bin/data/reports/")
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