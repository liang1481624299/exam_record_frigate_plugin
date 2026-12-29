# -*- coding: utf-8 -*-
"""
Frigate 考试录像控制台 - 后端服务（仅用 Python 标准库，Windows / Linux / macOS 通用）
- 枚举摄像头/麦克风（Windows: DirectShow；Linux: V4L2 + PulseAudio；macOS: AVFoundation）
- 启动/停止 宿主机 ffmpeg 采集并推 RTSP 到 mediamtx(18554)
- 生成 Frigate 配置并同步、重启
- 代理 Frigate 状态/截图/导出
监听：http://127.0.0.1:8899
"""
import base64
import csv
import io
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

ROOT = Path(__file__).resolve().parent.parent   # bin/：运行必需的程序与工具
PROJECT_ROOT = ROOT.parent                      # 项目根目录
TOOLS = ROOT / "tools"


def ensure_docker_path():
    """macOS 上 Docker Desktop / Kiri 的 CLI 默认不在 PATH 里，补上其安装路径。"""
    if IS_MAC:
        extra = [
            os.path.expanduser("~/.kiri/bin"),
            "/Applications/Docker.app/Contents/Resources/bin",
            "/usr/local/bin",
            "/opt/homebrew/bin",
        ]
        cur = os.environ.get("PATH", "")
        parts = cur.split(os.pathsep) if cur else []
        add = [p for p in extra if os.path.isdir(p) and p not in parts]
        if add:
            os.environ["PATH"] = os.pathsep.join(add + parts)


ensure_docker_path()


def find_tool(*names):
    """按平台查找可执行文件：先找 tools/ 下的捆绑文件，再找系统 PATH。"""
    for n in names:
        if not IS_WIN and n.lower().endswith(".exe"):
            continue
        p = TOOLS / n
        if p.exists() and p.is_file():
            if IS_WIN or os.access(p, os.X_OK):
                return str(p)
    for n in names:
        base = n[:-4] if n.lower().endswith(".exe") else n
        w = shutil.which(base)
        if w:
            return w
    return str(TOOLS / names[0])


if IS_WIN:
    FFMPEG = find_tool("ffmpeg.exe", "ffmpeg")
    FFPROBE = find_tool("ffprobe.exe", "ffprobe")
    MEDIAMTX = find_tool("mediamtx.exe", "mediamtx")
elif IS_MAC:
    FFMPEG = find_tool("ffmpeg", "ffmpeg-mac")
    FFPROBE = find_tool("ffprobe", "ffprobe-mac")
    MEDIAMTX = find_tool("mediamtx", "mediamtx-darwin-arm64", "mediamtx-darwin-amd64")
else:
    FFMPEG = find_tool("ffmpeg", "ffmpeg-linux")
    FFPROBE = find_tool("ffprobe", "ffprobe-linux")
    MEDIAMTX = find_tool("mediamtx", "mediamtx-linux-amd64")


def _bin_exists(path):
    p = Path(path)
    return p.exists() and (IS_WIN or os.access(p, os.X_OK))
CONF_DIR = PROJECT_ROOT / "data" / "config"
CONFIG_YAML = CONF_DIR / "config.yaml"
MEDIAMTX_YML = CONF_DIR / "mediamtx.yml"
MEDIA_DIR = PROJECT_ROOT / "recordings"
EXPORTS_DIR = PROJECT_ROOT / "exports"
APP_DIR = PROJECT_ROOT / "frontend"
DATA_DIR = PROJECT_ROOT / "data"
ACCOUNT_FILE = DATA_DIR / "account.json"

# 预留开关：后续接入服务端下发操作员账号、考场信息与人员名单；默认不启用
ACCOUNT_FEATURE_ENABLED = False
SETTINGS_FILE = DATA_DIR / "settings.json"
STATE_FILE = DATA_DIR / "export_state.json"
SESSION_FILE = DATA_DIR / "exam_session.json"
ROSTER_FILE = DATA_DIR / "roster.json"
HISTORY_FILE = DATA_DIR / "sessions_history.json"
BATCH_FILE = DATA_DIR / "batch.json"
MANUAL_FILE = DATA_DIR / "manual_assets.json"
MANUAL_REC_FILE = DATA_DIR / "manual_record.json"
MANIFEST_RECORDS = DATA_DIR / "manifest_records.json"
CAPTURE_LOG = DATA_DIR / "capture.log"
MEDIAMTX_LOG = DATA_DIR / "mediamtx.log"
CAPTURE_PID = DATA_DIR / "capture.pid"
MEDIAMTX_PID = DATA_DIR / "mediamtx.pid"
PORT = 8899
CAMERA = "exam"
RTSP_PORT = 18554
RTSP_URL = f"rtsp://127.0.0.1:{RTSP_PORT}/{CAMERA}"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0

DEFAULT_SETTINGS = {
    "video_device": "",
    "width": 1280,
    "height": 720,
    "fps": 30,
    "input_codec": "",
    "bitrate_mbps": 8,
    "audio_enabled": True,
    "audio_device": "",
    "export_dir": str(EXPORTS_DIR),
    "exam_room": "",
    "exam_session": "",
    "manual_dir": "",
    "frigate": {
        "url": "https://localhost:8971",
        "username": "admin",
        "password": "admin12345678",
    },
}

_lock = threading.RLock()


# ---------------------------------------------------------------- settings
def load_settings():
    s = json.loads(json.dumps(DEFAULT_SETTINGS))
    if SETTINGS_FILE.exists():
        try:
            cur = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            for k, v in cur.items():
                if k == "frigate" and isinstance(v, dict):
                    s["frigate"].update(v)
                else:
                    s[k] = v
        except Exception:
            pass
    return s


def save_settings(s):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- 账号 / 考场信息下发（预留，默认不启用）
# 后续规划：控制台输入操作员账号（由服务端下发/校验），自动拉取该考场信息与人员名单，
# 再用于开始考试、考生自动对号和导出命名。当前只保留数据结构与接口骨架。
_IDLE_ACCOUNT = {
    "logged_in": False,
    "operator": None,          # {"username": "...", "display_name": "..."}
    "room": "",                # 服务端下发的考场
    "session": "",             # 服务端下发的场次
    "roster": [],              # 服务端下发的人员名单
    "service_url": "",         # 后续填服务端地址
    "updated": None,
}


def load_account():
    acc = dict(_IDLE_ACCOUNT)
    if ACCOUNT_FILE.exists():
        try:
            cur = json.loads(ACCOUNT_FILE.read_text(encoding="utf-8"))
            if isinstance(cur, dict):
                acc.update(cur)
        except Exception:
            pass
    return acc


def save_account(acc):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ACCOUNT_FILE.write_text(json.dumps(acc, ensure_ascii=False, indent=2), encoding="utf-8")


def account_status():
    enabled = bool(ACCOUNT_FEATURE_ENABLED)
    acc = load_account() if enabled else dict(_IDLE_ACCOUNT)
    return {
        "enabled": enabled,
        "reserved": True,
        "logged_in": bool(acc.get("logged_in")) if enabled else False,
        "operator": acc.get("operator") if enabled else None,
        "room": acc.get("room") if enabled else "",
        "session": acc.get("session") if enabled else "",
        "roster_count": len(acc.get("roster") or []) if enabled else 0,
        "service_url": acc.get("service_url") if enabled else "",
        "message": ("账号服务已启用" if enabled else
                    "预留功能：后续支持服务端下发操作员账号、考场信息与人员名单，当前未启用"),
    }


def account_login(body):
    if not ACCOUNT_FEATURE_ENABLED:
        return {"ok": False, "enabled": False,
                "error": "账号功能为预留功能，暂未启用"}
    # 预留实现：真实接入时在这里请求服务端校验操作员账号，并保存返回的考场/名单
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if not username:
        return {"ok": False, "enabled": True, "error": "请输入操作员账号"}
    acc = load_account()
    acc.update({
        "logged_in": True,
        "operator": {"username": username, "display_name": username},
        "updated": time.time(),
    })
    save_account(acc)
    return {"ok": True, "enabled": True, "account": account_status()}


def account_logout():
    if not ACCOUNT_FEATURE_ENABLED:
        return {"ok": False, "enabled": False,
                "error": "账号功能为预留功能，暂未启用"}
    acc = dict(_IDLE_ACCOUNT)
    save_account(acc)
    return {"ok": True, "enabled": True, "account": account_status()}


def account_exam_info(body=None):
    """预留：服务端下发/设置当前考场信息与名单。"""
    if not ACCOUNT_FEATURE_ENABLED:
        return {"ok": False, "enabled": False,
                "error": "账号功能为预留功能，暂未启用"}
    acc = load_account()
    body = body or {}
    changed = False
    for k in ("room", "session", "service_url"):
        if k in body:
            acc[k] = str(body.get(k) or "").strip()
            changed = True
    if isinstance(body.get("roster"), list):
        acc["roster"] = body.get("roster")
        changed = True
    if changed:
        acc["updated"] = time.time()
        save_account(acc)
    return {"ok": True, "enabled": True, "account": account_status(),
            "roster": acc.get("roster") or []}


# ---------------------------------------------------------------- process mgmt（跨平台）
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
            return code.value == 259  # STILL_ACTIVE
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
        for _ in range(20):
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
        if not pid_file.exists():
            return
        pid = int(pid_file.read_text().strip())
        if pid_alive(pid):
            kill_pid(pid)
        pid_file.unlink(missing_ok=True)
    except Exception:
        pass


def tcp_open(port, host="127.0.0.1", timeout=0.6):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


# ---------------------------------------------------------------- mediamtx
def ensure_mediamtx():
    if tcp_open(RTSP_PORT):
        return True
    log = open(MEDIAMTX_LOG, "ab")
    p = subprocess.Popen(
        [str(MEDIAMTX), str(MEDIAMTX_YML)],
        stdout=log, stderr=log, cwd=str(ROOT),
        creationflags=CREATE_NO_WINDOW,
    )
    MEDIAMTX_PID.write_text(str(p.pid))
    for _ in range(30):
        time.sleep(0.25)
        if tcp_open(RTSP_PORT):
            return True
    return False


# ---------------------------------------------------------------- capture
def _device_expr(dev, audio_dev=None):
    expr = f'video={dev}'
    if audio_dev:
        expr += f':audio={audio_dev}'
    return expr


_vaapi_ok = None


def vaapi_available():
    """Linux 上检测 Intel/AMD VAAPI 硬编是否可用（有 render 节点且 ffmpeg 带 h264_vaapi）"""
    global _vaapi_ok
    if _vaapi_ok is not None:
        return _vaapi_ok
    _vaapi_ok = False
    try:
        if not IS_LINUX or not Path("/dev/dri/renderD128").exists():
            return _vaapi_ok
        out = subprocess.run([str(FFMPEG), "-hide_banner", "-encoders"],
                             capture_output=True, text=True, timeout=8)
        _vaapi_ok = "h264_vaapi" in (out.stdout or "")
    except Exception:
        _vaapi_ok = False
    return _vaapi_ok


def build_capture_args(st):
    """按平台生成采集参数（Windows: dshow / Linux: v4l2(+pulse/tcp/alsa) / macOS: avfoundation）"""
    ff = str(FFMPEG)
    w, h = int(st["width"]), int(st["height"])
    fps = int(st.get("fps", 30))
    codec = (st.get("input_codec") or "").lower()
    audio_dev = st.get("audio_device") if (st.get("audio_enabled") and st.get("audio_device")) else None

    args = [ff, "-hide_banner", "-loglevel", "warning", "-nostdin"]
    use_vaapi = (not IS_WIN and not IS_MAC and vaapi_available())
    if use_vaapi:
        args += ["-vaapi_device", "/dev/dri/renderD128"]
    has_audio = bool(audio_dev)

    if IS_WIN:
        args += ["-f", "dshow", "-rtbufsize", "512M"]
        if codec in ("mjpeg", "mjpg"):
            args += ["-vcodec", "mjpeg"]
        args += ["-video_size", f"{w}x{h}", "-framerate", str(fps)]
        args += ["-i", _device_expr(st["video_device"], audio_dev)]
    elif IS_MAC:
        args += ["-f", "avfoundation", "-framerate", str(fps), "-video_size", f"{w}x{h}", "-pix_fmt", "nv12"]
        dev = str(st["video_device"])
        args += ["-i", f"{dev}:{audio_dev}" if audio_dev else dev]
        has_audio = bool(audio_dev)
    else:
        # Linux V4L2
        args += ["-f", "v4l2"]
        if codec in ("mjpeg", "mjpg"):
            args += ["-input_format", "mjpeg"]
        elif codec in ("nv12", "yuyv422", "h264"):
            args += ["-input_format", codec]
        args += ["-video_size", f"{w}x{h}", "-framerate", str(fps), "-i", str(st["video_device"])]
        if audio_dev:
            if audio_dev.startswith(("tcp://", "udp://")):
                # 例如 USB 音频桥：tcp://127.0.0.1:8098（raw s16le 32k 2ch）
                args += ["-f", "s16le", "-ar", "32000", "-ac", "2", "-i", audio_dev]
            elif audio_dev.startswith("alsa:"):
                args += ["-f", "alsa", "-i", audio_dev[5:]]
            else:
                args += ["-f", "pulse", "-i", audio_dev]

    br = int(float(st.get("bitrate_mbps", 8)) * 1000)
    bitrate = str(br) + "k"
    maxrate = str(br) + "k"
    bufsize = str(br * 2) + "k"
    if use_vaapi:
        args += ["-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi",
                 "-b:v", bitrate, "-maxrate", maxrate, "-bufsize", bufsize,
                 "-g", str(fps)]
    elif IS_MAC:
        # macOS 用 VideoToolbox 硬件编码，降低 CPU 占用，避免 Frigate 重启时采集被饿死
        args += ["-c:v", "h264_videotoolbox", "-realtime", "1", "-allow_sw", "1",
                 "-profile:v", "high",
                 "-b:v", bitrate, "-maxrate", maxrate, "-bufsize", bufsize,
                 "-g", str(fps)]
    else:
        args += ["-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency",
                 "-profile:v", "high", "-pix_fmt", "yuv420p",
                 "-b:v", bitrate, "-maxrate", maxrate, "-bufsize", bufsize,
                 "-g", str(fps)]
    if has_audio:
        args += ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
    else:
        args += ["-an"]
    args += ["-f", "rtsp", "-rtsp_transport", "tcp", RTSP_URL]
    return args


def start_capture(st=None):
    with _lock:
        st = st or load_settings()
        if not st.get("video_device"):
            return False, "尚未选择摄像头"
        if not _bin_exists(FFMPEG):
            return False, f"找不到 ffmpeg（{FFMPEG}）"
        if not _bin_exists(MEDIAMTX):
            return False, f"找不到 mediamtx（{MEDIAMTX}）"
        if not ensure_mediamtx():
            return False, "mediamtx 启动失败（RTSP 端口未监听）"
        stop_capture()
        time.sleep(0.6)
        log = open(CAPTURE_LOG, "wb")   # 每次启动清空旧日志，避免旧报错干扰
        args = build_capture_args(st)
        p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=log,
                             cwd=str(ROOT), creationflags=CREATE_NO_WINDOW)
        CAPTURE_PID.write_text(str(p.pid))
        time.sleep(1.6)
        if p.poll() is not None:
            tail = read_log_tail(CAPTURE_LOG, 6)
            return False, "采集进程启动后立即退出：" + tail
        return True, f"采集已启动 (pid {p.pid})"


def stop_capture():
    kill_pid_file(CAPTURE_PID)


def read_log_tail(path, lines=8):
    try:
        data = Path(path).read_bytes()[-4000:]
        text = data.decode("utf-8", "replace")
        return " | ".join([x for x in text.splitlines() if x.strip()][-lines:])
    except Exception:
        return ""


# ---------------------------------------------------------------- frigate api
class Frigate:
    def __init__(self, cfg):
        self.base = cfg.get("url", "https://localhost:8971").rstrip("/")
        self.user = cfg.get("username", "admin")
        self.pwd = cfg.get("password", "")
        self.ctx = ssl._create_unverified_context()
        # macOS 自带 Python 3.9 链接 LibreSSL 2.8，不支持 TLS 1.3；
        # Frigate 8971 只启用 TLS 1.3，此时改用系统 curl 发请求。
        self.use_curl = (not getattr(ssl, "HAS_TLSv1_3", True)) and bool(shutil.which("curl"))
        self.cookie = None
        self.lock = threading.Lock()

    def _curl(self, method, path, body=None, timeout=30):
        """用系统 curl 调用 Frigate API（返回 status, headers(list), bytes）。"""
        td = tempfile.mkdtemp(prefix="fgexam_")
        hp, bp = os.path.join(td, "h"), os.path.join(td, "b")
        cmd = ["curl", "-sk", "--max-time", str(timeout), "-X", method,
               "-D", hp, "-o", bp, self.base + path]
        if body is not None:
            cmd += ["-H", "Content-Type: application/json", "-d",
                    json.dumps(body) if not isinstance(body, (str, bytes)) else body]
        if self.cookie:
            cmd += ["-b", self.cookie]
        try:
            subprocess.run(cmd, capture_output=True, timeout=timeout + 5)
            status, hdrs = 0, []
            try:
                raw = open(hp, "rb").read().decode("latin-1", "replace")
                for line in raw.splitlines():
                    if line.startswith("HTTP/"):
                        try:
                            status = int(line.split()[1])
                        except Exception:
                            pass
                    elif ":" in line:
                        hdrs.append(line)
            except OSError:
                pass
            content = b""
            if os.path.exists(bp):
                content = open(bp, "rb").read()
            return status, hdrs, content
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def login(self):
        if self.use_curl:
            status, hdrs, _ = self._curl("POST", "/api/login",
                                         {"user": self.user, "password": self.pwd}, timeout=15)
            sc = [h.split(":", 1)[1].strip() for h in hdrs
                  if h.lower().startswith("set-cookie:")]
            if status >= 400:
                raise RuntimeError(f"Frigate 登录失败 HTTP {status}")
        else:
            data = json.dumps({"user": self.user, "password": self.pwd}).encode()
            req = urllib.request.Request(self.base + "/api/login", data=data,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, context=self.ctx, timeout=15) as r:
                sc = r.headers.get_all("Set-Cookie") or []
        if not sc:
            raise RuntimeError("登录无 Cookie 返回")
        self.cookie = sc[0].split(";")[0]
        return self.cookie

    def call(self, method, path, body=None, timeout=30, retry=True, raw=False):
        with self.lock:
            if not self.cookie:
                self.login()
            if self.use_curl:
                status, _, content = self._curl(method, path, body, timeout=timeout)
                if status == 401 and retry:
                    self.cookie = None
                    return self.call(method, path, body, timeout, retry=False, raw=raw)
                return status, (content if raw else content.decode("utf-8", "replace"))
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(self.base + path, data=data, method=method)
            if data is not None:
                req.add_header("Content-Type", "application/json")
            req.add_header("Cookie", self.cookie)
            try:
                with urllib.request.urlopen(req, context=self.ctx, timeout=timeout) as r:
                    content = r.read()
                    return r.status, (content if raw else content.decode("utf-8", "replace"))
            except urllib.error.HTTPError as e:
                if e.code == 401 and retry:
                    self.cookie = None
                    return self.call(method, path, body, timeout, retry=False, raw=raw)
                return e.code, e.read().decode("utf-8", "replace")


_fr_cache = {"key": None, "client": None}


def frigate():
    """复用同一个 Frigate 客户端（保留登录 Cookie，避免每次请求都重新登录）"""
    cfg = load_settings()["frigate"]
    key = (cfg.get("url"), cfg.get("username"), cfg.get("password"))
    if _fr_cache["client"] is None or _fr_cache["key"] != key:
        _fr_cache["client"] = Frigate(cfg)
        _fr_cache["key"] = key
    return _fr_cache["client"]


# ---------------------------------------------------------------- camera enum
_enum_cache = {"ts": 0, "data": None}
_enum_lock = threading.Lock()


def _run_cmd(cmd, timeout=25):
    try:
        p = subprocess.run([str(x) for x in cmd], capture_output=True,
                           timeout=timeout, creationflags=CREATE_NO_WINDOW)
        return (p.stderr or b"").decode("utf-8", "replace") + (p.stdout or b"").decode("utf-8", "replace")
    except Exception as e:
        return "ERR " + str(e)


def _run_ff(args, timeout=25):
    return _run_cmd([FFMPEG] + list(args), timeout=timeout)


# ---- Windows: DirectShow ----
def list_dshow_devices():
    out = _run_ff(["-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"], timeout=20)
    videos, audios = [], []
    for line in out.splitlines():
        m = re.search(r'"(.+)" \((video|audio)\)', line)
        if m:
            name, kind = m.group(1), m.group(2)
            if kind == "video":
                if name not in videos:
                    videos.append(name)
            else:
                if name not in audios:
                    audios.append(name)
    return videos, audios


def list_video_formats(device):
    out = _run_ff(["-hide_banner", "-list_options", "true", "-f", "dshow",
                   "-i", f"video={device}"], timeout=18)
    fmts = []
    seen = set()
    for line in out.splitlines():
        m = re.search(r"(vcodec|pixel_format)=(\w+)\s+min s=(\d+)x(\d+) fps=([\d.]+)\s+max s=(\d+)x(\d+) fps=([\d.]+)", line)
        if not m:
            continue
        codec = m.group(2)
        w, h = int(m.group(6)), int(m.group(7))
        fps = int(round(float(m.group(8))))
        if fps <= 0:
            fps = int(round(float(m.group(5))))
        if codec in ("yuyv422", "rawvideo"):
            codec = "yuyv422"
        key = (codec, w, h, fps)
        if key not in seen:
            seen.add(key)
            fmts.append({"codec": codec, "width": w, "height": h, "fps": fps})
    fmts.sort(key=lambda x: (x["width"] * x["height"], x["fps"]), reverse=True)
    return fmts


# ---- Linux: V4L2 + PulseAudio ----
def list_v4l2_formats(node):
    out = _run_cmd(["v4l2-ctl", "-d", node, "--list-formats-ext"], timeout=15)
    fmts, seen = [], set()
    codec, size = None, None
    codec_map = {"MJPG": "mjpeg", "YUYV": "yuyv422", "YUY2": "yuyv422", "NV12": "nv12", "H264": "h264"}
    for line in out.splitlines():
        m = re.search(r"\[\d+\]:\s+'([^']+)'", line)
        if m:
            raw = m.group(1).upper()
            codec = codec_map.get(raw, raw.lower())
            continue
        m = re.search(r"Size:\s*Discrete\s+(\d+)x(\d+)", line)
        if m:
            size = (int(m.group(1)), int(m.group(2)))
            continue
        m = re.search(r"Interval:\s*Discrete\s+[\d.]+s\s+\(([\d.]+)\s+fps\)", line)
        if m and codec and size:
            fps = int(round(float(m.group(1))))
            if fps <= 0:
                continue
            key = (codec, size[0], size[1], fps)
            if key not in seen:
                seen.add(key)
                fmts.append({"codec": codec, "width": size[0], "height": size[1], "fps": fps})
    fmts.sort(key=lambda x: (x["width"] * x["height"], x["fps"]), reverse=True)
    return fmts


def list_v4l2_cameras():
    cams = []
    sysdir = Path("/sys/class/video4linux")
    if not sysdir.exists():
        return cams
    for d in sorted(sysdir.glob("video*")):
        node = "/dev/" + d.name
        if not os.path.exists(node):
            continue
        try:
            name = (d / "name").read_text(encoding="utf-8", errors="replace").strip()
        except Exception:
            name = d.name
        fmts = list_v4l2_formats(node)
        if not fmts:
            continue
        cams.append({"id": node, "name": name, "label": f"{name} · {node}", "formats": fmts})
    return cams


def list_pulse_sources():
    res = []
    if shutil.which("pactl"):
        out = _run_cmd(["pactl", "list", "short", "sources"], timeout=6)
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                nm = parts[1].strip()
                if nm and not nm.endswith(".monitor") and nm not in res:
                    res.append(nm)
    return res


# ---- macOS: AVFoundation ----
def list_avfoundation():
    out = _run_ff(["-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""], timeout=12)
    cams, auds, section = [], [], None
    default_fmts = [
        {"codec": "nv12", "width": 1920, "height": 1080, "fps": 30},
        {"codec": "nv12", "width": 1280, "height": 720, "fps": 30},
        {"codec": "nv12", "width": 640, "height": 480, "fps": 30},
    ]
    for line in out.splitlines():
        if "AVFoundation video devices" in line:
            section = "video"
            continue
        if "AVFoundation audio devices" in line:
            section = "audio"
            continue
        m = re.search(r"\[(\d+)\]\s+(.+?)\s*$", line)
        if not m or section is None:
            continue
        idx, nm = m.group(1), m.group(2)
        if section == "video":
            # 过滤 macOS 自带的“屏幕捕获”伪设备，避免考场选错
            if nm.startswith("Capture screen"):
                continue
            if not any(c["id"] == idx for c in cams):
                if "FaceTime" in nm or "Built-in" in nm:
                    # 内置 FaceTime 摄像头最高 720p，1080p 只会启动失败
                    fmts = [
                        {"codec": "nv12", "width": 1280, "height": 720, "fps": 30},
                        {"codec": "nv12", "width": 640, "height": 480, "fps": 30},
                    ]
                else:
                    fmts = default_fmts
                cams.append({"id": idx, "name": nm, "label": f"{nm} ({idx})", "formats": fmts})
        else:
            if idx not in auds:
                auds.append(idx)
    return cams, auds


def enumerate_cameras(force=False):
    with _enum_lock:
        old = _enum_cache["data"]
        if not force and old and time.time() - _enum_cache["ts"] < 40:
            return old
        if IS_WIN:
            vids, auds = list_dshow_devices()
            old_map = {c["name"]: c.get("formats") or [] for c in (old or {}).get("video", [])}
            cams = []
            for v in vids:
                fmts = list_video_formats(v)
                if not fmts and old_map.get(v):
                    # 摄像头正被采集占用时 list_options 可能拿不到格式，沿用上次结果
                    fmts = old_map[v]
                cams.append({"id": v, "name": v, "label": v, "formats": fmts})
        elif IS_MAC:
            cams, auds = list_avfoundation()
        else:
            cams = list_v4l2_cameras()
            auds = list_pulse_sources()
            if tcp_open(8098):
                # 本机 USB 音频桥（如 ArchBook 的 exam-audio-daemon，raw s16le 32k 2ch）
                auds.append("tcp://127.0.0.1:8098")
        data = {"video": cams, "audio": auds, "ts": time.time()}
        _enum_cache["data"] = data
        _enum_cache["ts"] = time.time()
        return data


def _quick_device_names():
    if IS_WIN:
        vids, auds = list_dshow_devices()
        return set(vids), set(auds)
    if IS_MAC:
        cams, auds = list_avfoundation()
        return {c["id"] for c in cams}, set(auds)
    vids = set()
    sysdir = Path("/sys/class/video4linux")
    if sysdir.exists():
        vids = {d.name for d in sysdir.glob("video*")}
    return vids, set(list_pulse_sources())


def enum_watcher():
    """后台监视：插入/拔出摄像头或麦克风时自动重新枚举"""
    while True:
        try:
            vids, auds = _quick_device_names()
            old = _enum_cache["data"]
            if old is None:
                enumerate_cameras(force=True)
            else:
                old_v = set()
                for c in old.get("video", []):
                    node = str(c.get("id") or c.get("name") or "")
                    old_v.add(Path(node).name if node.startswith("/dev/") else node)
                old_a = {a for a in old.get("audio", []) if not str(a).startswith(("tcp://", "udp://"))}
                if vids != old_v or auds != old_a:
                    enumerate_cameras(force=True)
        except Exception:
            pass
        time.sleep(12)


# ---------------------------------------------------------------- frigate config
CONFIG_TEMPLATE = """mqtt:
  enabled: false

detectors:
  ov:
    type: openvino
    device: CPU

model:
  width: 300
  height: 300
  input_tensor: nhwc
  input_pixel_format: bgr
  path: /openvino-model/ssdlite_mobilenet_v2.xml
  labelmap_path: /openvino-model/coco_91cl_bkgr.txt

record:
  enabled: true
  continuous:
    days: {continuous_days}
  motion:
    days: 0
  detections:
    pre_capture: 0
    post_capture: 0
    retain:
      days: 0
  alerts:
    pre_capture: 10
    post_capture: 10
    retain:
      days: 3
  export:
    max_concurrent: 4

snapshots:
  retain:
    default: 3

review:
  alerts:
    labels:
      - person
    required_zones:
      - exam_zone

cameras:
  exam:
    enabled: true
    ffmpeg:
      inputs:
        - path: rtsp://host.docker.internal:{rtsp_port}/exam
          input_args: preset-rtsp-generic
          roles:
            - detect
            - record
      output_args:
        record: preset-record-generic-audio-aac
    detect:
      enabled: true
      fps: 3
      width: {width}
      height: {height}
    objects:
      track:
        - person
    zones:
      exam_zone:
        # 默认整幅画面；考前在 Frigate 界面按考场实际位置画框调整，重写配置时会自动保留已画的框
{exam_zone_block}
    record:
      enabled: true
      alerts:
        retain:
          days: 3
        pre_capture: 10
        post_capture: 10
    snapshots:
      enabled: true
      required_zones:
        - exam_zone

version: 0.18-0
"""


DEFAULT_EXAM_ZONE_BLOCK = """        coordinates: "0,0,1,0,1,1,0,1"
        objects:
          - person"""


def load_existing_exam_zone_block():
    """从现有 config.yaml 读取 exam_zone 的 coordinates/objects，重写配置时保留考场已画的框。"""
    if not CONFIG_YAML.exists():
        return None
    try:
        lines = CONFIG_YAML.read_text(encoding="utf-8").splitlines()
    except Exception:
        return None
    for i, ln in enumerate(lines):
        m = re.match(r"^(\s+)exam_zone:\s*$", ln)
        if not m:
            continue
        base = len(m.group(1))
        block = []
        for nxt in lines[i + 1:]:
            raw = nxt.rstrip("\r")
            if not raw.strip():
                continue
            indent = len(raw) - len(raw.lstrip(" "))
            if indent <= base:
                break
            if raw.strip().startswith("#"):
                continue
            rel = max(0, indent - (base + 2))
            block.append(" " * (8 + rel) + raw.strip())
        if any("coordinates:" in b for b in block):
            return "\n".join(block)
        return None
    return None


def render_config(st, exam=None):
    # 检测分辨率最高 960 宽、3fps（省 CPU），录像仍保持摄像头原始分辨率与帧率
    w, h = int(st["width"]), int(st["height"])
    dw, dh = w, h
    if w > 960:
        dw = 960
        dh = max(2, int(round(h * 960.0 / w)) // 2 * 2)
    if exam is None:
        exam = session_exam_mode()
    # 考试期间/结束时导出前：连续 3 天保留，保证整场每一秒都在；空闲时只保留人物事件前后 10 秒（3 天）
    zone_block = load_existing_exam_zone_block() or DEFAULT_EXAM_ZONE_BLOCK
    return CONFIG_TEMPLATE.format(rtsp_port=RTSP_PORT, width=dw, height=dh,
                                  continuous_days=3 if exam else 0,
                                  exam_zone_block=zone_block)


def sync_frigate_config(st, restart=True):
    """写 config.yaml -> docker cp 到容器 -> 调 /api/restart"""
    text = render_config(st)
    changed = True
    if CONFIG_YAML.exists():
        changed = CONFIG_YAML.read_text(encoding="utf-8") != text
    if changed:
        CONF_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_YAML.write_text(text, encoding="utf-8")
        cp = subprocess.run(["docker", "cp", str(CONFIG_YAML), f"frigate:/config/config.yaml"],
                            capture_output=True, creationflags=CREATE_NO_WINDOW)
        if cp.returncode != 0:
            return False, "docker cp config 失败: " + cp.stderr.decode("utf-8", "replace")[:200]
    if restart:
        fr = frigate()
        try:
            fr.call("POST", "/api/restart", {}, timeout=10)
        except Exception:
            pass
    return True, "配置已同步" + ("并重启 Frigate" if restart else "")


# ---------------------------------------------------------------- exam session（开始考试 / 停止考试 / 按考生分段）
_IDLE_SESSION = {
    "active": False, "phase": "idle", "start_at": None, "end_at": None,
    "export_name": None, "export_status": None, "export_error": None,
}


def load_session():
    s = dict(_IDLE_SESSION)
    if SESSION_FILE.exists():
        try:
            cur = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
            s.update(cur)
        except Exception:
            pass
    return s


def save_session(s):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SESSION_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


def session_exam_mode(s=None):
    """考试模式（整场连续保留）: preparing / recording / exporting 三个阶段"""
    s = s or load_session()
    return s.get("phase") in ("preparing", "recording", "exporting")


def _wait_camera_ready(timeout=120):
    """等 Frigate 重启后重新出画面（camera_fps >= 1 连续两次）"""
    fr = frigate()
    deadline = time.time() + timeout
    good = 0
    while time.time() < deadline:
        try:
            code, _ = fr.call("GET", "/api/version", timeout=3)
            if code == 200:
                c2, sb = fr.call("GET", "/api/stats", timeout=4)
                if c2 == 200:
                    cam = json.loads(sb).get("cameras", {}).get(CAMERA, {})
                    if (cam.get("camera_fps") or 0) >= 1:
                        good += 1
                        if good >= 2:
                            return True
                    else:
                        good = 0
        except Exception:
            pass
        time.sleep(1.0)
    return False


def start_exam():
    """开始考试：切到考试模式（连续保留）→ 启动采集 → 重启 Frigate 并等画面就绪 → 记开始时间"""
    with _lock:
        cur = load_session()
        if cur.get("phase") in ("preparing", "recording", "exporting"):
            if cur.get("phase") == "exporting":
                return {"ok": False, "error": "上一场考试录像正在整理导出，请稍候"}
            return {"ok": False, "error": "考试已在进行中"}
        st = load_settings()
        if not st.get("video_device"):
            return {"ok": False, "error": "请先在设置里选择摄像头"}
        last_export = cur.get("export_name")
        sess = dict(_IDLE_SESSION)
        sess.update({"active": True, "phase": "preparing"})
        save_session(sess)
        if load_manual_record().get("state") != "recording":
            save_manual_record(dict(_IDLE_MANUAL))
        ok, msg = start_capture(st)
        if not ok:
            save_session(dict(_IDLE_SESSION))
            return {"ok": False, "error": msg}
        ok, msg = sync_frigate_config(st, restart=True)
        if not ok:
            save_session(dict(_IDLE_SESSION))
            return {"ok": False, "error": msg}
        if not _wait_camera_ready(120):
            save_session(dict(_IDLE_SESSION))
            try:
                sync_frigate_config(load_settings(), restart=True)
            except Exception:
                pass
            return {"ok": False, "error": "等待摄像头画面超时，请检查摄像头连接后重试"}
        sess["phase"] = "recording"
        sess["start_at"] = int(time.time())
        save_session(sess)
        return {"ok": True, "session": sess}


def stop_exam():
    """停止考试：记结束时间 → 让 Frigate 导出整场录像 → 导出完成后恢复空闲配置"""
    with _lock:
        s = load_session()
        if s.get("phase") != "recording" or not s.get("start_at"):
            return {"ok": False, "error": "当前没有进行中的考试"}
        now = int(time.time())
        start = int(s["start_at"])
        if now <= start:
            now = start + 1
        name = "整场考试_" + datetime.fromtimestamp(start).strftime("%Y%m%d-%H%M%S")
        # 考试结束时如果还开着手动录制，自动按同一结束时间封口，避免漏掉手动片段
        if load_manual_record().get("state") == "recording":
            _finalize_manual_locked(now)
        s.update({"active": False, "phase": "exporting", "end_at": now,
                  "export_name": name, "export_status": "pending", "export_error": None})
        save_session(s)
        try:
            record_session_history(s)
        except Exception:
            pass
        # 导出放到后台：先等 12 秒让最后一段 10 秒录像写完落盘，否则会缺结尾几秒
        threading.Thread(target=_run_exam_export, args=(name, start, now), daemon=True).start()
        return {"ok": True, "session": s}


# ---------------------------------------------------------------- 手动录制（考试期间截取当前录像片段）
_IDLE_MANUAL = {
    "state": "idle", "start_at": None, "stop_at": None, "name": None,
    "file": None, "dir": None, "duration_sec": None, "size_mb": None,
    "error": None, "updated": None,
}


def load_manual_record():
    s = dict(_IDLE_MANUAL)
    if MANUAL_REC_FILE.exists():
        try:
            cur = json.loads(MANUAL_REC_FILE.read_text(encoding="utf-8"))
            s.update(cur)
        except Exception:
            pass
    return s


def save_manual_record(s):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MANUAL_REC_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


def manual_record_status():
    s = load_manual_record()
    st = load_settings()
    base = Path(st.get("export_dir") or EXPORTS_DIR)
    s["export_dir"] = str(base)
    s["dir"] = str(base / "manual")
    return s


def start_manual_record():
    """考试录制中开始截取一段手动片段（不重启采集，只记开始时间）"""
    with _lock:
        sess = load_session()
        if sess.get("phase") != "recording":
            return {"ok": False, "error": "请先开始考试，再手动录制"}
        cur = load_manual_record()
        if cur.get("state") == "recording":
            return {"ok": False, "error": "手动录制已在进行中"}
        if cur.get("state") == "exporting":
            return {"ok": False, "error": "上一个手动片段还在保存，请稍候"}
        now = int(time.time())
        name = "手动录制_" + datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M%S")
        rec = dict(_IDLE_MANUAL)
        rec.update({"state": "recording", "start_at": now, "name": name, "updated": now})
        save_manual_record(rec)
        return {"ok": True, "manual": manual_record_status()}


def stop_manual_record():
    """停止手动录制：把起止时间交给 Frigate 从正在录的整场里截出一段，复制到 exports/manual/"""
    with _lock:
        cur = load_manual_record()
        if cur.get("state") != "recording":
            return {"ok": False, "error": "当前没有进行中的手动录制"}
        _finalize_manual_locked()
        return {"ok": True, "manual": manual_record_status()}


def _finalize_manual_locked(now=None):
    """锁内调用：把手动录制状态切为 exporting 并提交后台导出线程"""
    rec = load_manual_record()
    start = int(rec.get("start_at") or 0)
    if not start:
        save_manual_record(dict(_IDLE_MANUAL))
        return False
    end = int(now or time.time())
    if end <= start:
        end = start + 1
    name = rec.get("name") or ("手动录制_" + datetime.fromtimestamp(start).strftime("%Y%m%d-%H%M%S"))
    st = load_settings()
    dst_dir = Path(st.get("export_dir") or EXPORTS_DIR) / "manual"
    internal = f"tmpmanual_{start}_{int(time.time() * 1000) % 100000}"
    rec.update({"state": "exporting", "stop_at": end, "name": name,
                "dir": str(dst_dir), "file": None, "duration_sec": None,
                "size_mb": None, "error": None, "updated": time.time()})
    save_manual_record(rec)
    threading.Thread(
        target=_run_manual_export,
        args=(name, start, end, str(dst_dir), internal),
        daemon=True,
    ).start()
    return True


def _run_manual_export(name, start, end, dst_dir, internal):
    """后台：等 10 秒尾段落盘 -> 用 Frigate 导出当前录像片段 -> 复制到 exports/manual/"""
    try:
        time.sleep(10)
        fr = frigate()
        code, resp = fr.call("POST", f"/api/export/{CAMERA}/start/{start}/end/{end}",
                             {"source": "recordings", "name": internal}, timeout=60)
        if code not in (200, 202):
            raise RuntimeError(f"Frigate 返回 {code}: {(resp or '')[:200]}")
        deadline = time.time() + 600
        video_path = None
        eid = None
        while time.time() < deadline:
            time.sleep(1.5)
            c, body = fr.call("GET", "/api/exports", timeout=15)
            if c != 200:
                continue
            try:
                items = json.loads(body or "[]")
            except Exception:
                continue
            match = [x for x in items if x.get("name") == internal]
            if match and not match[-1].get("in_progress"):
                video_path = match[-1].get("video_path")
                eid = match[-1].get("id")
                break
        if not video_path:
            raise RuntimeError("导出超时")
        src = MEDIA_DIR / "exports" / Path(video_path).name
        if not src.exists():
            src = Path(video_path)
        if not src.exists():
            raise RuntimeError("Frigate 导出文件未找到")
        out_dir = Path(dst_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        dst = out_dir / f"{name}.mp4"
        if dst.exists():
            dst = out_dir / f"{name}_{start}.mp4"
        shutil.copy2(src, dst)
        if eid:
            try:
                fr.call("DELETE", f"/api/exports/{eid}", timeout=10)
            except Exception:
                pass
        info = ffprobe_info(dst)
        with _lock:
            rec = load_manual_record()
            if rec.get("name") == name:
                rec.update({
                    "state": "done",
                    "file": str(dst),
                    "dir": str(out_dir),
                    "duration_sec": round(info.get("duration") or (end - start), 1),
                    "size_mb": round(dst.stat().st_size / 1048576, 1),
                    "error": None,
                    "updated": time.time(),
                })
                save_manual_record(rec)
    except Exception as e:
        with _lock:
            rec = load_manual_record()
            if rec.get("name") == name:
                rec.update({"state": "failed", "error": str(e)[:300], "updated": time.time()})
                save_manual_record(rec)


def _run_exam_export(name, start, end):
    """后台：等尾段落盘 -> 提交整场导出 -> 等完成并复制 -> 恢复空闲配置"""
    time.sleep(12)
    fr = frigate()
    code, resp = fr.call("POST", f"/api/export/{CAMERA}/start/{start}/end/{end}",
                         {"source": "recordings", "name": name}, timeout=60)
    if code not in (200, 202):
        err = f"Frigate 返回 {code}: {resp[:200]}"
        with _lock:
            s = load_session()
            if s.get("export_name") == name and s.get("phase") == "exporting":
                s.update({"phase": "idle", "export_status": "failed", "export_error": err})
                save_session(s)
            try:
                sync_frigate_config(load_settings(), restart=True)
            except Exception:
                pass
        return
    _finish_exam_export(name)


def _finish_exam_export(name):
    """等整场导出完成并复制到导出目录，然后恢复空闲配置（连续录制不保留）"""
    fr = frigate()
    status = "done"
    deadline = time.time() + 7200
    while time.time() < deadline:
        time.sleep(3)
        try:
            code, body = fr.call("GET", "/api/exports", timeout=15)
            if code == 200:
                items = json.loads(body or "[]")
                match = [it for it in items if it.get("name") == name]
                if match and not match[-1].get("in_progress"):
                    break
        except Exception:
            pass
    else:
        status = "timeout"
    # 等 watcher 把导出文件复制到导出目录（最多 ~16 秒）
    st = load_settings()
    dst = Path(st.get("export_dir") or EXPORTS_DIR)
    for _ in range(8):
        try:
            if dst.exists() and any(name in f.name for f in dst.iterdir() if f.is_file()):
                break
        except Exception:
            pass
        time.sleep(2)
    # 如果考试结束的同时还有手动片段在导出，等它完成后再重启 Frigate，避免被重启打断
    manual_deadline = time.time() + 180
    while time.time() < manual_deadline:
        if load_manual_record().get("state") != "exporting":
            break
        time.sleep(1)
    with _lock:
        s = load_session()
        if s.get("export_name") == name and s.get("phase") == "exporting":
            s.update({"phase": "idle", "export_status": status})
            save_session(s)
        try:
            sync_frigate_config(load_settings(), restart=True)
        except Exception:
            pass


def compute_exam_segments(sess):
    """用 Frigate 的 person 事件算「考生段」：进入 exam_zone 开始、离开结束，间隔 <=8 秒的合并为同一段"""
    if not sess or not sess.get("start_at"):
        return []
    sid = int(sess["start_at"])
    eid = int(sess.get("end_at") or time.time())
    now = int(time.time())
    fr = frigate()
    q = (f"/api/events?camera={CAMERA}&labels=person&include_thumbnails=0"
         f"&limit=200&after={max(0, sid - 5)}&before={max(eid, now) + 5}")
    code, body = fr.call("GET", q, timeout=8)
    if code != 200:
        return []
    try:
        events = json.loads(body or "[]")
    except Exception:
        return []
    raw = []
    for ev in events:
        zones = ev.get("zones") or []
        if zones and "exam_zone" not in zones:
            continue
        es = ev.get("start_time") or 0
        ee = ev.get("end_time")
        ongoing = ee is None and sess.get("phase") == "recording"
        es = max(int(es), sid)
        if ee is None:
            ee = now if ongoing else eid
        else:
            ee = min(int(ee), eid)
        if ee <= es:
            if ongoing:
                ee = max(es + 1, now)
            else:
                continue
        raw.append({"start": es, "end": ee, "ongoing": ongoing, "id": ev.get("id") or ""})
    if not raw:
        return []
    raw.sort(key=lambda x: x["start"])
    merged = []
    for r in raw:
        if merged and r["start"] - merged[-1]["end"] <= 8:
            merged[-1]["end"] = max(merged[-1]["end"], r["end"])
            merged[-1]["ongoing"] = merged[-1]["ongoing"] or r["ongoing"]
            if r.get("id"):
                merged[-1]["ids"].append(r["id"])
        else:
            merged.append({"start": r["start"], "end": r["end"], "ongoing": r["ongoing"],
                           "ids": [r["id"]] if r.get("id") else []})
    out = []
    for i, m in enumerate(merged, 1):
        end_v = None if m["ongoing"] else m["end"]
        dur = max(0, (now if m["ongoing"] else m["end"]) - m["start"])
        out.append({"index": i, "start": m["start"], "end": end_v,
                    "ongoing": m["ongoing"], "duration_sec": dur, "event_ids": m["ids"]})
    return out


_seg_cache = {"key": None, "ts": 0, "data": []}


def exam_status(include_segments=True):
    s = load_session()
    phase = s.get("phase", "idle")
    now = int(time.time())
    elapsed = 0
    if s.get("start_at"):
        if phase == "recording":
            elapsed = now - int(s["start_at"])
        elif s.get("end_at"):
            elapsed = int(s["end_at"]) - int(s["start_at"])
    segs = []
    if include_segments and s.get("start_at"):
        # 空闲状态只显示最近 3 天内的上一场
        recent = phase != "idle" or (s.get("end_at") and now - int(s["end_at"]) < 3 * 86400)
        if recent:
            key = (s.get("start_at"), s.get("end_at"), phase, int(now // 2))
            if _seg_cache["key"] is not None and _seg_cache["key"][:3] == key[:3] and now - _seg_cache["ts"] < 2:
                segs = _seg_cache["data"]
            else:
                try:
                    segs = compute_exam_segments(s)
                except Exception:
                    segs = []
                _seg_cache.update({"key": key, "ts": now, "data": segs})
    return {
        "phase": phase,
        "active": phase == "recording",
        "preparing": phase == "preparing",
        "exporting": phase == "exporting",
        "start_at": s.get("start_at"),
        "end_at": s.get("end_at"),
        "elapsed_sec": max(0, elapsed),
        "segments": segs,
        "export_name": s.get("export_name"),
        "export_status": s.get("export_status"),
        "export_error": s.get("export_error"),
    }


# ---------------------------------------------------------------- export watcher
_export_state_lock = threading.Lock()


def load_export_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"copied": {}}


def save_export_state(state):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def export_watcher():
    while True:
        try:
            st = load_settings()
            fr = frigate()
            code, body = fr.call("GET", "/api/exports", timeout=15)
            if code == 200:
                items = json.loads(body) if body.strip() else []
                state = load_export_state()
                dst_dir = Path(st.get("export_dir") or EXPORTS_DIR)
                dst_dir.mkdir(parents=True, exist_ok=True)
                for it in items:
                    eid = it.get("id")
                    if str(it.get("name") or "").startswith(("tmpbatch_", "tmpmanual_")):
                        continue  # 批量/手动导出由各自 worker 自己命名复制
                    if it.get("in_progress"):
                        continue
                    if eid in state["copied"]:
                        continue
                    src_name = Path(it.get("video_path", "")).name
                    src = MEDIA_DIR / "exports" / src_name
                    if not src.exists():
                        continue
                    name = it.get("name") or eid
                    safe = re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or eid
                    dst = dst_dir / (safe + "_" + src_name if not src_name.startswith(safe) else src_name)
                    if dst.exists():
                        dst = dst_dir / f"{safe}_{eid}.mp4"
                    shutil.copy2(src, dst)
                    with _export_state_lock:
                        state = load_export_state()
                        state["copied"][eid] = {"file": str(dst), "at": time.time(), "name": name}
                        save_export_state(state)
        except Exception:
            pass
        time.sleep(4)


# ---------------------------------------------------------------- roster / manual / batch export / review
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".ts", ".flv"}


def sanitize_name(s):
    return re.sub(r'[\\/:*?"<>|\r\n\t]+', "", str(s or "")).strip()


def ffprobe_info(path):
    out = {"duration": 0.0, "has_audio": False}
    try:
        p = subprocess.run([str(FFPROBE), "-v", "error", "-print_format", "json",
                            "-show_format", "-show_streams", str(path)],
                           capture_output=True, timeout=25, creationflags=CREATE_NO_WINDOW)
        d = json.loads((p.stdout or b"{}").decode("utf-8", "replace") or "{}")
        out["duration"] = float((d.get("format") or {}).get("duration") or 0)
        streams = d.get("streams") or []
        out["has_audio"] = any(s.get("codec_type") == "audio" for s in streams)
    except Exception:
        pass
    return out


# ---- 考务信息 ----
def exam_meta():
    st = load_settings()
    return {"room": (st.get("exam_room") or "").strip(),
            "session": (st.get("exam_session") or "").strip()}


def save_exam_meta(body):
    st = load_settings()
    if "room" in body:
        st["exam_room"] = str(body.get("room") or "").strip()
    if "session" in body:
        st["exam_session"] = str(body.get("session") or "").strip()
    save_settings(st)
    return st


# ---- 考序表 ----
def load_roster():
    d = {"students": [], "source_name": "", "updated": None}
    if ROSTER_FILE.exists():
        try:
            d.update(json.loads(ROSTER_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    return d


def save_roster(d):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ROSTER_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def parse_roster_bytes(raw):
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            text = raw.decode(enc)
            break
        except Exception:
            continue
    if text is None:
        raise ValueError("无法识别考序表文件编码（请另存为 UTF-8 或 GBK 的 CSV）")
    rows = [r for r in csv.reader(io.StringIO(text)) if any(str(c).strip() for c in r)]
    if not rows:
        raise ValueError("考序表是空的")
    def norm(x):
        return re.sub(r"\s+", "", str(x)).lower()
    aliases = {
        "seq": ["序号", "考序", "编号", "seq", "no", "index"],
        "clazz": ["班级", "class", "行政班", "专业班级"],
        "student_id": ["学号", "考号", "studentid", "student_id", "id"],
        "name": ["姓名", "考生姓名", "name"],
    }
    header = rows[0]
    idx = {}
    for i, h in enumerate(header):
        hn = norm(h)
        for key, al in aliases.items():
            if key not in idx and hn in [norm(a) for a in al]:
                idx[key] = i
    if "name" not in idx:
        raise ValueError("考序表第一行需为表头，至少包含：序号,班级,学号,姓名")
    students = []
    for r in rows[1:]:
        def cell(k):
            i = idx.get(k)
            return str(r[i]).strip() if i is not None and i < len(r) else ""
        nm = cell("name")
        if not nm:
            continue
        students.append({"seq": cell("seq"), "clazz": cell("clazz"),
                         "student_id": cell("student_id"), "name": nm})
    if not students:
        raise ValueError("考序表里没有考生行")
    for i, st_ in enumerate(students, 1):
        if not st_["seq"]:
            st_["seq"] = str(i)
    return students


# ---- 考试历史 ----
def load_history():
    if HISTORY_FILE.exists():
        try:
            return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def save_history(lst):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(lst[-200:], ensure_ascii=False, indent=2), encoding="utf-8")


def record_session_history(s):
    hist = [h for h in load_history() if int(h.get("start_at") or 0) != int(s.get("start_at") or 0)]
    hist.append({"start_at": int(s["start_at"]), "end_at": int(s["end_at"]),
                 "export_name": s.get("export_name")})
    save_history(hist)


# ---- 手动录制素材 ----
def load_manual():
    if MANUAL_FILE.exists():
        try:
            return json.loads(MANUAL_FILE.read_text(encoding="utf-8")).get("assets", [])
        except Exception:
            pass
    return []


def save_manual(assets, src_dir=""):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MANUAL_FILE.write_text(json.dumps({"dir": src_dir, "assets": assets}, ensure_ascii=False, indent=2), encoding="utf-8")


def scan_manual_dir(d):
    p = Path(os.path.expanduser(d))
    if not p.exists() or not p.is_dir():
        return {"ok": False, "error": f"文件夹不存在：{d}"}
    files = [f for f in p.iterdir() if f.is_file() and f.suffix.lower() in VIDEO_EXTS]
    files.sort(key=lambda f: (f.stat().st_mtime, f.name))
    assets = []
    for f in files:
        stt = f.stat()
        info = ffprobe_info(f)
        start = int(stt.st_mtime)
        dur = info.get("duration") or 0
        assets.append({"path": str(f), "name": f.name, "size_mb": round(stt.st_size / 1048576, 1),
                       "start": start, "end": int(start + dur) if dur else start,
                       "duration": round(dur, 1), "has_audio": bool(info.get("has_audio"))})
    save_manual(assets, str(p))
    st = load_settings()
    st["manual_dir"] = str(p)
    save_settings(st)
    return {"ok": True, "dir": str(p), "assets": assets, "count": len(assets)}


# ---- 导出批次 ----
_batch_lock = threading.Lock()
_batch_thread = None
_batch_thread_lock = threading.Lock()


def load_batch():
    if BATCH_FILE.exists():
        try:
            return json.loads(BATCH_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return None


def save_batch(b):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BATCH_FILE.write_text(json.dumps(b, ensure_ascii=False, indent=2), encoding="utf-8")


def load_manifest_records():
    if MANIFEST_RECORDS.exists():
        try:
            return json.loads(MANIFEST_RECORDS.read_text(encoding="utf-8")).get("records", {})
        except Exception:
            pass
    return {}


def save_manifest_records(recs):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MANIFEST_RECORDS.write_text(json.dumps({"records": recs}, ensure_ascii=False, indent=2), encoding="utf-8")


def rebuild_manifest_csv():
    recs = load_manifest_records()
    rows = sorted(recs.values(), key=lambda r: (r.get("start_ts") or 0, r.get("filename", "")))
    dst_dir = Path(load_settings().get("export_dir") or EXPORTS_DIR)
    dst_dir.mkdir(parents=True, exist_ok=True)
    p = dst_dir / "manifest.csv"
    with open(p, "w", encoding="utf-8-sig", newline="") as fp:
        w = csv.writer(fp)
        w.writerow(["批次", "source", "原事件id", "起止时间", "时长(秒)", "文件名", "对号状态",
                    "是否有音轨", "序号", "班级", "学号", "姓名", "考场", "日期", "场次"])
        for r in rows:
            w.writerow([r.get("batch", ""), r.get("source", ""), r.get("event_id", ""),
                        r.get("time_range", ""), r.get("duration", ""), r.get("filename", ""),
                        r.get("match", ""), r.get("has_audio", ""), r.get("seq", ""),
                        r.get("clazz", ""), r.get("student_id", ""), r.get("name", ""),
                        r.get("room", ""), r.get("date", ""), r.get("session", "")])


def update_manifest_for_item(it, batch):
    recs = load_manifest_records()
    meta = exam_meta()
    dt_s = datetime.fromtimestamp(int(it["start"])).strftime("%Y-%m-%d %H:%M:%S")
    dt_e = datetime.fromtimestamp(int(it["end"])).strftime("%Y-%m-%d %H:%M:%S")
    f = it.get("fields") or {}
    recs[it["key"]] = {
        "batch": batch.get("label", ""),
        "source": it.get("source", ""),
        "event_id": it.get("event_ids") or it.get("original") or "",
        "start_ts": int(it["start"]),
        "time_range": dt_s + " – " + dt_e,
        "duration": f"{float(it.get('duration') or 0):.1f}",
        "filename": it.get("final_name", ""),
        "match": it.get("match", ""),
        "has_audio": "有" if it.get("has_audio") else "无",
        "seq": f.get("seq", ""), "clazz": f.get("clazz", ""),
        "student_id": f.get("student_id", ""), "name": f.get("name", ""),
        "room": meta.get("room", ""), "date": dt_s[:10], "session": meta.get("session", ""),
    }
    save_manifest_records(recs)
    rebuild_manifest_csv()


def build_item_filename(item, meta=None):
    meta = meta or exam_meta()
    dt = datetime.fromtimestamp(int(item["start"]))
    date = dt.strftime("%Y%m%d")
    t = dt.strftime("%H%M%S")
    f = item.get("fields") or {}
    match = item.get("match")
    ext = ".mp4"
    if item.get("source") == "manual":
        e = Path(item.get("original") or "").suffix.lower()
        if e in VIDEO_EXTS:
            ext = e
    if match in ("已对号", "人工校对") and (f.get("name") or f.get("student_id") or f.get("seq")):
        seq = str(f.get("seq") or "").strip()
        if seq.isdigit():
            seq = seq.zfill(2)
        parts = [meta.get("room") or "考场", date, meta.get("session") or "场次",
                 seq or "-", f.get("clazz") or "-", f.get("student_id") or "-",
                 f.get("name") or "未知", t]
        base = "_".join(sanitize_name(p) or "-" for p in parts)
    else:
        base = f"待定_{int(item.get('index', 1)):02d}_{date}_{t}"
    return sanitize_name(base) + ext


def batch_create(body):
    with _lock:
        cur = load_batch()
        if cur and cur.get("status") in ("queued", "running"):
            return {"ok": False, "error": "上一批导出还在进行中，请稍候"}
        mode = body.get("mode") or "session"
        date_str = body.get("date") or datetime.now().strftime("%Y-%m-%d")
        include_manual = bool(body.get("include_manual", True))
        sessions = []
        if mode == "session":
            s = load_session()
            if s.get("phase") == "recording":
                return {"ok": False, "error": "正在考试中，请先点「停止考试」再导出"}
            if not s.get("start_at") or not s.get("end_at"):
                return {"ok": False, "error": "还没有可导出的考试记录"}
            sessions = [{"start_at": s["start_at"], "end_at": s["end_at"], "phase": "idle"}]
        else:
            for h in load_history():
                if datetime.fromtimestamp(int(h["start_at"])).strftime("%Y-%m-%d") == date_str:
                    sessions.append({"start_at": h["start_at"], "end_at": h["end_at"], "phase": "idle"})
            if not sessions:
                s = load_session()
                if (s.get("start_at") and s.get("end_at")
                        and datetime.fromtimestamp(int(s["start_at"])).strftime("%Y-%m-%d") == date_str):
                    sessions.append({"start_at": s["start_at"], "end_at": s["end_at"], "phase": "idle"})
            if not sessions:
                return {"ok": False, "error": f"{date_str} 没有考试记录"}
        raw_items = []
        for sess in sessions:
            try:
                segs = compute_exam_segments(sess)
            except Exception:
                segs = []
            for seg in segs:
                if seg.get("end") is None:
                    continue
                raw_items.append({
                    "source": "frigate", "session_start": int(sess["start_at"]),
                    "seg_index": seg["index"],
                    "event_ids": ",".join(seg.get("event_ids") or []),
                    "start": int(seg["start"]), "end": int(seg["end"]),
                    "duration": int(seg["end"]) - int(seg["start"]),
                })
        if include_manual:
            for a in load_manual():
                raw_items.append({
                    "source": "manual", "path": a["path"], "original": a["name"],
                    "start": int(a["start"]), "end": int(a["end"]),
                    "duration": float(a.get("duration") or 0),
                    "has_audio": a.get("has_audio"),
                })
        if not raw_items:
            return {"ok": False, "error": "没有可导出的录像（没有考生段，也没有手动素材）"}
        raw_items.sort(key=lambda x: (x["start"], 0 if x["source"] == "frigate" else 1))
        roster = load_roster().get("students", [])
        meta = exam_meta()
        items = []
        for i, it in enumerate(raw_items):
            it = dict(it)
            if i < len(roster):
                st_ = roster[i]
                it["fields"] = {"seq": st_.get("seq", ""), "clazz": st_.get("clazz", ""),
                                "student_id": st_.get("student_id", ""), "name": st_.get("name", "")}
                it["match"] = "已对号"
            else:
                it["fields"] = {"seq": str(i + 1), "clazz": "", "student_id": "", "name": ""}
                it["match"] = "待定"
            it["index"] = i + 1
            it["key"] = (f"{it['source']}-{it['start']}-{it['end']}-"
                         f"{it.get('session_start','')}-{it.get('original','')}")
            it["final_name"] = build_item_filename(it, meta)
            it["status"] = "pending"
            it["error"] = None
            it["file"] = None
            if it["source"] == "frigate":
                it["has_audio"] = None
            items.append(it)
        bid = str(int(time.time()))
        label = (("整场 " if mode == "session" else "整天 " + date_str + " ")
                 + datetime.fromtimestamp(items[0]["start"]).strftime("%m-%d %H:%M"))
        batch = {"id": bid, "created": time.time(), "mode": mode, "date": date_str,
                 "label": label, "status": "queued", "zip_status": None, "zip_file": None,
                 "zip_error": None, "error": None, "items": items}
        save_batch(batch)
        start_batch_worker()
        return {"ok": True, "batch": batch}


def start_batch_worker():
    global _batch_thread
    with _batch_thread_lock:
        if _batch_thread and _batch_thread.is_alive():
            return
        _batch_thread = threading.Thread(target=batch_worker, daemon=True)
        _batch_thread.start()


def process_batch_item(it):
    st = load_settings()
    dst_dir = Path(st.get("export_dir") or EXPORTS_DIR)
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / it["final_name"]
    if it["source"] == "frigate":
        fr = frigate()
        internal = "tmpbatch_" + re.sub(r"[^a-zA-Z0-9]", "", it["key"])[:24] + f"_{it['start']}"
        code, resp = fr.call("POST", f"/api/export/{CAMERA}/start/{int(it['start'])}/end/{int(it['end'])}",
                             {"source": "recordings", "name": internal}, timeout=60)
        if code not in (200, 202):
            raise RuntimeError(f"Frigate 返回 {code}: {resp[:200]}")
        deadline = time.time() + 1800
        video_path = None
        eid = None
        while time.time() < deadline:
            time.sleep(1.5)
            c, body = fr.call("GET", "/api/exports", timeout=15)
            if c != 200:
                continue
            ex_items = json.loads(body or "[]")
            m = [x for x in ex_items if x.get("name") == internal]
            if m and not m[-1].get("in_progress"):
                video_path = m[-1].get("video_path")
                eid = m[-1].get("id")
                break
        if not video_path:
            raise RuntimeError("导出超时")
        src = MEDIA_DIR / "exports" / Path(video_path).name
        if not src.exists():
            alt = Path(video_path)
            if alt.exists():
                src = alt
        if not src.exists():
            raise RuntimeError("导出文件未找到")
        if dst.exists():
            dst = dst_dir / (Path(it["final_name"]).stem + f"_{it['start']}" + dst.suffix)
        shutil.copy2(src, dst)
        try:
            fr.call("DELETE", f"/api/exports/{eid}", timeout=10)
        except Exception:
            pass
        info = ffprobe_info(dst)
        it["has_audio"] = info["has_audio"]
        if info["duration"] > 0:
            it["duration"] = round(info["duration"], 1)
    else:
        src = Path(it["path"])
        if not src.exists():
            raise RuntimeError(f"手动素材不存在: {it['path']}")
        if dst.exists():
            dst = dst_dir / (Path(it["final_name"]).stem + f"_{it['start']}" + dst.suffix)
        shutil.copy2(src, dst)
        info = ffprobe_info(dst)
        if info["duration"] > 0:
            it["duration"] = round(info["duration"], 1)
        it["has_audio"] = info["has_audio"]
    it["file"] = str(dst)
    it["final_name"] = dst.name
    try:
        it["file_size_mb"] = round(dst.stat().st_size / 1048576, 1)
    except Exception:
        it["file_size_mb"] = None


def batch_worker():
    while True:
        b = load_batch()
        if not b or b.get("status") not in ("queued", "running"):
            return
        batch_id = b["id"]
        for it in b["items"]:
            if it.get("status") == "running":
                it["status"] = "pending"
            if it.get("status") == "done":
                fp = Path(it.get("file") or "")
                if not it.get("file") or not fp.exists():
                    it["status"] = "pending"
                    it["file"] = None
        b["status"] = "running"
        save_batch(b)
        # 尾段保护：最新一段结束不到 13 秒先等等，保证最后 10 秒片段已落盘
        fr_pending = [it for it in b["items"] if it["source"] == "frigate" and it["status"] != "done"]
        if fr_pending:
            wait = 13 - (time.time() - max(int(it["end"]) for it in fr_pending))
            if wait > 0:
                time.sleep(min(wait, 13))
        aborted = False
        for it in b["items"]:
            if it["status"] == "done":
                continue
            it["status"] = "running"
            it["error"] = None
            save_batch(b)
            try:
                process_batch_item(it)
                it["status"] = "done"
                update_manifest_for_item(it, b)
            except Exception as e:
                it["status"] = "failed"
                it["error"] = str(e)[:300]
            save_batch(b)
            nb = load_batch()
            if not nb or nb.get("id") != batch_id:
                aborted = True
                break
        if aborted:
            return
        statuses = [it.get("status") for it in b["items"]]
        if all(s == "done" for s in statuses):
            b["status"] = "done"
        elif any(s == "done" for s in statuses):
            b["status"] = "partial"
        else:
            b["status"] = "failed"
        save_batch(b)
        rebuild_manifest_csv()
        return


def batch_retry():
    with _lock:
        b = load_batch()
        if not b:
            return {"ok": False, "error": "还没有导出批次"}
        if b.get("status") in ("queued", "running"):
            return {"ok": False, "error": "正在导出中，请稍候"}
        failed = [it for it in b["items"] if it.get("status") == "failed"]
        if not failed:
            return {"ok": True, "message": "没有失败的项"}
        for it in failed:
            it["status"] = "pending"
            it["error"] = None
        b["status"] = "queued"
        save_batch(b)
        start_batch_worker()
        return {"ok": True}


def batch_zip_async():
    b = load_batch()
    if not b:
        return {"ok": False, "error": "还没有导出批次"}
    if b.get("zip_status") == "running":
        return {"ok": False, "error": "正在打包 ZIP，请稍候"}
    if not any(it.get("status") == "done" for it in b["items"]):
        return {"ok": False, "error": "还没有已导出的文件可打包"}
    b["zip_status"] = "running"
    b["zip_error"] = None
    save_batch(b)
    threading.Thread(target=_do_batch_zip, args=(b["id"],), daemon=True).start()
    return {"ok": True}


def _do_batch_zip(batch_id):
    try:
        b = load_batch()
        if not b or b["id"] != batch_id:
            return
        dst_dir = Path(load_settings().get("export_dir") or EXPORTS_DIR)
        dst_dir.mkdir(parents=True, exist_ok=True)
        zp = dst_dir / (sanitize_name(b.get("label") or ("batch_" + batch_id)) + ".zip")
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_STORED) as z:
            for it in b.get("items", []):
                fp = it.get("file")
                if it.get("status") == "done" and fp and Path(fp).exists():
                    z.write(fp, arcname=Path(fp).name)
            mp = dst_dir / "manifest.csv"
            if mp.exists():
                z.write(mp, arcname="manifest.csv")
        b2 = load_batch()
        if b2 and b2["id"] == batch_id:
            b2["zip_status"] = "done"
            b2["zip_file"] = str(zp)
            save_batch(b2)
    except Exception as e:
        b2 = load_batch()
        if b2 and b2["id"] == batch_id:
            b2["zip_status"] = "failed"
            b2["zip_error"] = str(e)[:300]
            save_batch(b2)


def review_save(body):
    incoming = body.get("items") or []
    with _lock:
        b = load_batch()
        if not b:
            return {"ok": False, "error": "没有可校对的导出批次"}
        dst_dir = Path(load_settings().get("export_dir") or EXPORTS_DIR)
        dst_dir.mkdir(parents=True, exist_ok=True)
        by_key = {it["key"]: it for it in b["items"]}
        meta = exam_meta()
        for row in incoming:
            it = by_key.get(row.get("key"))
            if not it:
                continue
            f = it.setdefault("fields", {})
            for k in ("seq", "clazz", "student_id", "name"):
                if k in row:
                    f[k] = str(row.get(k) or "").strip()
            has_any = bool(f.get("name") or f.get("student_id") or f.get("seq"))
            it["match"] = "人工校对" if has_any else "待定"
            new_name = build_item_filename(it, meta)
            old_file = Path(it["file"]) if it.get("file") else None
            new_file = dst_dir / new_name
            if old_file and old_file.exists() and old_file.name != new_name:
                if new_file.exists():
                    new_file = dst_dir / (Path(new_name).stem + "_" + str(it.get("start", "")) + new_file.suffix)
                try:
                    old_file.rename(new_file)
                    it["file"] = str(new_file)
                    it["final_name"] = new_file.name
                except Exception:
                    it["final_name"] = new_name
            else:
                it["final_name"] = new_name
            if it.get("status") == "done":
                update_manifest_for_item(it, b)
        save_batch(b)
        rebuild_manifest_csv()
        return {"ok": True, "batch": b}


# ---------------------------------------------------------------- overview
_rec_state_cache = {"ts": 0.0, "data": None}


def frigate_recording_state(fr_ok=False, camera_fps=None):
    """Frigate 实际录像状态：跟踪 Frigate 最近录像片段 + 画面帧率，而不是只看本系统按钮状态。
    state: recording（正在录制）/ stopped（已停止）/ unknown（Frigate 离线或查询失败）"""
    now = time.time()
    cached = _rec_state_cache["data"]
    if cached is not None and now - _rec_state_cache["ts"] < 1.5:
        return dict(cached)
    res = {"state": "unknown", "active": False, "frigate_active": False,
           "last_segment_end": None, "last_segment_age": None, "checked_at": now}
    sess = load_session()
    phase = sess.get("phase") or "idle"
    if not fr_ok:
        res["state"] = "unknown"
    else:
        try:
            fr = frigate()
            c, body = fr.call("GET", f"/api/{CAMERA}/recordings?after={int(now - 90)}&before={int(now + 5)}",
                              timeout=6)
            if c == 200:
                segs = json.loads(body or "[]")
                ends = []
                for x in segs:
                    try:
                        ends.append(float(x.get("end_time") or x.get("start_time") or 0))
                    except Exception:
                        pass
                last = max(ends) if ends else None
                age = max(0.0, round(now - last, 1)) if last else None
                res["last_segment_end"] = last
                res["last_segment_age"] = age
                fps_ok = camera_fps is not None and camera_fps > 0
                frigate_active = bool(fps_ok and last and (now - last) <= 18)
                res["frigate_active"] = frigate_active
                if phase in ("preparing", "recording", "exporting"):
                    # 考试模式下 Frigate 应连续录像；刚开考的前 20 秒等第一段录像落盘，避免误报已停止
                    just_started = phase == "recording" and sess.get("start_at") and (now - float(sess["start_at"])) <= 20
                    active = bool(frigate_active or (just_started and fps_ok))
                    res["active"] = active
                    res["state"] = "recording" if active else "stopped"
                else:
                    res["active"] = False
                    res["state"] = "stopped"
            else:
                res["state"] = "unknown"
        except Exception as e:
            res["error"] = str(e)[:120]
            res["state"] = "unknown"
    _rec_state_cache["ts"] = now
    _rec_state_cache["data"] = res
    return dict(res)


def overview():
    s = load_settings()
    info = {
        "settings": s,
        "clock": time.time(),
        "capture": {"running": False, "pid": None},
        "mediamtx": {"listening": tcp_open(RTSP_PORT)},
        "frigate": {"ok": False, "version": None, "camera": None},
        "disk": {},
        "export_dir": s.get("export_dir"),
        "exam": {},
        "manual": {},
        "recording": {"state": "unknown", "active": False},
    }
    cam_fps = None
    try:
        if CAPTURE_PID.exists():
            pid = int(CAPTURE_PID.read_text().strip())
            info["capture"] = {"running": pid_alive(pid), "pid": pid if pid_alive(pid) else None}
    except Exception:
        pass
    try:
        du = shutil.disk_usage(str(MEDIA_DIR if MEDIA_DIR.exists() else ROOT))
        gb = 1024 ** 3
        info["disk"] = {"total_gb": round(du.total / gb, 1), "free_gb": round(du.free / gb, 1),
                        "used_pct": round(du.used / du.total * 100, 1)}
    except Exception:
        pass
    try:
        fr = Frigate(s["frigate"])
        code, ver = fr.call("GET", "/api/version", timeout=6)
        if code == 200:
            info["frigate"]["ok"] = True
            info["frigate"]["version"] = ver.strip().strip('"')
            c2, sb = fr.call("GET", "/api/stats", timeout=8)
            if c2 == 200:
                stats = json.loads(sb)
                cam = stats.get("cameras", {}).get(CAMERA, {})
                info["frigate"]["camera"] = {
                    "camera_fps": cam.get("camera_fps"),
                    "detection_fps": cam.get("detection_fps"),
                    "detection_enabled": cam.get("detection_enabled"),
                    "pid": cam.get("pid"),
                }
                cam_fps = cam.get("camera_fps")
            c3, eb = fr.call("GET", "/api/exports", timeout=8)
            if c3 == 200:
                try:
                    items = json.loads(eb or "[]")
                    info["frigate"]["exports_active"] = [e for e in items if e.get("in_progress")]
                    info["export_jobs"] = [{"id": e.get("id"), "name": e.get("name"),
                                            "in_progress": e.get("in_progress")} for e in items[-10:]]
                except Exception:
                    info["frigate"]["exports_active"] = []
                    info["export_jobs"] = []
    except Exception as e:
        info["frigate"]["error"] = str(e)
    try:
        dst = Path(s.get("export_dir") or EXPORTS_DIR)
        files = []
        if dst.exists():
            for f in sorted(dst.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if f.is_file():
                    st_ = f.stat()
                    files.append({"name": f.name, "size_mb": round(st_.st_size / 1024 / 1024, 1),
                                  "mtime": datetime.fromtimestamp(st_.st_mtime).strftime("%m-%d %H:%M:%S")})
        info["exports"] = files[:50]
        info["export_dir_exists"] = dst.exists()
    except Exception:
        info["exports"] = []
    if "export_jobs" not in info:
        info["export_jobs"] = []
    try:
        info["exam"] = exam_status()
    except Exception as e:
        info["exam"] = {"phase": "idle", "error": str(e), "segments": []}
    try:
        info["manual"] = manual_record_status()
    except Exception as e:
        info["manual"] = {"state": "idle", "error": str(e)}
    try:
        info["recording"] = frigate_recording_state(info["frigate"].get("ok"), cam_fps)
    except Exception as e:
        info["recording"] = {"state": "unknown", "active": False, "error": str(e)}
    return info


# ---------------------------------------------------------------- misc
def open_folder(path):
    """跨平台打开文件夹"""
    try:
        if IS_WIN:
            os.startfile(path)
        elif IS_MAC:
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


# ---------------------------------------------------------------- http server
class Handler(BaseHTTPRequestHandler):
    server_version = "FrigateExamCtl/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    # ---- GET ----
    def do_GET(self):
        try:
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                f = APP_DIR / "index.html"
                self._send(200, f.read_bytes(), "text/html; charset=utf-8")
                return
            if path == "/api/overview":
                self._json(overview())
                return
            if path == "/api/cameras":
                force = "force=1" in self.path
                self._json(enumerate_cameras(force=force))
                return
            if path == "/api/snapshot":
                fr = frigate()
                code, data = fr.call("GET", f"/api/{CAMERA}/latest.jpg", timeout=8, raw=True)
                if code == 200 and isinstance(data, (bytes, bytearray)) and len(data) > 500:
                    self._send(200, bytes(data), "image/jpeg")
                else:
                    self._send(204, b"", "image/jpeg")
                return
            if path == "/api/exam/status":
                self._json(exam_status())
                return
            if path == "/api/manual_record/status":
                self._json(manual_record_status())
                return
            if path == "/api/account/status":
                self._json(account_status())
                return
            if path == "/api/account/exam-info":
                self._json(account_exam_info())
                return
            if path == "/review":
                f = APP_DIR / "review.html"
                if f.exists():
                    self._send(200, f.read_bytes(), "text/html; charset=utf-8")
                else:
                    self._send(404, "review page missing", "text/plain; charset=utf-8")
                return
            if path == "/api/roster":
                self._json({"meta": exam_meta(), "students": load_roster().get("students", []),
                            "source_name": load_roster().get("source_name", "")})
                return
            if path == "/api/roster/template":
                csv_txt = "序号,班级,学号,姓名\r\n1,24音乐1班,2024001,张三\r\n2,24音乐1班,2024002,李四\r\n"
                body = ("\ufeff" + csv_txt).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="kaoxu_template.csv"')
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except Exception:
                    pass
                return
            if path == "/api/manual":
                s = load_settings()
                default_dir = str(Path(s.get("export_dir") or EXPORTS_DIR) / "manual")
                self._json({"assets": load_manual(), "dir": s.get("manual_dir", ""),
                            "default_dir": default_dir})
                return
            if path == "/api/batch":
                self._json({"batch": load_batch()})
                return
            if path == "/api/review":
                self._json({"batch": load_batch(), "meta": exam_meta(),
                            "roster": load_roster().get("students", [])})
                return
            if path == "/api/exports":
                s = load_settings()
                dst = Path(s.get("export_dir") or EXPORTS_DIR)
                files = []
                if dst.exists():
                    for f in dst.iterdir():
                        if f.is_file():
                            files.append((f, f.name))
                        elif f.is_dir() and f.name == "manual":
                            for mf in f.iterdir():
                                if mf.is_file() and mf.suffix.lower() in VIDEO_EXTS:
                                    files.append((mf, "manual/" + mf.name))
                files.sort(key=lambda x: x[0].stat().st_mtime, reverse=True)
                out_files = []
                for f, display in files:
                    out_files.append({"name": display,
                                      "size_mb": round(f.stat().st_size / 1048576, 1),
                                      "mtime": datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")})
                self._json({"dir": str(dst), "files": out_files})
                return
            if path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
                return
            self._send(404, "not found", "text/plain; charset=utf-8")
        except Exception:
            self._json({"ok": False, "error": traceback.format_exc()[-800:]}, 500)

    # ---- POST ----
    def do_POST(self):
        try:
            path = self.path.split("?")[0]
            body = self._body()
            if path == "/api/apply":
                self._json(self._apply(body))
                return
            if path == "/api/exam/start":
                self._json(start_exam())
                return
            if path == "/api/exam/stop":
                self._json(stop_exam())
                return
            if path == "/api/manual_record/start":
                self._json(start_manual_record())
                return
            if path == "/api/manual_record/stop":
                self._json(stop_manual_record())
                return
            if path == "/api/account/login":
                self._json(account_login(body))
                return
            if path == "/api/account/logout":
                self._json(account_logout())
                return
            if path == "/api/account/exam-info":
                self._json(account_exam_info(body))
                return
            if path == "/api/capture/start":
                if session_exam_mode():
                    self._json({"ok": False, "message": "考试模式下采集由考试控制"})
                    return
                ok, msg = start_capture()
                self._json({"ok": ok, "message": msg})
                return
            if path == "/api/capture/stop":
                if load_session().get("phase") == "recording":
                    self._json({"ok": False, "message": "考试进行中，请用「停止考试」"})
                    return
                stop_capture()
                self._json({"ok": True, "message": "采集已停止"})
                return
            if path == "/api/export":
                self._json(self._export(body))
                return
            if path == "/api/open-folder":
                s = load_settings()
                dst = Path(s.get("export_dir") or EXPORTS_DIR)
                dst.mkdir(parents=True, exist_ok=True)
                open_folder(str(dst))
                self._json({"ok": True})
                return
            if path == "/api/roster":
                try:
                    fn = str(body.get("filename") or "考序表.csv")
                    raw = base64.b64decode(body.get("content_b64") or "")
                    students = parse_roster_bytes(raw)
                    save_roster({"students": students, "source_name": fn, "updated": time.time()})
                    self._json({"ok": True, "count": len(students), "students": students[:5],
                                "source_name": fn})
                except Exception as e:
                    self._json({"ok": False, "error": str(e)[:300]})
                return
            if path == "/api/exam_meta":
                save_exam_meta(body)
                self._json({"ok": True, "meta": exam_meta()})
                return
            if path == "/api/manual/scan":
                if body.get("clear"):
                    save_manual([], "")
                    self._json({"ok": True, "assets": [], "count": 0})
                    return
                d = str(body.get("dir") or "").strip()
                if not d:
                    self._json({"ok": False, "error": "请填写手动素材文件夹路径"})
                    return
                self._json(scan_manual_dir(d))
                return
            if path == "/api/batch/create":
                self._json(batch_create(body))
                return
            if path == "/api/batch/retry":
                self._json(batch_retry())
                return
            if path == "/api/batch/zip":
                self._json(batch_zip_async())
                return
            if path == "/api/review":
                self._json(review_save(body))
                return
            self._send(404, "not found", "text/plain; charset=utf-8")
        except Exception:
            self._json({"ok": False, "error": traceback.format_exc()[-800:]}, 500)

    def _apply(self, body):
        s = load_settings()
        if body.get("restart_capture", True) and load_session().get("phase") in ("preparing", "recording", "exporting"):
            # 只有改导出目录时允许，其余（会重启采集/改分辨率）考试期间拒绝
            only_dir = set(body.keys()) <= {"export_dir", "restart_capture"}
            if not only_dir:
                return {"ok": False, "error": "考试进行中，不能修改拍摄设置" }
        for k in ("video_device", "audio_device", "input_codec"):
            if k in body:
                s[k] = body[k]
        for k in ("width", "height", "fps"):
            if k in body:
                s[k] = int(body[k])
        if "bitrate_mbps" in body:
            s["bitrate_mbps"] = float(body["bitrate_mbps"])
        if "audio_enabled" in body:
            s["audio_enabled"] = bool(body["audio_enabled"])
        if body.get("export_dir"):
            try:
                d = Path(body["export_dir"])
                d.mkdir(parents=True, exist_ok=True)
                s["export_dir"] = str(d)
            except Exception as e:
                return {"ok": False, "error": f"导出路径不可用: {e}"}
        save_settings(s)

        steps = []
        # 1) 若检测分辨率变了，更新 frigate 配置并重启
        old_cfg = CONFIG_YAML.read_text(encoding="utf-8") if CONFIG_YAML.exists() else ""
        new_cfg = render_config(s)
        if old_cfg != new_cfg:
            ok, msg = sync_frigate_config(s, restart=True)
            steps.append(msg)
            if not ok:
                return {"ok": False, "error": msg}
        # 2) 重启采集
        if body.get("restart_capture", True):
            ok, msg = start_capture(s)
            steps.append(msg)
            if not ok:
                return {"ok": False, "error": msg}
        return {"ok": True, "steps": steps, "settings": s}

    def _export(self, body):
        try:
            start = int(body.get("start"))
            end = int(body.get("end"))
        except Exception:
            return {"ok": False, "error": "时间范围无效"}
        if end <= start:
            return {"ok": False, "error": "结束时间必须晚于开始时间"}
        name = (body.get("name") or "考试录像").strip()
        name = re.sub(r'[\\/:*?"<>|]+', "_", name) or "考试录像"
        fr = frigate()
        code, resp = fr.call("POST", f"/api/export/{CAMERA}/start/{start}/end/{end}",
                             {"source": "recordings", "name": name}, timeout=60)
        if code in (200, 202):
            return {"ok": True, "response": resp}
        return {"ok": False, "error": f"Frigate 返回 {code}: {resp[:300]}"}


def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "server.pid").write_text(str(os.getpid()))
    threading.Thread(target=export_watcher, daemon=True).start()
    threading.Thread(target=enum_watcher, daemon=True).start()
    try:
        cur_b = load_batch()
        if cur_b and cur_b.get("status") in ("queued", "running"):
            start_batch_worker()   # 断点续跑：重启后自动接着导出未完成/失败的批次
    except Exception:
        pass
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"[frigate-exam] listening http://127.0.0.1:{PORT}")
    srv.serve_forever()


if __name__ == "__main__":
    main()