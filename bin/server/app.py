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
import hashlib
import html
import io
import json
import os
import re
import shutil
import signal
import socket
import ssl
import stat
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
PROJECT_ROOT = ROOT.parent                      # 仓库根目录
TOOLS = ROOT / "tools"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import log_paths  # noqa: E402
log_paths.ensure_log_dirs()
log_paths.migrate_legacy_logs()


def ensure_docker_path():
    """补上 Docker Desktop / Kiri 的 CLI 安装路径（默认可能不在 PATH 里）。"""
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
    def _linux_prefer_system(name, fallback_names):
        # Linux 桌面发行版自带的完整 FFmpeg 通常支持 PulseAudio 输入与 VAAPI 硬件编码；
        # 便携静态版缺少 pulse 输入/VAAPI，因此有系统版时优先系统版，缺失时回退便携版。
        cand = shutil.which(name)
        if cand:
            try:
                if Path(cand).resolve() != (TOOLS / name).resolve():
                    return cand
            except Exception:
                return cand
        return find_tool(*fallback_names)

    FFMPEG = _linux_prefer_system("ffmpeg", ("ffmpeg", "ffmpeg-linux"))
    FFPROBE = _linux_prefer_system("ffprobe", ("ffprobe", "ffprobe-linux"))
    MEDIAMTX = find_tool("mediamtx", "mediamtx-linux-amd64")


def _bin_exists(path):
    p = Path(path)
    return p.exists() and (IS_WIN or os.access(p, os.X_OK))
CONF_DIR = ROOT / "data" / "config"
CONFIG_YAML = CONF_DIR / "config.yaml"
MEDIAMTX_YML = CONF_DIR / "mediamtx.yml"
MEDIA_DIR = ROOT / "recordings"
EXPORTS_DIR = ROOT / "exports"
APP_DIR = ROOT / "frontend"
DATA_DIR = ROOT / "data"
ACCOUNT_FILE = DATA_DIR / "account.json"
SERVER_BOOT_TS = int(time.time())   # 本次启动时间：启动前遗留的 Frigate 导出不再算本次已保存录像

# 预留开关：后续接入服务端下发操作员账号、考场信息与人员名单；默认不启用
ACCOUNT_FEATURE_ENABLED = False
SETTINGS_FILE = DATA_DIR / "settings.json"
STATE_FILE = DATA_DIR / "export_state.json"
AUTO_STATE_FILE = DATA_DIR / "auto_candidates.json"
AUTO_DIR_NAME = "考生逐人保存"
SESSION_FILE = DATA_DIR / "exam_session.json"
ROSTER_FILE = DATA_DIR / "roster.json"
HISTORY_FILE = DATA_DIR / "sessions_history.json"
BATCH_FILE = DATA_DIR / "batch.json"
MANUAL_FILE = DATA_DIR / "manual_assets.json"
MANUAL_REC_FILE = DATA_DIR / "manual_record.json"
MANIFEST_RECORDS = DATA_DIR / "manifest_records.json"
UPDATE_STATUS_FILE = DATA_DIR / "update_status.json"
SELFCHECK_DIR = DATA_DIR / "selfcheck"
SELFCHECK_FILE = SELFCHECK_DIR / "test.mp4"
SELFCHECK_RESULT = SELFCHECK_DIR / "result.json"
CAPTURE_LOG = log_paths.get_path("capture", "capture.log")
CAPTURE_PREV_LOG = log_paths.get_path("capture", "capture.prev.log")
MEDIAMTX_LOG = log_paths.get_path("mediamtx", "mediamtx.log")
MFCAP_BUILD_LOG = log_paths.get_path("capture", "mfcap_build.log")
FRIGATE_WATCHDOG_LOG = log_paths.get_path("python", "frigate_watchdog.log")
AUTO_SAVE_LOG = log_paths.get_path("python", "auto_save.log")
UPDATE_LOG = log_paths.get_path("startup", "update.log")
CAPTURE_STATUS_FILE = DATA_DIR / "capture_status.json"
CAPTURE_PID = DATA_DIR / "capture.pid"
MF_PID = DATA_DIR / "mfcap.pid"
MEDIAMTX_PID = DATA_DIR / "mediamtx.pid"
PORT = int(os.environ.get("EXAM_PORT", "8899"))
CAMERA = "exam"
RTSP_PORT = 18554
RTSP_URL = f"rtsp://127.0.0.1:{RTSP_PORT}/{CAMERA}"
# 无物理摄像头的云主机/CI 验收：设置 EXAM_FAKE_CAMERA=1 后使用 lavfi 合成音视频流，
# 仍走 FFmpeg → MediaMTX → Frigate 的真实采集/录制/导出链路；生产环境不设置该变量。
FAKE_CAMERA = os.environ.get("EXAM_FAKE_CAMERA") in ("1", "true", "True")
# 容器为 host 网络或 rootless 时可通过该变量覆盖 Frigate 访问宿主机 RTSP 的地址
FRIGATE_RTSP_HOST = os.environ.get("EXAM_FRIGATE_RTSP_HOST", "host.docker.internal")
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0

DEFAULT_SETTINGS = {
    "video_device": "",
    "width": 1280,
    "height": 720,
    "fps": 30,
    "input_codec": "",
    "bitrate_mbps": 8,
    "encoder_mode": "auto",
    "last_encoder": "",
    "audio_enabled": True,
    "audio_device": "",
    "export_dir": str(EXPORTS_DIR),
    "exam_room": "",
    "exam_session": "",
    "manual_dir": "",
    "operator_name": "",
    "low_disk_gb": 2.0,
    "frigate": {
        "url": "https://localhost:8971",
        "username": "admin",
        "password": "admin12345678",
    },
}
if FAKE_CAMERA:
    DEFAULT_SETTINGS.update({
        "video_device": "fake",
        "audio_device": "fake",
        "audio_enabled": True,
        "width": 1280,
        "height": 720,
        "fps": 15,
        "bitrate_mbps": 2,
    })

_lock = threading.RLock()
_capture_desired = False
_capture_watchdog_busy = False
_capture_restart_attempts = 0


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
    try:
        if not MEDIAMTX.exists():
            return False
    except Exception:
        pass
    log = open(MEDIAMTX_LOG, "ab")
    p = subprocess.Popen(
        [str(MEDIAMTX), str(MEDIAMTX_YML)],
        stdout=log, stderr=log, cwd=str(ROOT),
        creationflags=CREATE_NO_WINDOW,
    )
    log.close()
    MEDIAMTX_PID.write_text(str(p.pid))
    for _ in range(30):
        time.sleep(0.25)
        if p.poll() is not None:
            try:
                MEDIAMTX_PID.unlink(missing_ok=True)
            except Exception:
                pass
            return False
        if tcp_open(RTSP_PORT):
            return True
    # 超时未监听：清理本次拉起的进程，避免残留僵尸进程
    kill_pid_file(MEDIAMTX_PID)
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


_encoders_cache = None


def available_ffmpeg_encoders():
    """缓存当前 ffmpeg 支持的编码器列表。"""
    global _encoders_cache
    if _encoders_cache is not None:
        return set(_encoders_cache)
    found = set()
    try:
        out = subprocess.run([str(FFMPEG), "-hide_banner", "-encoders"],
                             capture_output=True, text=True, errors="replace",
                             timeout=10, creationflags=CREATE_NO_WINDOW)
        for line in (out.stdout or "").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].startswith("V"):
                found.add(parts[1])
    except Exception:
        pass
    _encoders_cache = found
    return set(found)


def hardware_encoder_candidates():
    """按平台返回可用硬件 H.264 编码器优先级列表。"""
    encs = available_ffmpeg_encoders()
    out = []
    if IS_WIN:
        for name in ("h264_nvenc", "h264_qsv", "h264_amf"):
            if name in encs:
                out.append(name)
    elif IS_MAC:
        if "h264_videotoolbox" in encs:
            out.append("h264_videotoolbox")
    else:
        if vaapi_available() and "h264_vaapi" in encs:
            out.append("h264_vaapi")
        for name in ("h264_nvenc", "h264_qsv"):
            if name in encs:
                out.append(name)
    return out


def capture_encoder_candidates(st):
    """返回本次采集尝试的编码器顺序：auto=硬件优先+软件回退，hardware=仅硬件，software=手动降级。"""
    mode = str((st or {}).get("encoder_mode") or "auto").strip().lower()
    hw = hardware_encoder_candidates()
    if mode == "software":
        return ["libx264"]
    if mode == "hardware":
        return hw
    plan = []
    for enc in hw + ["libx264"]:
        if enc not in plan:
            plan.append(enc)
    return plan


def build_capture_args(st, encoder=None, default_format=False, with_audio=None, mf_size=None):
    """按平台生成采集参数（Windows: dshow 或 Media Foundation 桥 / Linux: v4l2 / macOS: avfoundation）。

    default_format=True 时不强制分辨率/帧率/像素格式，交给设备默认值，
    用于外接采集卡/相机不支持所选格式时的兼容回退。
    Windows 上视频与麦克风拆成两个输入，避免复合 USB 摄像头（如 DEMO1）
    在同一图里连接音视频引脚时报 RenderStream 失败。
    mf_size=(w,h) 时视频来源为 mfcap.exe 通过 stdin 送来的 NV12 原始帧，
    麦克风仍由 FFmpeg 单独打开，输出仍推送到 MediaMTX。
    """
    ff = str(FFMPEG)
    w, h = int(st["width"]), int(st["height"])
    fps = int(st.get("fps", 30))
    codec = (st.get("input_codec") or "").lower()
    want_audio = bool(st.get("audio_enabled") and st.get("audio_device"))
    if with_audio is None:
        with_audio = want_audio
    audio_dev = st.get("audio_device") if with_audio else None
    if not encoder:
        plan = capture_encoder_candidates(st)
        encoder = plan[0] if plan else "libx264"

    args = [ff, "-hide_banner", "-loglevel", "warning"]
    if not (IS_WIN and mf_size):
        args += ["-nostdin"]
    use_vaapi = (encoder == "h264_vaapi")
    if use_vaapi:
        args += ["-vaapi_device", "/dev/dri/renderD128"]
    has_audio = bool(audio_dev)

    if FAKE_CAMERA and str(st.get("video_device")) == "fake":
        # 合成测试源：仍通过 FFmpeg 推 RTSP 到 MediaMTX，后续采集/录制/导出链路与真实摄像头一致
        args += ["-re", "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate={fps}"]
        if audio_dev:
            args += ["-re", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
            args += ["-map", "0:v:0", "-map", "1:a:0"]
    elif IS_WIN and mf_size:
        mw, mh = int(mf_size[0]), int(mf_size[1])
        # 提高输入线程队列：默认 8 帧（约 0.27 秒）在编码器/音频输入抖动时会
        # 反压到 mfcap 的 stdout，导致取帧回调被阻塞甚至采集进程退出。
        args += ["-thread_queue_size", "64",
                 "-f", "rawvideo", "-pix_fmt", "nv12",
                 "-video_size", f"{mw}x{mh}", "-framerate", str(fps), "-i", "pipe:0"]
        if audio_dev:
            args += ["-thread_queue_size", "1024",
                     "-f", "dshow", "-rtbufsize", "64M", "-i", f"audio={audio_dev}"]
            args += ["-map", "0:v:0", "-map", "1:a:0"]
    elif IS_WIN:
        args += ["-f", "dshow", "-rtbufsize", "512M"]
        if not default_format:
            if codec in ("mjpeg", "mjpg"):
                args += ["-vcodec", "mjpeg"]
            args += ["-video_size", f"{w}x{h}", "-framerate", str(fps)]
        args += ["-i", f"video={st['video_device']}"]
        if audio_dev:
            args += ["-f", "dshow", "-rtbufsize", "64M", "-i", f"audio={audio_dev}"]
            args += ["-map", "0:v:0", "-map", "1:a:0"]
    elif IS_MAC:
        args += ["-f", "avfoundation"]
        if not default_format:
            args += ["-framerate", str(fps), "-video_size", f"{w}x{h}", "-pix_fmt", "nv12"]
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
    rate_args = ["-b:v", bitrate, "-maxrate", maxrate, "-bufsize", bufsize, "-g", str(fps)]
    if encoder == "h264_vaapi":
        args += ["-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi"] + rate_args
    elif encoder == "h264_videotoolbox":
        # macOS VideoToolbox 硬件编码，降低 CPU 占用，避免 Frigate 重启时采集被饿死
        args += ["-c:v", "h264_videotoolbox", "-realtime", "1", "-allow_sw", "1",
                 "-profile:v", "high"] + rate_args
    elif encoder == "h264_nvenc":
        args += ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "ll",
                 "-profile:v", "high", "-pix_fmt", "yuv420p"] + rate_args
    elif encoder == "h264_qsv":
        args += ["-c:v", "h264_qsv", "-preset", "veryfast",
                 "-profile:v", "high", "-pix_fmt", "nv12"] + rate_args
    elif encoder == "h264_amf":
        args += ["-c:v", "h264_amf", "-quality", "speed",
                 "-profile:v", "high", "-pix_fmt", "yuv420p"] + rate_args
    else:
        args += ["-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency",
                 "-profile:v", "high", "-pix_fmt", "yuv420p"] + rate_args
    if has_audio:
        if (IS_WIN and mf_size) or IS_MAC:
            # 麦克风时间戳有抖动（Windows DirectShow / macOS avfoundation），重采样后按
            # 采样序号重排 PTS，避免 Frigate 拉流时 AAC 包时间戳倒退导致 10 秒录像中断重启。
            args += ["-af", "aresample=48000:async=1,asetpts=N/SR/TB"]
        args += ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
    else:
        args += ["-an"]
    args += ["-f", "rtsp", "-rtsp_transport", "tcp", RTSP_URL]
    return args


def _save_capture_status(**kw):
    try:
        data = {"ts": time.time()}
        data.update(kw)
        CAPTURE_STATUS_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def load_capture_status():
    try:
        if CAPTURE_STATUS_FILE.exists():
            data = json.loads(CAPTURE_STATUS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _rotate_capture_log():
    """每次重启采集前保留上一份采集日志，方便事后定位采集掉线原因。"""
    try:
        if CAPTURE_LOG.exists() and CAPTURE_LOG.stat().st_size > 0:
            shutil.copy2(str(CAPTURE_LOG), str(CAPTURE_PREV_LOG))
    except Exception:
        pass


def _mediamtx_log_pos():
    try:
        return MEDIAMTX_LOG.stat().st_size
    except Exception:
        return 0


def _read_from(path, pos):
    try:
        with open(path, "rb") as f:
            f.seek(pos)
            return f.read().decode("utf-8", "replace")
    except Exception:
        return ""


def _wait_capture_publishing(p, log_pos, timeout=10.0):
    """确认 FFmpeg 已真正推流到 MediaMTX 的 exam 路径，而不只是进程还活着。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if p.poll() is not None:
            return False
        try:
            with open(MEDIAMTX_LOG, "rb") as f:
                f.seek(log_pos)
                chunk = f.read().decode("utf-8", "replace")
            if "is publishing to path 'exam'" in chunk:
                return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def _friendly_capture_error(raw):
    """把 FFmpeg/DirectShow 的英文报错压成用户能照着处理的短句。"""
    low = (raw or "").lower()
    if "could not find video device" in low:
        return "找不到所选摄像头，请重新插拔 USB 后点「重新识别」再选择"
    if "could not find audio device" in low:
        return "找不到所选麦克风，请更换麦克风或关闭录音开关"
    if "renderstream" in low or "connect pins" in low or "pin" in low:
        return "摄像头打不开（DirectShow 引脚连接失败），请重新插拔摄像头或换一个 USB 口后再试"
    if "device is busy" in low or "already in use" in low:
        return "摄像头正被其他程序占用，请关闭相机/会议/OBS 等程序后重试"
    if "bindtoobject" in low:
        return "摄像头设备连接不稳定，请重新插拔 USB 后重试"
    if "real-time buffer" in low:
        return "摄像头画面读取超时，请换 USB 口或降低分辨率后重试"
    if "permission" in low or "access is denied" in low:
        return "系统拒绝访问摄像头，请在 Windows 隐私设置中允许摄像头访问"
    if "aist" in low or "pcm_s16le" in low or "could not find audio" in low:
        return "麦克风打开失败，已自动尝试仅采集画面；如仍失败请在设备设置关闭录音或更换麦克风"
    raw = " ".join((raw or "").split())
    # 报错通常以 "mfcap: opened ..." 开头，真正的 FFmpeg 错误在最后；保留末尾才看得到原因。
    return raw[-260:] if raw else "未知错误"


def _probe_rtsp_video_ready(timeout=15.0):
    """确认 MediaMTX 上真的能读到带分辨率的视频流（避免仅“已发布”但 0 帧的假成功）。"""
    if not _bin_exists(FFPROBE):
        return True
    cmd = [str(FFPROBE), "-v", "error", "-rtsp_transport", "tcp", "-select_streams", "v:0",
           "-show_entries", "stream=codec_name,width,height", "-of", "json", RTSP_URL]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           creationflags=CREATE_NO_WINDOW)
        if r.returncode != 0:
            return False
        data = json.loads((r.stdout or b"{}").decode("utf-8", "replace") or "{}")
        for s in data.get("streams") or []:
            if int(s.get("width") or 0) > 0 and int(s.get("height") or 0) > 0:
                return True
    except Exception:
        pass
    return False


MF_HELPER_SRC = ROOT / "mfcap.cs"
MF_HELPER_EXE = TOOLS / "mfcap.exe"


def ensure_mf_helper():
    """Windows：按需用系统 csc + WinMetadata 动态编译 Media Foundation 采集桥 mfcap.exe。"""
    if not IS_WIN:
        return None
    src = MF_HELPER_SRC
    exe = MF_HELPER_EXE
    try:
        if exe.exists() and src.exists() and exe.stat().st_size > 1000 \
                and exe.stat().st_mtime >= src.stat().st_mtime:
            return str(exe)
        if not src.exists():
            return None
        win = Path(os.environ.get("WINDIR", r"C:\Windows"))
        csc = win / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
        if not csc.exists():
            csc = win / "Microsoft.NET" / "Framework" / "v4.0.30319" / "csc.exe"
        winmd_dir = win / "System32" / "WinMetadata"
        if not csc.exists() or not winmd_dir.exists():
            return None
        fw = csc.parent
        refs = ["/r:" + str(fw / "System.Runtime.dll"),
                "/r:" + str(fw / "System.Runtime.InteropServices.WindowsRuntime.dll")]
        refs += ["/r:" + str(p) for p in sorted(winmd_dir.glob("*.winmd"))]
        TOOLS.mkdir(parents=True, exist_ok=True)
        tmp = TOOLS / "mfcap.build.exe"
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        cmd = [str(csc), "/nologo", "/optimize+", "/target:exe",
               "/out:" + str(tmp)] + refs + [str(src)]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=90, cwd=str(ROOT),
                           creationflags=CREATE_NO_WINDOW)
        if r.returncode != 0 or not tmp.exists():
            try:
                MFCAP_BUILD_LOG.write_text(
                    (r.stdout or "") + "\n" + (r.stderr or ""), encoding="utf-8")
            except Exception:
                pass
            return None
        os.replace(str(tmp), str(exe))
        return str(exe)
    except Exception:
        return None


def _mfcap_probe(helper, device, width, height):
    try:
        r = subprocess.run([helper, "--probe", "--device", str(device),
                            "--width", str(width), "--height", str(height)],
                           capture_output=True, timeout=25,
                           creationflags=CREATE_NO_WINDOW)
        out = (r.stdout or b"").decode("utf-8", "replace")
        m = re.search(r"MFSIZE\s+(\d+)\s+(\d+)", out)
        if r.returncode == 0 and m:
            return int(m.group(1)), int(m.group(2)), ""
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        return None, None, (err or out.strip() or ("rc=%d" % r.returncode))[-240:]
    except Exception as e:  # noqa: BLE001
        return None, None, str(e)[:200]


def start_capture_mf(st, plan, want_audio, bad_encoders=None):
    """Windows 兼容采集：Media Foundation(mfcap.exe) -> NV12 pipe -> FFmpeg -> MediaMTX。

    不再先跑 --probe 再真正打开摄像头：对 DEMO1 这类复合 USB 摄像头，
    连续两次打开/释放设备容易让 Windows 重新枚举 USB，表现为设备掉线。
    改为只启动一次 mfcap，由它通过 stderr 的第一行 MFSIZE 回报实际尺寸。
    """
    helper = ensure_mf_helper()
    if not helper:
        return False, "Media Foundation 兼容采集不可用（mfcap 编译失败）"
    profiles = [True, False] if want_audio else [False]
    bad = set(bad_encoders or ())
    last = ""
    enc_keys = ("nvenc", "nvcuda", "qsv", "mfx", "amf", "d3d11", "cuda",
                "unknown encoder", "error while opening encoder")
    for use_audio in profiles:
        for idx, enc in enumerate(plan):
            if enc in bad:
                continue
            stop_capture(disable_watchdog=False)
            time.sleep(0.3)
            log_pos = _mediamtx_log_pos()
            try:
                _rotate_capture_log()
                mf_err = open(CAPTURE_LOG, "wb")
                mf = subprocess.Popen(
                    [helper, "--device", str(st.get("video_device")),
                     "--width", str(int(st.get("width", 1920))),
                     "--height", str(int(st.get("height", 1080)))],
                    stdout=subprocess.PIPE, stderr=mf_err, cwd=str(ROOT),
                    creationflags=CREATE_NO_WINDOW)
                MF_PID.write_text(str(mf.pid))
            except Exception as e:  # noqa: BLE001
                try:
                    mf_err.close()
                except Exception:
                    pass
                stop_capture(disable_watchdog=False)
                return False, "mfcap 启动失败：" + str(e)[:160]
            finally:
                try:
                    mf_err.close()
                except Exception:
                    pass
            # 等 mfcap 打开设备并报告实际选中的 NV12 尺寸；最多 20 秒。
            mw = mh = None
            deadline = time.time() + 20.0
            while time.time() < deadline:
                try:
                    head = CAPTURE_LOG.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    head = ""
                m = re.search(r"MFSIZE\s+(\d+)\s+(\d+)", head)
                if m:
                    mw, mh = int(m.group(1)), int(m.group(2))
                    break
                if mf.poll() is not None:
                    break
                time.sleep(0.2)
            if not mw or not mh:
                tail = read_log_tail(CAPTURE_LOG, 8)
                stop_capture(disable_watchdog=False)
                return False, "Media Foundation 打开摄像头失败：" + _friendly_capture_error(tail)
            args = build_capture_args(st, encoder=enc, with_audio=use_audio, mf_size=(mw, mh))
            ff_err = open(CAPTURE_LOG, "ab")
            try:
                p = subprocess.Popen(args, stdin=mf.stdout, stdout=subprocess.DEVNULL,
                                     stderr=ff_err, cwd=str(ROOT),
                                     creationflags=CREATE_NO_WINDOW)
            except Exception as e:  # noqa: BLE001
                ff_err.close()
                stop_capture(disable_watchdog=False)
                return False, "ffmpeg 启动失败：" + str(e)[:160]
            ff_err.close()
            try:
                mf.stdout.close()
            except Exception:
                pass
            CAPTURE_PID.write_text(str(p.pid))
            published = _wait_capture_publishing(p, log_pos, timeout=30.0 if IS_MAC else 12.0)
            ready = published and p.poll() is None and mf.poll() is None and _probe_rtsp_video_ready(timeout=15.0)
            if ready and p.poll() is None and mf.poll() is None:
                if str(st.get("last_encoder") or "") != enc:
                    st["last_encoder"] = enc
                    try:
                        save_settings(st)
                    except Exception:
                        pass
                warning = ""
                if want_audio and not use_audio:
                    warning = "麦克风不可用，已自动改为仅采集画面；请更换麦克风或在设备设置关闭录音"
                msg = (f"采集已启动 (pid {p.pid}，编码 {enc}，"
                       f"Media Foundation 兼容采集 {mw}x{mh})" + ("（" + warning + "）" if warning else ""))
                _save_capture_status(ok=True, warning=warning, encoder=enc,
                                     source="mf", size=[mw, mh])
                global _capture_desired, _capture_restart_attempts
                _capture_desired = True
                _capture_restart_attempts = 0
                return True, msg
            tail = read_log_tail(CAPTURE_LOG, 8)
            low = (tail or "").lower()
            last = f"{enc}: {tail}"
            # 只有 mfcap 自身报错/取帧超时才直接判 Media Foundation 失败；
            # 日志里正常出现 “mfcap: opened ...” 不代表 mfcap 失败，FFmpeg 可能只是
            # 打不开麦克风，必须继续尝试下一档 use_audio=False（仅采集画面）。
            mf_fatal = bool(re.search(
                r"mfcap (error|fatal):|timeout waiting for camera frame", low))
            stop_capture(disable_watchdog=False)
            if mf_fatal:
                return False, "Media Foundation 采集失败：" + _friendly_capture_error(tail)
            if any(k in low for k in enc_keys):
                bad.add(enc)
                continue
            break
    return False, "采集进程启动后未能输出视频帧：" + last


def start_capture(st=None):
    with _lock:
        st = st or load_settings()
        if not st.get("video_device"):
            msg = "尚未选择摄像头"
            _save_capture_status(ok=False, error=msg)
            return False, msg
        if not _bin_exists(FFMPEG):
            msg = f"找不到 ffmpeg（{FFMPEG}）"
            _save_capture_status(ok=False, error=msg)
            return False, msg
        if not _bin_exists(MEDIAMTX):
            msg = f"找不到 mediamtx（{MEDIAMTX}）"
            _save_capture_status(ok=False, error=msg)
            return False, msg
        if not ensure_mediamtx():
            msg = "mediamtx 启动失败（RTSP 端口未监听）"
            _save_capture_status(ok=False, error=msg)
            return False, msg
        plan = capture_encoder_candidates(st)
        if not plan:
            msg = "当前设置为仅硬件编码，但未检测到可用硬件编码器；请改为「自动」或「软件编码」"
            _save_capture_status(ok=False, error=msg)
            return False, msg

        want_audio = bool(st.get("audio_enabled") and st.get("audio_device"))
        mf_err = ""
        if IS_WIN:
            # Windows 优先走 Media Foundation 采集桥：比 DirectShow 稳（DEMO1 等复合 USB 摄像头
            # 在 dshow 下经常 RenderStream / BindToObject 失败），采集结果仍由 FFmpeg 推给 MediaMTX。
            for mf_try in range(2):
                mf_ok, mf_msg = start_capture_mf(st, plan, want_audio)
                if mf_ok:
                    return True, mf_msg
                mf_err = mf_msg
                low_msg = str(mf_msg).lower()
                if mf_try == 0 and ("timeout" in low_msg or "超时" in str(mf_msg)):
                    stop_capture(disable_watchdog=False)
                    time.sleep(1.5)
                    continue
                break
        # 依次尝试的采集组合：保持用户设置优先，失败后自动降级以保住画面链路。
        # Windows 上尤其需要「去掉麦克风」和「设备默认格式」两档回退：
        # DEMO1 这类复合 USB 摄像头在指定 1080p MJPEG 或同时打开自带麦克风时，
        # 容易出现 RenderStream / 引脚连接失败。
        profiles = [{"default_format": False, "with_audio": want_audio}]
        if IS_WIN:
            if want_audio:
                profiles.append({"default_format": False, "with_audio": False})
            profiles.append({"default_format": True, "with_audio": want_audio})
            if want_audio:
                profiles.append({"default_format": True, "with_audio": False})
        elif IS_MAC:
            profiles.append({"default_format": True, "with_audio": want_audio})

        last_err = ""
        bad_encoders = set()
        # 编码器自身不可用（如无 NVIDIA 显卡却先试了 h264_nvenc）与设备/格式错误要分开处理
        enc_err_keys = ("nvenc", "nvcuda", "qsv", "mfx", "amf", "d3d11", "cuda",
                        "videotoolbox", "vaapi", "libx264", "unknown encoder",
                        "error while opening encoder", "encoder")
        device_err_keys = ("renderstream", "could not find video device",
                           "could not find audio device", "bindtoobject", "pin",
                           "device is busy", "real-time buffer", "not supported",
                           "invalid argument", "could not configure", "video_size",
                           "pixel format", "does not support", "failed to set",
                           "no such device", "could not open", "cannot open",
                           "error opening input", "i/o error", "audio", "dshow")

        for profile in profiles:
            fmt_round = bool(profile.get("default_format"))
            use_audio = bool(profile.get("with_audio"))
            tried_any = False
            device_failed = False
            for idx, enc in enumerate(plan):
                if enc in bad_encoders:
                    continue
                tried_any = True
                stop_capture(disable_watchdog=False)
                time.sleep(0.6)
                _rotate_capture_log()
                log = open(CAPTURE_LOG, "wb")   # 每次启动清空旧日志，避免旧报错干扰
                args = build_capture_args(st, encoder=enc, default_format=fmt_round,
                                          with_audio=use_audio)
                log_pos = _mediamtx_log_pos()
                p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=log,
                                     cwd=str(ROOT), creationflags=CREATE_NO_WINDOW)
                log.close()
                CAPTURE_PID.write_text(str(p.pid))
                published = _wait_capture_publishing(p, log_pos, timeout=30.0 if IS_MAC else 10.0)
                if published and p.poll() is None:
                    if not tcp_open(RTSP_PORT):
                        stop_capture(disable_watchdog=False)
                        last_err = f"{enc}: RTSP 转发端口 {RTSP_PORT} 未监听（mediamtx 中间层中断）"
                        device_failed = True
                        break
                    if not _probe_rtsp_video_ready(timeout=15.0):
                        stop_capture(disable_watchdog=False)
                        last_err = f"{enc}: 已推送到 MediaMTX 但读不到视频帧（摄像头未真正出画面）"
                        device_failed = True
                        break
                    if str(st.get("last_encoder") or "") != enc:
                        st["last_encoder"] = enc
                        try:
                            save_settings(st)
                        except Exception:
                            pass
                    notes = []
                    warning = ""
                    if idx > 0:
                        notes.append("硬件编码不可用，已自动回退软件编码")
                    if fmt_round:
                        notes.append("所选分辨率/格式不被设备支持，已改用设备默认格式")
                    if want_audio and not use_audio:
                        warning = "麦克风不可用，已自动改为仅采集画面；请更换麦克风或在设备设置关闭录音"
                        notes.append(warning)
                    fallback = ("（" + "；".join(notes) + "）") if notes else ""
                    msg = f"采集已启动 (pid {p.pid}，编码 {enc}){fallback}"
                    _save_capture_status(ok=True, warning=warning, encoder=enc)
                    global _capture_desired, _capture_restart_attempts
                    _capture_desired = True
                    _capture_restart_attempts = 0
                    return True, msg
                if p.poll() is None:
                    stop_capture(disable_watchdog=False)
                    tail = _read_from(MEDIAMTX_LOG, log_pos)[-300:].strip()
                    last_err = f"{enc}: FFmpeg 已启动但未向 MediaMTX 发布 RTSP 流" + (f"（{tail}）" if tail else "")
                    device_failed = True
                    break
                tail = read_log_tail(CAPTURE_LOG, 8)
                last_err = f"{enc}: {tail}"
                low = (tail or "").lower()
                try:
                    if CAPTURE_PID.exists() and int(CAPTURE_PID.read_text().strip()) == p.pid:
                        CAPTURE_PID.unlink(missing_ok=True)
                except Exception:
                    pass
                if any(k in low for k in enc_err_keys) and not any(k in low for k in device_err_keys):
                    bad_encoders.add(enc)
                    continue
                # 设备/格式/麦克风错误：换编码器无用，直接进入下一个采集组合
                device_failed = True
                break
            if IS_MAC and fmt_round is False and device_failed:
                low = (last_err or "").lower()
                if not any(k in low for k in (
                        "not supported", "invalid argument", "could not configure",
                        "video_size", "pixel format", "does not support",
                        "failed to set", "no such")):
                    break
            if not tried_any:
                break
        if mf_err:
            last_err = (mf_err + "；DirectShow: " + last_err) if last_err else mf_err
        raw_err = "采集进程启动后立即退出：" + last_err
        msg = _friendly_capture_error(raw_err)
        _save_capture_status(ok=False, error=msg, detail=raw_err[-1200:])
        return False, msg


def stop_capture(disable_watchdog=True):
    global _capture_desired
    if disable_watchdog:
        _capture_desired = False
    pids = []
    for pf in (CAPTURE_PID, MF_PID):
        try:
            if pf.exists():
                pids.append(int(pf.read_text().strip()))
        except Exception:
            pass
        kill_pid_file(pf)
    if IS_WIN:
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if not any(pid_alive(p) for p in pids):
                break
            time.sleep(0.1)


def capture_watchdog():
    """监视采集进程：考试/使用中意外退出时自动重启，避免一次 I/O error 后一直掉线。"""
    global _capture_watchdog_busy, _capture_restart_attempts
    while True:
        try:
            if _capture_desired and not _capture_watchdog_busy:
                pid = None
                try:
                    if CAPTURE_PID.exists():
                        pid = int(CAPTURE_PID.read_text().strip())
                except Exception:
                    pass
                alive = bool(pid and pid_alive(pid))
                mf_dead = False
                try:
                    if MF_PID.exists():
                        mf_pid = int(MF_PID.read_text().strip())
                        mf_dead = not pid_alive(mf_pid)
                except Exception:
                    pass
                rtsp_ok = tcp_open(RTSP_PORT)
                if not alive or not rtsp_ok or mf_dead:
                    _capture_watchdog_busy = True
                    ok = False
                    try:
                        tail = read_log_tail(CAPTURE_LOG, 5)
                        reason = _friendly_capture_error(tail) if tail else "采集进程意外退出"
                        _save_capture_status(ok=False, error="采集意外中断，正在自动恢复：" + reason)
                        time.sleep(0.5)
                        ok, msg = start_capture()
                        if ok:
                            _capture_restart_attempts = 0
                        else:
                            _capture_restart_attempts += 1
                            _save_capture_status(
                                ok=False,
                                error="采集中断，自动恢复失败（第 %d 次），将继续重试：%s"
                                      % (_capture_restart_attempts, msg))
                    finally:
                        _capture_watchdog_busy = False
                    if not ok:
                        time.sleep(min(2 + _capture_restart_attempts * 2, 10))
        except Exception:
            pass
        time.sleep(0.8)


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
                                         {"user": self.user, "password": self.pwd}, timeout=45)
            sc = [h.split(":", 1)[1].strip() for h in hdrs
                  if h.lower().startswith("set-cookie:")]
            if status >= 400:
                raise RuntimeError(f"Frigate 登录失败 HTTP {status}")
        else:
            data = json.dumps({"user": self.user, "password": self.pwd}).encode()
            req = urllib.request.Request(self.base + "/api/login", data=data,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, context=self.ctx, timeout=45) as r:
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
    entries = []
    cur = None
    for line in out.splitlines():
        m = re.search(r'"(.+)" \((video|audio|none)\)', line)
        if m:
            cur = {"name": m.group(1), "kind": m.group(2), "alt": ""}
            entries.append(cur)
            continue
        if cur is not None:
            am = re.search(r'Alternative name "([^"]+)"', line)
            if am:
                cur["alt"] = am.group(1).lower()
    # 摄像头被占用/驱动暂时无法绑定时，FFmpeg 会把设备标成 (none)；
    # 用 Alternative name 的 DirectShow 类别 GUID 兜底判断音视频，避免刷新枚举后设备消失。
    video_guids = (
        "65e8773d-8f56-11d0-a3b9-00a0c9223196",
        "860bb310-5d01-11d0-bd3b-00a0c911ce86",
    )
    audio_guid = "33d9a762-90c8-11d0-bd43-00a0c911ce86"
    videos, audios = [], []
    for ent in entries:
        name, kind, alt = ent["name"], ent["kind"], ent["alt"]
        if kind == "none":
            if audio_guid in alt:
                kind = "audio"
            elif any(g in alt for g in video_guids):
                kind = "video"
        if kind == "video":
            if name not in videos:
                videos.append(name)
        elif kind == "audio":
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
    if FAKE_CAMERA:
        return [{"codec": "nv12", "width": 1280, "height": 720, "fps": 15}]
    out = _run_cmd(["v4l2-ctl", "-d", node, "--list-formats-ext"], timeout=45)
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
    if FAKE_CAMERA:
        return [{"id": "fake", "name": "Synthetic Camera", "label": "Synthetic Camera · 合成测试画面",
                 "formats": [{"codec": "nv12", "width": 1280, "height": 720, "fps": 15}]}]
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
def _platform_arch():
    if hasattr(os, "uname"):
        try:
            return os.uname().machine
        except Exception:
            pass
    return os.environ.get("PROCESSOR_ARCHITECTURE", "")


def _mac_hw_arch():
    """硬件架构（Apple Silicon 下即使进程走 Rosetta 也能正确返回 arm64）。"""
    try:
        r = subprocess.run(["sysctl", "-n", "hw.optional.arm64"],
                           capture_output=True, text=True, timeout=6)
        if (r.stdout or "").strip() == "1":
            return "arm64"
    except Exception:
        pass
    return _platform_arch()


def _ffmpeg_version_line():
    if not _bin_exists(FFMPEG):
        return ""
    try:
        p = subprocess.run([str(FFMPEG), "-hide_banner", "-version"],
                           capture_output=True, timeout=12, creationflags=CREATE_NO_WINDOW)
        txt = ((p.stdout or b"") + (p.stderr or b"")).decode("utf-8", "replace")
        for line in txt.splitlines():
            if "ffmpeg version" in line:
                return line.strip()[:160]
        return next((ln.strip()[:160] for ln in txt.splitlines() if ln.strip()), "")
    except Exception as e:
        return "无法执行：" + str(e)[:120]


_MAC_PERM_KEYWORDS = (
    "not authorized", "permission denied", "operation not permitted",
    "access denied", "not permitted", "requires permission", "tcc",
)


def list_avfoundation():
    """枚举 macOS 摄像头/麦克风。返回 (cams, auds, diagnostics)；
    diagnostics 让前端能区分“没装 ffmpeg / 没权限 / 系统没设备 / 架构不符”，不再静默空列表。"""
    meta = {
        "platform": "macos",
        "arch": _mac_hw_arch(),
        "ffmpeg": str(FFMPEG),
        "ffmpeg_exists": _bin_exists(FFMPEG),
        "ffmpeg_version": "",
        "kind": "ok",
        "hint": "",
        "raw": "",
    }
    if not meta["ffmpeg_exists"]:
        meta["kind"] = "missing_binary"
        meta["hint"] = ("未找到 ffmpeg，摄像头无法识别。请重新双击「mac启动控制台.command」，"
                        "启动器会自动下载 Apple Silicon/Intel 原生便携版 ffmpeg（无需 Homebrew）；"
                        "或在终端执行 brew install ffmpeg 后点“重新识别”。")
        return [], [], meta

    meta["ffmpeg_version"] = _ffmpeg_version_line()
    out = _run_ff(["-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""], timeout=45)
    meta["raw"] = (out or "")[-1800:]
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

    if not cams:
        low = (out or "").lower()
        if "bad cpu type" in low:
            meta["kind"] = "arch_mismatch"
            meta["hint"] = ("ffmpeg 是 Intel 版且本机未安装 Rosetta 2，无法在 Apple Silicon 上运行。"
                            "请重新运行启动器自动下载原生 arm64 版；或在终端执行 "
                            "softwareupdate --install-rosetta --agree-to-license 后重试。")
        elif any(k in low for k in _MAC_PERM_KEYWORDS):
            meta["kind"] = "permission_denied"
            meta["hint"] = ("系统拒绝了摄像头访问。请打开「系统设置 → 隐私与安全性 → 摄像头」，"
                            "允许启动控制台所用的终端 App（如“终端”/Terminal），再点“重新识别”。")
        elif "avfoundation video devices" in low:
            meta["kind"] = "no_device"
            meta["hint"] = ("ffmpeg 正常，但系统没有枚举到摄像头。请检查摄像头/采集卡连接："
                            "尽量直连 Mac 的 USB-C 口、更换数据线（排除纯充电线），HDMI 采集需相机处于取景/输出状态；"
                            "也可在「系统报告 → 摄像头」确认设备是否出现后重新识别。")
        else:
            meta["kind"] = "enum_failed"
            meta["hint"] = ("摄像头枚举失败，可点“复制诊断信息”发给运维；也可重新插拔设备后点“重新识别”。")
    else:
        meta["kind"] = "ok"
    return cams, auds, meta


def open_camera_privacy_settings():
    """打开系统摄像头隐私设置（仅本机控制台调用），返回中文结果。"""
    try:
        if IS_MAC:
            subprocess.Popen(
                ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True, "message": "已打开「系统设置 → 隐私与安全性 → 摄像头」，请允许终端后重新识别。"}
        if IS_WIN:
            os.startfile("ms-settings:privacy-webcam")  # type: ignore[attr-defined]
            return {"ok": True, "message": "已打开 Windows 摄像头隐私设置，请允许桌面应用访问。"}
        for cmd in (["xdg-open", "gnome-control-center", "privacy"],
                    ["xdg-open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera"]):
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {"ok": True, "message": "已尝试打开系统隐私设置，请允许摄像头访问。"}
            except Exception:
                continue
        return {"ok": False, "message": "未能自动打开设置，请手动进入系统隐私设置允许摄像头访问。"}
    except Exception as e:
        return {"ok": False, "message": "无法自动打开设置：" + str(e)[:160]}


def _generic_diag(kind="ok", hint=""):
    return {
        "platform": "windows" if IS_WIN else ("macos" if IS_MAC else "linux"),
        "arch": _platform_arch(),
        "ffmpeg": str(FFMPEG),
        "ffmpeg_exists": _bin_exists(FFMPEG),
        "ffmpeg_version": _ffmpeg_version_line(),
        "kind": kind,
        "hint": hint,
        "raw": "",
    }


def enumerate_cameras(force=False):
    with _enum_lock:
        old = _enum_cache["data"]
        if not force and old and time.time() - _enum_cache["ts"] < 40:
            return old
        diag = None
        if IS_WIN:
            vids, auds = list_dshow_devices()
            old_map = {c["name"]: c.get("formats") or [] for c in (old or {}).get("video", [])}
            active_video = ""
            try:
                if CAPTURE_PID.exists() and pid_alive(int(CAPTURE_PID.read_text().strip())):
                    active_video = str(load_settings().get("video_device") or "")
            except Exception:
                pass
            cams = []
            for v in vids:
                if active_video and v == active_video:
                    # 采集正在占用该摄像头时绝不再次打开探测格式，否则会把正在使用的采集流打断
                    fmts = old_map.get(v) or []
                else:
                    fmts = list_video_formats(v)
                    if not fmts and old_map.get(v):
                        # 摄像头正被采集占用时 list_options 可能拿不到格式，沿用上次结果
                        fmts = old_map[v]
                cams.append({"id": v, "name": v, "label": v, "formats": fmts})
            if active_video and all(c["id"] != active_video for c in cams):
                cams.append({"id": active_video, "name": active_video, "label": active_video,
                             "formats": old_map.get(active_video) or []})
            diag = _generic_diag(
                "ok" if cams else "no_device",
                "" if cams else "未发现摄像头，请检查 USB 连接、摄像头隐私权限，或是否被其他程序占用。")
        elif IS_MAC:
            cams, auds, diag = list_avfoundation()
        else:
            cams = list_v4l2_cameras()
            auds = list_pulse_sources()
            if FAKE_CAMERA:
                cams = [{"id": "fake", "name": "Synthetic Camera", "label": "Synthetic Camera · 合成测试画面",
                         "formats": [{"codec": "nv12", "width": 1280, "height": 720, "fps": 15}]}]
                if "fake" not in auds:
                    auds.insert(0, "fake")
            elif tcp_open(8098):
                # 本机 USB 音频桥（如 ArchBook 的 exam-audio-daemon，raw s16le 32k 2ch）
                auds.append("tcp://127.0.0.1:8098")
            diag = _generic_diag(
                "ok" if cams else "no_device",
                "" if cams else "未发现可用的 V4L2 摄像头（/dev/video*），请检查连接与当前用户的 video 组权限。")
        data = {"video": cams, "audio": auds, "ts": time.time(), "diagnostics": diag}
        _enum_cache["data"] = data
        _enum_cache["ts"] = time.time()
        return data


def _quick_device_names():
    if FAKE_CAMERA:
        return {"fake"}, {"fake"}
    if IS_WIN:
        vids, auds = list_dshow_devices()
        return set(vids), set(auds)
    if IS_MAC:
        cams, auds, _meta = list_avfoundation()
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
        - path: rtsp://{rtsp_host}:{rtsp_port}/exam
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
    if IS_MAC:
        # macOS 上 Frigate 整进程重启非常慢（实测 5~8 分钟），固定使用连续保留配置，
        # 考试起止只通过运行时接口开关录像，不再修改配置触发重启。
        exam = True
    elif exam is None:
        exam = session_exam_mode()
    # 考试期间/结束时导出前：连续 3 天保留，保证整场每一秒都在；空闲时只保留人物事件前后 10 秒（3 天）
    zone_block = load_existing_exam_zone_block() or DEFAULT_EXAM_ZONE_BLOCK
    return CONFIG_TEMPLATE.format(rtsp_host=FRIGATE_RTSP_HOST, rtsp_port=RTSP_PORT, width=dw, height=dh,
                                  continuous_days=3 if exam else 0,
                                  exam_zone_block=zone_block)


def _write_shared_file(path, text):
    """原子写入共享目录文件：容器可能以 root 身份创建了目标文件，宿主机普通用户直接覆盖会 EACCES；
    先写同目录临时文件再 os.replace，可替换 root 所有的旧文件且保持容器可读。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp." + str(os.getpid()))
    tmp.write_text(text, encoding="utf-8")
    try:
        os.chmod(tmp, 0o644)
    except Exception:
        pass
    os.replace(tmp, path)


def sync_frigate_config(st, restart=True, idle=False):
    """写 config.yaml -> docker cp 到容器 -> 调 /api/restart"""
    if IS_MAC:
        restart = False
    text = render_config(st, exam=False if idle else None)
    changed = True
    if CONFIG_YAML.exists():
        changed = CONFIG_YAML.read_text(encoding="utf-8") != text
    if changed:
        _write_shared_file(CONFIG_YAML, text)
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
    "needs_recovery": False, "interrupted_at": None, "stop_reason": None,
    "auto_stopped": False, "forced_start": False, "resumed_at": None,
    "record_paused": False, "paused_at": None, "pause_ranges": [],
    "record_resumed_at": None,
}


def load_session():
    s = dict(_IDLE_SESSION)
    if SESSION_FILE.exists():
        try:
            cur = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
            s.update(cur)
        except Exception:
            pass
    s["pause_ranges"] = [dict(x) for x in (s.get("pause_ranges") or []) if isinstance(x, dict)]
    return s


def save_session(s):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SESSION_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


def _close_open_pause(ranges, end):
    """把手动暂停区间列表里最后一条未封口的暂停区间按 end 封口。"""
    out = [dict(x) for x in (ranges or []) if isinstance(x, dict)]
    end = int(end)
    for r in reversed(out):
        if r.get("end") is None:
            start = int(r.get("start") or 0)
            if start > 0:
                r["end"] = max(end, start + 1)
                break
    return out


def _normalized_pause_ranges(s, now=None):
    now = int(now or time.time())
    out = []
    for r in s.get("pause_ranges") or []:
        try:
            a = int(r.get("start") or 0)
            b = int(r["end"]) if r.get("end") is not None else now
        except Exception:
            continue
        if a > 0 and b > a:
            out.append({"start": a, "end": b})
    out.sort(key=lambda x: x["start"])
    return out


def set_frigate_recordings(enabled):
    """通过 Frigate 摄像机运行时接口开关录像（不重启 Frigate，不中断画面/检测）。"""
    fr = frigate()
    val = "ON" if enabled else "OFF"
    code, resp = fr.call("PUT", f"/api/camera/{CAMERA}/set/recordings",
                         {"value": val}, timeout=45)
    if code not in (200, 202):
        raise RuntimeError(f"Frigate 返回 {code}: {(resp or '')[:160]}")
    try:
        data = json.loads(resp or "{}")
        if isinstance(data, dict) and data.get("success") is False:
            raise RuntimeError(str(data.get("message") or "Frigate 拒绝切换录像"))
    except ValueError:
        pass


def _invalidate_rec_state():
    try:
        _rec_state_cache["ts"] = 0
        _rec_state_cache["data"] = None
    except Exception:
        pass


def pause_exam_recording():
    """暂停 Frigate 自动录像，但保持考试进行中、采集和 Frigate 画面不断。"""
    with _lock:
        s = load_session()
        if s.get("phase") != "recording" or not s.get("start_at"):
            return {"ok": False, "error": "当前没有进行中的考试"}
        if s.get("needs_recovery"):
            return {"ok": False, "error": "当前考试处于异常中断待恢复状态，请先恢复或结束考试"}
        if s.get("record_paused"):
            return {"ok": False, "error": "自动录像已经暂停"}
        mr = load_manual_record()
        if mr.get("state") in ("recording", "exporting"):
            return {"ok": False, "error": "请先停止手动录制，再暂停自动录像"}
        now = int(time.time())
        try:
            set_frigate_recordings(False)
        except Exception as e:
            return {"ok": False, "error": "暂停 Frigate 自动录像失败：" + str(e)[:200]}
        ranges = [dict(x) for x in (s.get("pause_ranges") or [])]
        ranges.append({"start": now, "end": None})
        s.update({"record_paused": True, "paused_at": now, "pause_ranges": ranges,
                  "record_resumed_at": None})
        save_session(s)
        _invalidate_rec_state()
        return {"ok": True, "session": exam_status()}


def resume_exam_recording():
    """恢复 Frigate 自动录像；之前暂停的区间保留在考试记录里。"""
    with _lock:
        s = load_session()
        if s.get("phase") != "recording" or not s.get("start_at"):
            return {"ok": False, "error": "当前没有进行中的考试"}
        if s.get("needs_recovery"):
            return {"ok": False, "error": "当前考试处于异常中断待恢复状态，请先恢复或结束考试"}
        if not s.get("record_paused"):
            return {"ok": False, "error": "自动录像当前没有暂停"}
        now = int(time.time())
        try:
            set_frigate_recordings(True)
        except Exception as e:
            return {"ok": False, "error": "恢复 Frigate 自动录像失败：" + str(e)[:200]}
        ranges = _close_open_pause(s.get("pause_ranges"), now)
        s.update({"record_paused": False, "paused_at": None, "pause_ranges": ranges,
                  "record_resumed_at": now})
        save_session(s)
        _invalidate_rec_state()
        return {"ok": True, "session": exam_status()}


def session_exam_mode(s=None):
    """考试模式（整场连续保留）: preparing / recording / exporting 三个阶段"""
    s = s or load_session()
    return s.get("phase") in ("preparing", "recording", "exporting")


def _wait_camera_ready(timeout=120):
    """等 Frigate 重启后重新出画面（camera_fps >= 1 连续两次）"""
    fr = frigate()
    deadline = time.time() + timeout
    t_ver = 20 if IS_MAC else 4
    t_stats = 20 if IS_MAC else 6
    good = 0
    while time.time() < deadline:
        try:
            code, _ = fr.call("GET", "/api/version", timeout=t_ver)
            if code == 200:
                c2, sb = fr.call("GET", "/api/stats", timeout=t_stats)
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


def start_exam(body=None):
    """开始考试：切到考试模式（连续保留）→ 启动采集 → 重启 Frigate 并等画面就绪 → 记开始时间"""
    body = body or {}
    with _lock:
        cur = load_session()
        if cur.get("needs_recovery"):
            return {"ok": False, "error": "检测到上次考试异常中断，请先在恢复提示中选择「继续本场录制」或「结束并整理导出」"}
        if cur.get("phase") in ("preparing", "recording", "exporting"):
            if cur.get("phase") == "exporting":
                return {"ok": False, "error": "上一场考试录像正在整理导出，请稍候"}
            return {"ok": False, "error": "考试已在进行中"}
        st = load_settings()
        if not st.get("video_device"):
            return {"ok": False, "error": "请先在设置里选择摄像头"}
        last_export = cur.get("export_name")
        sess = dict(_IDLE_SESSION)
        sc = load_selfcheck_result()
        sess.update({"active": True, "phase": "preparing",
                     "forced_start": bool(body.get("force")),
                     "selfcheck_passed": bool(sc and sc.get("passed")),
                     "selfcheck_at": sc.get("checked_at") if sc else None,
                     "previous_export_name": last_export,
                     "record_paused": False, "paused_at": None,
                     "pause_ranges": [], "record_resumed_at": None})
        save_session(sess)
        if load_manual_record().get("state") != "recording":
            save_manual_record(dict(_IDLE_MANUAL))
        cap_ok = False
        try:
            if CAPTURE_PID.exists() and pid_alive(int(CAPTURE_PID.read_text().strip())):
                mf_ok_alive = True
                if MF_PID.exists():
                    mf_ok_alive = pid_alive(int(MF_PID.read_text().strip()))
                cap_ok = mf_ok_alive and tcp_open(RTSP_PORT) and _probe_rtsp_video_ready(timeout=15.0)
        except Exception:
            cap_ok = False
        if cap_ok:
            ok, msg = True, "采集已在运行"
        else:
            ok, msg = start_capture(st)
        if not ok:
            save_session(dict(_IDLE_SESSION))
            return {"ok": False, "error": msg}
        ok, msg = sync_frigate_config(st, restart=True)
        if not ok:
            save_session(dict(_IDLE_SESSION))
            return {"ok": False, "error": msg}
        if not _wait_camera_ready(480 if IS_MAC else 120):
            save_session(dict(_IDLE_SESSION))
            try:
                sync_frigate_config(load_settings(), restart=True)
            except Exception:
                pass
            return {"ok": False, "error": "等待摄像头画面超时，请检查摄像头连接后重试"}
        # Frigate 会恢复上次运行态；若上一次考试暂停/停止过录像，必须重新强制打开录像
        try:
            set_frigate_recordings(True)
        except Exception as e:
            save_session(dict(_IDLE_SESSION))
            return {"ok": False, "error": "开启 Frigate 录像失败：" + str(e)[:200]}
        sess["phase"] = "recording"
        sess["start_at"] = int(time.time())
        save_session(sess)
        _invalidate_rec_state()
        return {"ok": True, "session": sess}


def stop_exam(reason=None, auto=False):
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
        # 考试结束时如果自动录像仍处于暂停状态，按结束时间封口暂停区间
        pause_ranges = _close_open_pause(s.get("pause_ranges"), now) if s.get("record_paused") else \
            [dict(x) for x in (s.get("pause_ranges") or [])]
        s.update({"active": False, "phase": "exporting", "end_at": now,
                  "export_name": name, "export_status": "pending", "export_error": None,
                  "needs_recovery": False, "auto_stopped": bool(auto),
                  "stop_reason": reason, "record_paused": False, "paused_at": None,
                  "pause_ranges": pause_ranges, "record_resumed_at": None})
        save_session(s)
        _invalidate_rec_state()
        try:
            record_session_history(s)
        except Exception:
            pass
        # 导出放到后台：先等 12 秒让最后一段 10 秒录像写完落盘，否则会缺结尾几秒
        threading.Thread(target=_run_exam_export, args=(name, start, now), daemon=True).start()
        return {"ok": True, "session": s}


def resume_interrupted_exam():
    """恢复异常中断的考试：保留原开始时间，重新拉起采集/Frigate 并继续录制。"""
    with _lock:
        s = load_session()
        if not s.get("needs_recovery") or s.get("phase") != "recording":
            return {"ok": False, "error": "没有需要恢复的考试"}
        st = load_settings()
        ok, msg = start_capture(st)
        if not ok:
            return {"ok": False, "error": "恢复采集失败：" + msg}
        ok, msg = sync_frigate_config(st, restart=True)
        if not ok:
            return {"ok": False, "error": "恢复 Frigate 配置失败：" + msg}
        if not _wait_camera_ready(180 if IS_MAC else 90):
            return {"ok": False, "error": "恢复后等待摄像头画面超时，请检查设备连接"}
        try:
            set_frigate_recordings(True)
        except Exception as e:
            return {"ok": False, "error": "恢复后开启 Frigate 录像失败：" + str(e)[:200]}
        now = int(time.time())
        s.update({"needs_recovery": False, "interrupted_at": s.get("interrupted_at"),
                  "resumed_at": now, "resume_count": int(s.get("resume_count") or 0) + 1,
                  "record_paused": False, "paused_at": None,
                  "record_resumed_at": now})
        save_session(s)
        _invalidate_rec_state()
        return {"ok": True, "session": s}


def finish_interrupted_exam():
    """立即结束异常中断的考试并整理导出（中断期间无法补录，会记录在考试报告中）。"""
    with _lock:
        s = load_session()
        if not s.get("needs_recovery"):
            return {"ok": False, "error": "没有需要处理的异常考试"}
        phase = s.get("phase")
        if phase == "recording":
            s["needs_recovery"] = False
            save_session(s)
            return stop_exam(reason="上次考试异常中断，已立即结束并整理导出", auto=False)
        if phase == "exporting" and s.get("export_name") and s.get("start_at") and s.get("end_at"):
            name = s["export_name"]
            start, end = int(s["start_at"]), int(s["end_at"])
            s["needs_recovery"] = False
            s["export_status"] = "pending"
            s["export_error"] = None
            save_session(s)
            threading.Thread(target=_run_exam_export, args=(name, start, end), daemon=True).start()
            return {"ok": True, "session": s, "message": "已重新提交整场导出"}
        s["needs_recovery"] = False
        save_session(s)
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
        if sess.get("record_paused"):
            return {"ok": False, "error": "自动录像已暂停，请先恢复自动录像再手动录制"}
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
            c, body = fr.call("GET", "/api/exports", timeout=45)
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
        mark_readonly(dst)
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
                    "sha256": sha256_file(dst),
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


def _wait_recordings_indexed(start, end, timeout=120):
    """等待 Frigate 把本场尾段录像写入数据库后再提交导出。
    macOS 上 Frigate 负载高时录像落库会延迟，过早请求导出会只拿到已入库的部分片段。"""
    fr = frigate()
    deadline = time.time() + timeout
    need = max(1.0, float(end) - float(start))
    while time.time() < deadline:
        try:
            q = f"/api/{CAMERA}/recordings?after={max(0, int(start) - 3)}&before={int(end) + 20}"
            code, body = fr.call("GET", q, timeout=25)
            if code == 200:
                rows = json.loads(body or "[]")
                segs = []
                for x in rows:
                    a = float(x.get("start_time") or x.get("start") or 0)
                    b = float(x.get("end_time") or a)
                    if b > a:
                        segs.append([a, b])
                segs.sort()
                merged = []
                for a, b in segs:
                    if merged and a <= merged[-1][1] + 1.5:
                        merged[-1][1] = max(merged[-1][1], b)
                    else:
                        merged.append([a, b])
                covered = sum(max(0.0, min(b, end) - max(a, start)) for a, b in merged)
                # 必须等到覆盖到事件结束时刻的录像分段真正封口。Frigate 导出只使用
                # 已封口的分段；只要求“覆盖 80% 且到 end-3 秒”会在分段尚未关闭时
                # 提前导出，造成每个考生少掉尾部 1~2 秒（实测 20 秒只导出 18.2 秒）。
                if (merged and merged[0][0] <= start + 2 and merged[-1][1] >= end - 0.25
                        and covered >= need - 0.5):
                    return True
        except Exception:
            pass
        time.sleep(1.0)
    return False


def _run_exam_export(name, start, end):
    """后台：等尾段落盘 -> 提交整场导出 -> 等完成并复制 -> 恢复空闲配置"""
    time.sleep(12)
    if IS_MAC:
        _wait_recordings_indexed(start, end)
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
            code, body = fr.call("GET", "/api/exports", timeout=45)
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
        # 先切回空闲配置并等 Frigate 恢复响应，再标记 idle/done：
    # 否则刚导出完马上点「导出考生录像」时 Frigate 还在重启，会误报没有考生段。
    try:
        sync_frigate_config(load_settings(), restart=True, idle=True)
        # macOS 上 Frigate 启动录像很慢（实测约 30 秒）；导出后不能关闭录像，否则下一场
        # 开始后前 30 秒没有录像，整场导出会因时间范围缺开头而失败。保持连续录像开启。
        # 且 macOS 下 sync_frigate_config 不会重启 Frigate，无需再等摄像头重新出帧。
        if not IS_MAC:
            _wait_camera_ready(90)
    except Exception:
        pass
    with _lock:
        s = load_session()
        if s.get("export_name") == name and s.get("phase") == "exporting":
            s.update({"phase": "idle", "export_status": status})
            save_session(s)
            _invalidate_rec_state()


def compute_exam_segments(sess):
    """用 Frigate 的 person 事件算「考生段」：进入 exam_zone 开始、离开结束。
    只合并时间重叠的重复事件，不再合并有间隔的相邻事件，避免上下场过快被并成同一考生段。"""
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
        if merged and r["start"] < merged[-1]["end"]:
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
            base_key = (s.get("start_at"), s.get("end_at"), phase)
            same = _seg_cache["key"] is not None and _seg_cache["key"][:3] == base_key
            # 录制中定期刷新；导出/空闲阶段事件不会再变，直接复用缓存，避免慢机器上
            # 状态轮询反复打到 Frigate 造成接口排队超时。macOS 上 Frigate 很慢，间隔放宽。
            ttl = 5 if IS_MAC else 2
            need_refresh = (not same) or (phase == "recording" and now - _seg_cache["ts"] >= ttl)
            if not need_refresh:
                segs = _seg_cache["data"]
            else:
                try:
                    segs = compute_exam_segments(s)
                except Exception:
                    segs = _seg_cache["data"] if same else []
                else:
                    _seg_cache.update({"key": base_key, "ts": now, "data": segs})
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
        "needs_recovery": bool(s.get("needs_recovery")),
        "interrupted_at": s.get("interrupted_at"),
        "resumed_at": s.get("resumed_at"),
        "stop_reason": s.get("stop_reason"),
        "auto_stopped": bool(s.get("auto_stopped")),
        "forced_start": bool(s.get("forced_start")),
        "record_paused": bool(s.get("record_paused")),
        "paused_at": s.get("paused_at"),
        "record_resumed_at": s.get("record_resumed_at"),
        "pause_ranges": _normalized_pause_ranges(s, now),
        "paused_sec": sum(int(x["end"]) - int(x["start"]) for x in _normalized_pause_ranges(s, now)),
        "auto_save": auto_save_summary(s),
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
            code, body = fr.call("GET", "/api/exports", timeout=45)
            if code == 200:
                items = json.loads(body) if body.strip() else []
                state = load_export_state()
                dst_dir = Path(st.get("export_dir") or EXPORTS_DIR)
                dst_dir.mkdir(parents=True, exist_ok=True)
                for it in items:
                    eid = it.get("id")
                    if int(it.get("date") or 0) < SERVER_BOOT_TS:
                        continue  # 上次启动留下的 Frigate 导出，不重新复制进本次全新导出目录
                    if str(it.get("name") or "").startswith(("tmpbatch_", "tmpmanual_", "tmpauto_")):
                        continue  # 批量/手动/逐人自动导出由各自 worker 自己命名复制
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
                    mark_readonly(dst)
                    with _export_state_lock:
                        state = load_export_state()
                        state["copied"][eid] = {"file": str(dst), "at": time.time(), "name": name,
                                                "sha256": sha256_file(dst),
                                                "size_mb": round(dst.stat().st_size / 1048576, 2)}
                        save_export_state(state)
        except Exception:
            pass
        time.sleep(4)


# ---------------------------------------------------------------- roster / manual / batch export / review
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".ts", ".flv"}


def sanitize_name(s):
    return re.sub(r'[\\/:*?"<>|\r\n\t]+', "", str(s or "")).strip()


def sha256_file(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fp:
            for chunk in iter(lambda: fp.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return ""


def mark_readonly(path):
    try:
        p = Path(path)
        if p.exists() and p.is_file():
            os.chmod(p, stat.S_IREAD if IS_WIN else (stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH))
    except Exception:
        pass


def make_writable(path):
    try:
        p = Path(path)
        if p.exists() and p.is_file():
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
    except Exception:
        pass


def remove_file_safe(path):
    try:
        p = Path(path)
        if p.exists() and p.is_file():
            make_writable(p)
            p.unlink()
    except Exception:
        pass


def _ffmpeg_probe_fallback(path, out):
    """ffprobe 缺失时，用 ffmpeg -i 的 stderr 文本解析时长与音视频流（尽力而为）。"""
    try:
        p = subprocess.run([str(FFMPEG), "-hide_banner", "-i", str(path)],
                           capture_output=True, timeout=25, creationflags=CREATE_NO_WINDOW)
        txt = ((p.stderr or b"") + (p.stdout or b"")).decode("utf-8", "replace")
        m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", txt)
        if m:
            out["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        out["has_video"] = bool(re.search(r"Stream #\S+.*Video:", txt))
        out["has_audio"] = bool(re.search(r"Stream #\S+.*Audio:", txt))
    except Exception:
        pass


def ffprobe_info(path):
    out = {"duration": 0.0, "has_audio": False, "has_video": False}
    try:
        p = subprocess.run([str(FFPROBE), "-v", "error", "-print_format", "json",
                            "-show_format", "-show_streams", str(path)],
                           capture_output=True, timeout=25, creationflags=CREATE_NO_WINDOW)
        d = json.loads((p.stdout or b"{}").decode("utf-8", "replace") or "{}")
        out["duration"] = float((d.get("format") or {}).get("duration") or 0)
        streams = d.get("streams") or []
        out["has_audio"] = any(s.get("codec_type") == "audio" for s in streams)
        out["has_video"] = any(s.get("codec_type") == "video" for s in streams)
    except Exception:
        pass
    if not out["has_video"] and not out["has_audio"]:
        _ffmpeg_probe_fallback(path, out)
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
                    "是否有音轨", "序号", "班级", "学号", "姓名", "考场", "日期", "场次",
                    "文件大小(MB)", "考试状态", "SHA256"])
        for r in rows:
            w.writerow([r.get("batch", ""), r.get("source", ""), r.get("event_id", ""),
                        r.get("time_range", ""), r.get("duration", ""), r.get("filename", ""),
                        r.get("match", ""), r.get("has_audio", ""), r.get("seq", ""),
                        r.get("clazz", ""), r.get("student_id", ""), r.get("name", ""),
                        r.get("room", ""), r.get("date", ""), r.get("session", ""),
                        r.get("file_size_mb", ""), r.get("exam_status", ""), r.get("sha256", "")])


def update_manifest_for_item(it, batch):
    recs = load_manifest_records()
    meta = exam_meta()
    dt_s = datetime.fromtimestamp(int(it["start"])).strftime("%Y-%m-%d %H:%M:%S")
    dt_e = datetime.fromtimestamp(int(it["end"])).strftime("%Y-%m-%d %H:%M:%S")
    f = it.get("fields") or {}
    fp = Path(it.get("file") or "")
    sha = it.get("sha256") or ""
    if not sha and fp.exists():
        sha = sha256_file(fp)
        it["sha256"] = sha
    if fp.exists():
        try:
            it["file_size_mb"] = round(fp.stat().st_size / 1048576, 2)
        except Exception:
            pass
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
        "file_size_mb": it.get("file_size_mb", ""),
        "exam_status": it.get("exam_status") or ("补录" if it.get("source") == "manual" else "正常"),
        "sha256": sha,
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
        base = f"candidate_no{int(item.get('index', 1))}"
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
            it["sha256"] = None
            it["file_size_mb"] = None
            it["exam_status"] = "补录" if it["source"] == "manual" else "正常"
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


_frigate_watchdog_busy = False
_frigate_watchdog_log = FRIGATE_WATCHDOG_LOG


def _log_frigate_watchdog(msg):
    try:
        with open(_frigate_watchdog_log, "a", encoding="utf-8") as fp:
            fp.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def _frigate_port_open(timeout=2.0):
    try:
        with socket.create_connection(("127.0.0.1", 8971), timeout=timeout):
            return True
    except Exception:
        return False


def _docker_engine_ok():
    try:
        r = subprocess.run(["docker", "info"], capture_output=True, timeout=12,
                           creationflags=CREATE_NO_WINDOW)
        return r.returncode == 0
    except Exception:
        return False


def _start_frigate_container():
    """容器运行时已就绪时，优先拉起已存在的 frigate 容器；不存在则用 compose 重建。"""
    try:
        r = subprocess.run(["docker", "ps", "-aq", "-f", "name=^/frigate$"],
                           capture_output=True, text=True, timeout=15,
                           creationflags=CREATE_NO_WINDOW)
        cid = (r.stdout or "").strip().splitlines()
        if cid:
            r2 = subprocess.run(["docker", "start", cid[0]], capture_output=True, text=True,
                                timeout=60, creationflags=CREATE_NO_WINDOW)
            if r2.returncode == 0:
                return True
        img = "docker.cnb.cool/frigate-cn/frigate:stable"
        env = os.environ.copy()
        env["FRIGATE_IMAGE"] = img
        r3 = subprocess.run(["docker", "compose", "-p", "bin", "-f", str(ROOT / "docker-compose.yml"),
                             "up", "-d"], capture_output=True, text=True, timeout=180,
                            cwd=str(PROJECT_ROOT), env=env, creationflags=CREATE_NO_WINDOW)
        return r3.returncode == 0
    except Exception:
        return False


def ensure_frigate_recovered(max_wait=180):
    """Frigate 8971 不可达时自动恢复：Docker Desktop 挂了先拉起运行时，再启动 frigate 容器。"""
    if _frigate_port_open():
        return True
    if not _docker_engine_ok():
        _log_frigate_watchdog("Docker 引擎不可用，尝试自动拉起容器运行时")
        try:
            import docker_runtime
            docker_runtime.ensure_runtime(log=lambda m: _log_frigate_watchdog(str(m)),
                                          timeout=max_wait, auto_install=False)
        except Exception as e:
            _log_frigate_watchdog("拉起容器运行时异常：" + str(e)[:200])
    if _docker_engine_ok():
        if _start_frigate_container():
            _log_frigate_watchdog("已提交启动 Frigate 容器，等待 8971 就绪")
        else:
            _log_frigate_watchdog("启动 Frigate 容器失败")
    else:
        _log_frigate_watchdog("Docker 引擎仍不可用，稍后重试")
    deadline = time.time() + 120
    while time.time() < deadline:
        if _frigate_port_open():
            _log_frigate_watchdog("Frigate 8971 已恢复")
            return True
        time.sleep(2)
    return False


def frigate_watchdog():
    """后台监控 Frigate 存活，Docker/WSL 意外退出时自动拉起，避免控制台与导出不可用。"""
    global _frigate_watchdog_busy
    down_since = 0.0
    last_try = 0.0
    while True:
        try:
            if _frigate_port_open():
                if down_since:
                    _log_frigate_watchdog("Frigate 已恢复正常")
                down_since = 0.0
            else:
                now = time.time()
                if not down_since:
                    down_since = now
                if not _frigate_watchdog_busy and now - down_since >= 20 and now - last_try >= 60:
                    _frigate_watchdog_busy = True
                    last_try = now
                    try:
                        _log_frigate_watchdog("检测到 Frigate 不可达超过 20 秒，开始自动恢复")
                        ok = ensure_frigate_recovered()
                        if not ok:
                            down_since = time.time()
                    finally:
                        _frigate_watchdog_busy = False
        except Exception:
            pass
        time.sleep(8)


def start_batch_worker():
    global _batch_thread
    with _batch_thread_lock:
        if _batch_thread and _batch_thread.is_alive():
            return
        _batch_thread = threading.Thread(target=batch_worker, daemon=True)
        _batch_thread.start()


_auto_lock = threading.Lock()


def load_auto_state():
    if AUTO_STATE_FILE.exists():
        try:
            d = json.loads(AUTO_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d.setdefault("saved", {})
                return d
        except Exception:
            pass
    return {"session_start": None, "saved": {}}


def save_auto_state(state):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = AUTO_STATE_FILE.with_name(AUTO_STATE_FILE.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(AUTO_STATE_FILE))


def _auto_session_dir(session_start):
    base = Path(load_settings().get("export_dir") or EXPORTS_DIR) / AUTO_DIR_NAME
    return base / datetime.fromtimestamp(int(session_start)).strftime("%Y%m%d-%H%M%S")


def auto_save_summary(sess):
    out = {"enabled": True, "saved": 0, "failed": 0, "pending": 0, "dir": None, "last_name": None}
    try:
        start = (sess or {}).get("start_at")
        if not start:
            return out
        out["dir"] = str(_auto_session_dir(start))
        with _auto_lock:
            st = load_auto_state()
        if int(st.get("session_start") or 0) != int(start):
            return out
        last = None
        for rec in (st.get("saved") or {}).values():
            if rec.get("status") == "done":
                out["saved"] += 1
                if last is None or float(rec.get("saved_at") or 0) > float(last.get("saved_at") or 0):
                    last = rec
            elif rec.get("status") == "failed":
                out["failed"] += 1
            else:
                out["pending"] += 1
        if last:
            out["last_name"] = last.get("final_name")
    except Exception:
        pass
    return out


def _auto_reuse_info(start, end):
    """查找已经逐人自动保存好的同一段考生录像，供批量导出直接复用，避免二次转存。"""
    try:
        with _auto_lock:
            st = load_auto_state()
        for rec in (st.get("saved") or {}).values():
            if (rec.get("status") == "done"
                    and int(rec.get("start", -1)) == int(start)
                    and int(rec.get("end", -1)) == int(end)):
                p = Path(rec.get("file") or "")
                if p.exists() and p.stat().st_size > 10000:
                    return rec
    except Exception:
        pass
    return None


def _trim_export_to_duration(dst, expected):
    info = ffprobe_info(dst)
    if expected > 0 and info["duration"] > expected + 0.1 and _bin_exists(FFMPEG):
        tmp = dst.with_name(dst.stem + ".trim" + dst.suffix)
        cmd = [str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
               "-i", str(dst), "-t", f"{expected:.3f}", "-c", "copy",
               "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(tmp)]
        r = subprocess.run(cmd, capture_output=True, timeout=300,
                           creationflags=CREATE_NO_WINDOW)
        if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            os.replace(str(tmp), str(dst))
        else:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
        info = ffprobe_info(dst)
    return info


def _export_frigate_clip(start, end, internal, dst, expected=0.0, timeout=1800, min_ratio=0.0):
    """提交 Frigate 导出、轮询完成、复制到目标路径并按事件时长裁剪。
    逐人自动保存和批量导出共用，保证两条链路行为一致。"""
    fr = frigate()
    start, end = int(start), int(end)
    code, resp = fr.call("POST", f"/api/export/{CAMERA}/start/{start}/end/{end}",
                         {"source": "recordings", "name": internal}, timeout=60)
    if code not in (200, 202):
        raise RuntimeError(f"Frigate 返回 {code}: {resp[:200]}")
    deadline = time.time() + timeout
    video_path = None
    eid = None
    while time.time() < deadline:
        time.sleep(1.2)
        c, body = fr.call("GET", "/api/exports", timeout=45)
        if c != 200:
            continue
        ex_items = json.loads(body or "[]")
        m = [x for x in ex_items if x.get("name") == internal]
        if m and not m[-1].get("in_progress"):
            video_path = m[-1].get("video_path")
            eid = m[-1].get("id")
            if not video_path:
                raise RuntimeError(f"Frigate 导出失败: {str(m[-1])[:200]}")
            break
    if not video_path:
        raise RuntimeError("导出超时")
    src = MEDIA_DIR / "exports" / Path(video_path).name
    if not src.exists():
        alt = Path(video_path)
        if alt.exists():
            src = alt
    wait_until = time.time() + 30
    while (not src.exists() or src.stat().st_size <= 1000) and time.time() < wait_until:
        time.sleep(0.5)
    if not src.exists():
        raise RuntimeError("导出文件未找到")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.stem + ".part" + dst.suffix)
    try:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        shutil.copy2(src, tmp)
        try:
            fr.call("DELETE", f"/api/exports/{eid}", timeout=10)
        except Exception:
            pass
        info = _trim_export_to_duration(tmp, expected)
        if min_ratio > 0 and expected > 0 and info["duration"] < expected * min_ratio:
            raise RuntimeError(f"导出时长不足: {info['duration']:.1f}s / {expected:.1f}s")
        os.replace(str(tmp), str(dst))
        return info
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise


def process_batch_item(it):
    st = load_settings()
    dst_dir = Path(st.get("export_dir") or EXPORTS_DIR)
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / it["final_name"]
    if it["source"] == "frigate":
        auto_rec = _auto_reuse_info(it["start"], it["end"])
        if auto_rec:
            src = Path(auto_rec["file"])
            if dst.exists():
                dst = dst_dir / (Path(it["final_name"]).stem + f"_{it['start']}" + dst.suffix)
            tmp = dst.with_name(dst.stem + ".part" + dst.suffix)
            try:
                tmp.unlink(missing_ok=True)
                try:
                    os.link(src, tmp)
                except Exception:
                    shutil.copy2(src, tmp)
                os.replace(str(tmp), str(dst))
            except Exception:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
                raise
            info = ffprobe_info(dst)
            it["auto_saved"] = True
        else:
            internal = "tmpbatch_" + re.sub(r"[^a-zA-Z0-9]", "", it["key"])[:24] + f"_{it['start']}"
            try:
                expected = max(0.0, float(it["end"]) - float(it["start"]))
            except Exception:
                expected = 0.0
            info = _export_frigate_clip(it["start"], it["end"], internal, dst,
                                        expected=expected, timeout=1800)
            it["auto_saved"] = False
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
        it["file_size_mb"] = round(dst.stat().st_size / 1048576, 2)
    except Exception:
        it["file_size_mb"] = None
    it["sha256"] = sha256_file(dst)
    mark_readonly(dst)
    old = it.get("old_file")
    if old and Path(old).exists() and Path(old) != dst:
        remove_file_safe(old)
        it["old_file"] = None
    for old_path in list(it.get("old_files") or []):
        if old_path and Path(old_path).exists() and Path(old_path) != dst:
            remove_file_safe(old_path)
    it["old_files"] = []


# ---------------------------------------------------------------- 逐人自动保存
# 每检测到一位考生离开 exam_zone（Frigate person 事件结束）且录像落盘后，
# 立即把该考生段导出为独立 mp4，写完即落盘；不再等整场考试结束后一次性导出。
_auto_log_file = AUTO_SAVE_LOG


def _auto_log(msg):
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(_auto_log_file, "a", encoding="utf-8") as fp:
            fp.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def _auto_ensure_session(session_start):
    with _auto_lock:
        st = load_auto_state()
        if int(st.get("session_start") or 0) != int(session_start):
            st = {"session_start": int(session_start), "saved": {}, "updated": time.time()}
            save_auto_state(st)
        return dict(st.get("saved") or {})


def _auto_mark(key, rec, session_start):
    with _auto_lock:
        st = load_auto_state()
        if int(st.get("session_start") or 0) != int(session_start):
            st = {"session_start": int(session_start), "saved": {}, "updated": time.time()}
        st.setdefault("saved", {})[key] = rec
        st["updated"] = time.time()
        save_auto_state(st)


def _auto_build_item(seg, index, session_start):
    roster = load_roster().get("students", [])
    if 0 <= index - 1 < len(roster):
        r = roster[index - 1]
        fields = {"seq": r.get("seq", ""), "clazz": r.get("clazz", ""),
                  "student_id": r.get("student_id", ""), "name": r.get("name", "")}
        match = "已对号"
    else:
        fields = {"seq": str(index), "clazz": "", "student_id": "", "name": ""}
        match = "待定"
    return {
        "source": "frigate", "session_start": int(session_start), "seg_index": index,
        "event_ids": ",".join(seg.get("event_ids") or []),
        "start": int(seg["start"]), "end": int(seg["end"]),
        "duration": int(seg["end"]) - int(seg["start"]),
        "fields": fields, "match": match, "index": index,
    }


def auto_save_watcher():
    last_err_log = 0.0
    while True:
        time.sleep(3)
        try:
            s = load_session()
            phase = s.get("phase")
            if phase not in ("recording", "exporting") or not s.get("start_at"):
                continue
            session_start = int(s["start_at"])
            saved = _auto_ensure_session(session_start)
            try:
                segs = compute_exam_segments(s)
            except Exception:
                continue
            now = time.time()
            for seg in segs:
                if seg.get("ongoing") or seg.get("end") is None:
                    continue
                start, end = int(seg["start"]), int(seg["end"])
                dur = end - start
                if dur < 2:
                    continue
                # 等事件结束后短暂缓冲，并严格等覆盖到结束时刻的录像分段封口
                if now - end < 3:
                    continue
                key = f"{start}-{end}"
                with _auto_lock:
                    cur = (load_auto_state().get("saved") or {}).get(key)
                if cur and cur.get("status") == "done":
                    continue
                attempts = int((cur or {}).get("attempts") or 0) + 1
                if cur and cur.get("status") == "failed":
                    if attempts > 12 or now < float(cur.get("next_try") or 0):
                        continue
                index = int(seg.get("index") or 0)
                if index <= 0:
                    continue
                folder = _auto_session_dir(session_start)
                folder.mkdir(parents=True, exist_ok=True)
                item = _auto_build_item(seg, index, session_start)
                final_name = build_item_filename(item, exam_meta())
                dst = folder / final_name
                try:
                    reused = False
                    if dst.exists() and dst.stat().st_size > 10000:
                        old_info = ffprobe_info(dst)
                        if old_info["duration"] >= max(1.0, dur - 2.5):
                            info = old_info
                            reused = True
                    if not reused:
                        _auto_log(f"开始保存 第{index}位 {start}-{end}（{dur}秒） -> {final_name}")
                        _wait_recordings_indexed(start, end, timeout=120)
                        internal = "tmpauto_" + str(start)[-9:] + f"_{index}"
                        info = _export_frigate_clip(start, end, internal, dst, expected=dur,
                                                    timeout=1200, min_ratio=0.95)
                    mark_readonly(dst)
                    rec = {
                        "status": "done", "start": start, "end": end, "index": index,
                        "file": str(dst), "final_name": final_name,
                        "duration": round(float(info.get("duration") or 0), 2),
                        "has_audio": bool(info.get("has_audio")),
                        "size_mb": round(dst.stat().st_size / 1048576, 2),
                        "saved_at": time.time(), "attempts": attempts,
                    }
                    _auto_mark(key, rec, session_start)
                    _auto_log(f"已保存 第{index}位 {final_name} 时长{rec['duration']}秒 "
                              f"音频={'有' if rec['has_audio'] else '无'} {rec['size_mb']}MB")
                except Exception as e:
                    next_try = time.time() + min(30, 3 * attempts)
                    rec = {
                        "status": "failed", "start": start, "end": end, "index": index,
                        "file": str(dst), "final_name": final_name,
                        "error": str(e)[:300], "attempts": attempts,
                        "next_try": next_try, "saved_at": None,
                    }
                    _auto_mark(key, rec, session_start)
                    _auto_log(f"保存失败 第{index}位 第{attempts}次：{e}")
        except Exception as e:
            if time.time() - last_err_log > 30:
                _auto_log(f"watcher 异常：{e}")
                last_err_log = time.time()


def _is_transient_export_error(msg):
    low = str(msg or "").lower()
    hints = (
        "actively refused", "connection refused", "urlopen error", "timed out",
        "timeout", "connection reset", "remote end closed", "temporarily unavailable",
        "name or service not known", "winerror 10061", "winerror 10054",
        "frigate 返回 0", "frigate 返回 500", "frigate 返回 502",
        "frigate 返回 503", "frigate 返回 504", "bad gateway",
        "service unavailable", "gateway timeout",
    )
    return any(h in low for h in hints)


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
            retry_started = time.time()
            retries = 0
            while True:
                it["status"] = "running"
                it["error"] = None
                save_batch(b)
                try:
                    process_batch_item(it)
                    it["status"] = "done"
                    update_manifest_for_item(it, b)
                    break
                except Exception as e:
                    msg = str(e)
                    # Docker/Frigate 短暂退出或重启不应把考生直接记为导出失败：
                    # 20 分钟内自动重试，配合 frigate_watchdog 恢复容器。
                    if _is_transient_export_error(msg) and time.time() - retry_started < 1200:
                        retries += 1
                        it["status"] = "pending"
                        it["error"] = f"Frigate 暂时不可用，自动重试第 {retries} 次：{msg[:220]}"
                        save_batch(b)
                        time.sleep(5)
                        nb = load_batch()
                        if not nb or nb.get("id") != batch_id:
                            aborted = True
                            break
                        continue
                    it["status"] = "failed"
                    it["error"] = msg[:300]
                    break
            save_batch(b)
            if aborted:
                break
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


def _review_busy(b):
    return bool(b and b.get("status") in ("queued", "running"))


def _reindex_batch(b):
    items = [it for it in b.get("items", []) if not it.get("removed")]
    items.sort(key=lambda x: (int(x.get("start") or 0), 0 if x.get("source") == "frigate" else 1))
    for i, it in enumerate(items, 1):
        it["index"] = i
    b["items"] = items


def review_save(body):
    incoming = body.get("items") or []
    with _lock:
        b = load_batch()
        if not b:
            return {"ok": False, "error": "没有可校对的导出批次"}
        if _review_busy(b):
            return {"ok": False, "error": "导出进行中，请等当前批次完成后再校对"}
        dst_dir = Path(load_settings().get("export_dir") or EXPORTS_DIR)
        dst_dir.mkdir(parents=True, exist_ok=True)
        by_key = {it["key"]: it for it in b["items"]}
        meta = exam_meta()
        requeued = False
        for row in incoming:
            it = by_key.get(row.get("key"))
            if not it:
                continue
            f = it.setdefault("fields", {})
            for k in ("seq", "clazz", "student_id", "name"):
                if k in row:
                    f[k] = str(row.get(k) or "").strip()
            if "exam_status" in row:
                es = str(row.get("exam_status") or "").strip()
                if es in ("正常", "缺考", "补录"):
                    it["exam_status"] = es
            # Frigate 分段支持修改起止时间（秒级时间戳）；修改后需要重新从 Frigate 导出
            time_changed = False
            if it.get("source") == "frigate" and row.get("start") is not None and row.get("end") is not None:
                try:
                    ns, ne = int(row.get("start")), int(row.get("end"))
                    if ne > ns + 1 and (ns != int(it.get("start") or 0) or ne != int(it.get("end") or 0)):
                        if it.get("file") and Path(it["file"]).exists():
                            it["old_file"] = it["file"]
                        it["start"] = ns
                        it["end"] = ne
                        it["duration"] = ne - ns
                        it["has_audio"] = None
                        it["sha256"] = None
                        it["file"] = None
                        it["status"] = "pending"
                        it["error"] = None
                        time_changed = True
                        requeued = True
                except Exception:
                    pass
            has_any = bool(f.get("name") or f.get("student_id") or f.get("seq"))
            it["match"] = "人工校对" if has_any else "待定"
            new_name = build_item_filename(it, meta)
            old_file = Path(it["file"]) if it.get("file") else None
            new_file = dst_dir / new_name
            if not time_changed and old_file and old_file.exists() and old_file.name != new_name:
                if new_file.exists():
                    new_file = dst_dir / (Path(new_name).stem + "_" + str(it.get("start", "")) + new_file.suffix)
                try:
                    make_writable(old_file)
                    if new_file.exists():
                        remove_file_safe(new_file)
                    old_file.rename(new_file)
                    mark_readonly(new_file)
                    it["file"] = str(new_file)
                    it["final_name"] = new_file.name
                except Exception as e:
                    it["final_name"] = new_name
                    it["rename_error"] = str(e)[:200]
            else:
                it["final_name"] = new_name
            if it.get("status") == "done":
                update_manifest_for_item(it, b)
        if requeued:
            b["status"] = "queued"
            b["error"] = None
            save_batch(b)
            start_batch_worker()
            return {"ok": True, "batch": b, "requeued": True,
                    "message": "已保存校对，修改了时间段的条目正在重新导出"}
        save_batch(b)
        rebuild_manifest_csv()
        return {"ok": True, "batch": b, "requeued": False}


def review_merge(body):
    """合并相邻两个 Frigate 分段：当前段吸收下一段时间范围，下一段移除。"""
    key, next_key = body.get("key"), body.get("next_key")
    with _lock:
        b = load_batch()
        if not b:
            return {"ok": False, "error": "没有可校对的导出批次"}
        if _review_busy(b):
            return {"ok": False, "error": "导出进行中，请稍候"}
        items = b["items"]
        idx = next((i for i, it in enumerate(items) if it.get("key") == key), None)
        nidx = next((i for i, it in enumerate(items) if it.get("key") == next_key), None)
        if idx is None or nidx is None or idx == nidx:
            return {"ok": False, "error": "找不到要合并的相邻分段"}
        cur, nxt = items[idx], items[nidx]
        if cur.get("source") != "frigate" or nxt.get("source") != "frigate":
            return {"ok": False, "error": "只能合并两个 Frigate 考生段"}
        if int(nxt.get("start") or 0) < int(cur.get("start") or 0):
            cur, nxt = nxt, cur
        olds = [x for x in (cur.get("file"), nxt.get("file")) if x and Path(x).exists()]
        cur["old_files"] = list(set((cur.get("old_files") or []) + olds))
        cur["start"] = min(int(cur["start"]), int(nxt["start"]))
        cur["end"] = max(int(cur["end"]), int(nxt["end"]))
        cur["duration"] = cur["end"] - cur["start"]
        cur["has_audio"] = None
        cur["sha256"] = None
        cur["file"] = None
        cur["status"] = "pending"
        cur["error"] = None
        cur["merged_from"] = (cur.get("merged_from") or []) + [nxt.get("key")]
        recs = load_manifest_records()
        recs.pop(nxt.get("key"), None)
        save_manifest_records(recs)
        items.remove(nxt)
        _reindex_batch(b)
        meta = exam_meta()
        cur["final_name"] = build_item_filename(cur, meta)
        b["status"] = "queued"
        b["error"] = None
        save_batch(b)
        start_batch_worker()
        return {"ok": True, "batch": b, "requeued": True}


def review_split(body):
    """在指定时间点把一个 Frigate 考生段拆成两段（两段都会重新导出）。"""
    key = body.get("key")
    try:
        at = int(body.get("at"))
    except Exception:
        return {"ok": False, "error": "拆分时间无效"}
    with _lock:
        b = load_batch()
        if not b:
            return {"ok": False, "error": "没有可校对的导出批次"}
        if _review_busy(b):
            return {"ok": False, "error": "导出进行中，请稍候"}
        items = b["items"]
        idx = next((i for i, it in enumerate(items) if it.get("key") == key), None)
        if idx is None:
            return {"ok": False, "error": "找不到要拆分的分段"}
        cur = items[idx]
        if cur.get("source") != "frigate":
            return {"ok": False, "error": "只能拆分 Frigate 考生段"}
        start, end = int(cur.get("start") or 0), int(cur.get("end") or 0)
        if not (start + 1 < at < end - 1):
            return {"ok": False, "error": "拆分时间必须位于该段起止时间之间"}
        old_end = end
        old_file = cur.get("file")
        cur["old_files"] = list(set((cur.get("old_files") or []) + ([old_file] if old_file and Path(old_file).exists() else [])))
        cur["end"] = at
        cur["duration"] = at - start
        cur["file"] = None
        cur["has_audio"] = None
        cur["sha256"] = None
        cur["status"] = "pending"
        cur["error"] = None
        new_it = json.loads(json.dumps(cur, ensure_ascii=False))
        new_it["key"] = f"{key}-split-{int(time.time() * 1000) % 100000000}"
        new_it["start"] = at
        new_it["end"] = old_end
        new_it["duration"] = old_end - at
        new_it["event_ids"] = ""
        new_it["old_file"] = None
        new_it["old_files"] = []
        new_it["file"] = None
        new_it["sha256"] = None
        new_it["status"] = "pending"
        new_it["error"] = None
        new_it["match"] = "待定"
        new_it["exam_status"] = "正常"
        f = new_it.get("fields") or {}
        new_it["fields"] = {"seq": "", "clazz": f.get("clazz", ""), "student_id": "", "name": ""}
        new_it["merged_from"] = []
        items.insert(idx + 1, new_it)
        _reindex_batch(b)
        meta = exam_meta()
        cur["final_name"] = build_item_filename(cur, meta)
        new_it["final_name"] = build_item_filename(new_it, meta)
        b["status"] = "queued"
        b["error"] = None
        save_batch(b)
        start_batch_worker()
        return {"ok": True, "batch": b, "requeued": True}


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
           "last_segment_end": None, "last_segment_age": None, "checked_at": now,
           "audio_ok": None}
    sess = load_session()
    phase = sess.get("phase") or "idle"
    if not fr_ok:
        res["state"] = "unknown"
    elif phase == "recording" and sess.get("record_paused"):
        res["state"] = "paused"
        res["active"] = False
        res["paused"] = True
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
                latest = sorted(segs, key=lambda x: float(x.get("start_time") or 0))[-1] if segs else None
                if latest and isinstance(latest.get("has_audio"), bool):
                    res["audio_ok"] = latest.get("has_audio")
                fps_ok = camera_fps is not None and camera_fps > 0
                frigate_active = bool(fps_ok and last and (now - last) <= 18)
                res["frigate_active"] = frigate_active
                if phase in ("preparing", "recording", "exporting"):
                    # 考试模式下 Frigate 应连续录像；刚开考/刚恢复自动录像的前 20 秒等首段录像落盘，避免误报已停止
                    just_started = phase == "recording" and sess.get("start_at") and (now - float(sess["start_at"])) <= 20
                    just_resumed = phase == "recording" and sess.get("record_resumed_at") and \
                        (now - float(sess["record_resumed_at"])) <= 20
                    active = bool(frigate_active or ((just_started or just_resumed) and fps_ok))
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
    cap_status = load_capture_status()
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
        "encoder": {
            "mode": str(s.get("encoder_mode") or "auto"),
            "active": str(s.get("last_encoder") or ""),
            "hardware_available": hardware_encoder_candidates(),
        },
    }
    cam_fps = None
    try:
        if CAPTURE_PID.exists():
            pid = int(CAPTURE_PID.read_text().strip())
            alive = pid_alive(pid)
            info["capture"] = {"running": alive, "pid": pid if alive else None}
            if alive and cap_status.get("ok"):
                if cap_status.get("warning"):
                    info["capture"]["warning"] = cap_status["warning"]
            elif not alive and cap_status.get("ok") is False:
                info["capture"]["error"] = cap_status.get("error") or ""
    except Exception:
        pass
    if not info["capture"].get("running") and "error" not in info["capture"] \
            and cap_status.get("ok") is False:
        info["capture"]["error"] = cap_status.get("error") or ""
    try:
        du = shutil.disk_usage(str(MEDIA_DIR if MEDIA_DIR.exists() else ROOT))
        gb = 1024 ** 3
        info["disk"] = {"total_gb": round(du.total / gb, 1), "free_gb": round(du.free / gb, 1),
                        "used_pct": round(du.used / du.total * 100, 1)}
    except Exception:
        pass
    try:
        fr = frigate()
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
                    current_items = [e for e in items if int(e.get("date") or 0) >= SERVER_BOOT_TS]
                    info["frigate"]["exports_active"] = [e for e in current_items if e.get("in_progress")]
                    info["export_jobs"] = [{"id": e.get("id"), "name": e.get("name"),
                                            "in_progress": e.get("in_progress")} for e in current_items[-10:]]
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
    info["thresholds"] = {"low_disk_gb": float(s.get("low_disk_gb", 2.0) or 2.0)}
    try:
        info["alerts"] = compute_alerts(info)
    except Exception as e:
        info["alerts"] = []
    try:
        info["update"] = update_status_view()
    except Exception:
        info["update"] = {"available": False}
    info["recovery"] = {
        "needed": bool((info.get("exam") or {}).get("needs_recovery")),
        "phase": (info.get("exam") or {}).get("phase"),
        "start_at": (info.get("exam") or {}).get("start_at"),
        "interrupted_at": (info.get("exam") or {}).get("interrupted_at"),
    }
    return info


# ---------------------------------------------------------------- 考前自检 / 试录
_selfcheck_lock = threading.Lock()
_selfcheck_running = False


def load_selfcheck_result():
    if SELFCHECK_RESULT.exists():
        try:
            return json.loads(SELFCHECK_RESULT.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_selfcheck_result(r):
    SELFCHECK_DIR.mkdir(parents=True, exist_ok=True)
    SELFCHECK_RESULT.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")


def selfcheck_zone_info():
    if not CONFIG_YAML.exists():
        return "warn", "未找到 data/config/config.yaml", "首次启动或开始考试后会生成配置"
    try:
        text = CONFIG_YAML.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"(?ms)^\s+exam_zone:\s*\n(.*?)(?=^\s{0,4}\S|\Z)", text)
        if not m:
            return "warn", "配置中未找到 exam_zone", "请确认 Frigate 配置包含 exam_zone"
        cm = re.search(r"coordinates:\s*[\"']?([0-9,.\s]+)[\"']?", m.group(1))
        if not cm:
            return "warn", "未读到 exam_zone 坐标", "请在 Frigate 界面检查考区配置"
        coord = cm.group(1).strip()
        if coord.replace(" ", "") == "0,0,1,0,1,1,0,1":
            return "warn", "当前考区为默认整幅画面", "考前建议在 Frigate 界面按实际舞台画好考区框（重写配置会自动保留）"
        return "pass", f"已保存自定义考区坐标: {coord}", ""
    except Exception as e:
        return "warn", "读取考区配置失败", str(e)[:160]


def measure_audio_level():
    """从当前 RTSP 流采样 1.2 秒，返回平均/最大音量（dB）。"""
    if not _bin_exists(FFMPEG):
        return {"ok": False, "error": "找不到 ffmpeg"}
    if not tcp_open(RTSP_PORT):
        return {"ok": False, "error": "RTSP 未监听"}
    try:
        cmd = [str(FFMPEG), "-hide_banner", "-nostdin", "-rtsp_transport", "tcp",
               "-i", RTSP_URL, "-t", "1.2", "-vn", "-af", "volumedetect", "-f", "null", "-"]
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=12, creationflags=CREATE_NO_WINDOW)
        text = (p.stderr or "") + (p.stdout or "")
        mean = re.search(r"mean_volume:\s*(-?[0-9.]+)\s*dB", text)
        peak = re.search(r"max_volume:\s*(-?[0-9.]+)\s*dB", text)
        if not mean:
            return {"ok": False, "error": "未检测到音轨或无法读取音量"}
        return {"ok": True, "mean_db": float(mean.group(1)),
                "max_db": float(peak.group(1)) if peak else None}
    except Exception as e:
        return {"ok": False, "error": str(e)[:160]}


def run_selfcheck():
    """考前自检：确保采集/Rtsp/Frigate 可用，并返回逐项检查结果（不改变考试状态）。"""
    global _selfcheck_running
    if session_exam_mode() or load_session().get("needs_recovery"):
        return {"ok": False, "error": "考试进行中或存在待恢复考试，暂不能运行考前自检"}
    if not _selfcheck_lock.acquire(blocking=False):
        return {"ok": False, "error": "自检正在运行，请稍候"}
    _selfcheck_running = True
    checks = []
    audio_metrics = None

    def add(cid, level, title, detail, advice=""):
        checks.append({"id": cid, "level": level, "title": title, "detail": detail, "advice": advice})

    try:
        st = load_settings()
        add("time", "pass", "本机时间", datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z"),
            "如系统时间不准，请在系统设置中校准")
        if not st.get("video_device"):
            add("camera_setting", "fail", "摄像头设置", "尚未选择摄像头", "在上方「摄像头」选择后点重新识别/应用")
        else:
            add("camera_setting", "pass", "摄像头设置",
                f"{st.get('video_device')} · {st.get('width')}x{st.get('height')}@{st.get('fps')} · {st.get('bitrate_mbps')}Mbps")
        # 确保采集进程和配置可用
        cap_pid_ok = False
        try:
            if CAPTURE_PID.exists():
                cap_pid_ok = pid_alive(int(CAPTURE_PID.read_text().strip()))
        except Exception:
            pass
        cap_msg = ""
        if st.get("video_device"):
            if not cap_pid_ok:
                ok, cap_msg = start_capture(st)
                cap_pid_ok = ok
            else:
                cap_msg = "采集进程运行中"
            # 如果 Frigate 配置缺失或与当前设置不一致，同步一次（会重启 Frigate）
            try:
                old_cfg = CONFIG_YAML.read_text(encoding="utf-8") if CONFIG_YAML.exists() else ""
                new_cfg = render_config(st)
                if old_cfg != new_cfg:
                    okc, cm = sync_frigate_config(st, restart=True)
                    if not okc:
                        add("frigate_config", "fail", "Frigate 配置同步", cm, "检查 Docker 与 Frigate 容器状态")
            except Exception as e:
                add("frigate_config", "warn", "Frigate 配置同步", str(e)[:160], "")
        if cap_pid_ok:
            add("capture", "pass", "采集进程", cap_msg or "运行中")
        else:
            add("capture", "fail", "采集进程", cap_msg or "采集程序未运行",
                "检查摄像头是否被其他程序占用，或查看 log/capture/capture.log")
        mt_ok = tcp_open(RTSP_PORT)
        add("mediamtx", "pass" if mt_ok else "fail", "RTSP 转发 (mediamtx)",
            f"端口 {RTSP_PORT} 正常" if mt_ok else f"端口 {RTSP_PORT} 未监听",
            "" if mt_ok else "重新启动控制台或检查 mediamtx 是否可执行")
        fr = frigate()
        ver_ok = False
        try:
            code, ver = fr.call("GET", "/api/version", timeout=6)
            if code == 200:
                ver_ok = True
                add("frigate", "pass", "Frigate 服务", "版本 " + ver.strip().strip('"'))
            else:
                add("frigate", "fail", "Frigate 服务", f"返回 {code}", "检查 Docker 与 Frigate 容器")
        except Exception as e:
            add("frigate", "fail", "Frigate 服务", str(e)[:160], "检查 Docker 与 Frigate 容器")
        cam_fps = None
        if ver_ok and cap_pid_ok and mt_ok:
            _wait_camera_ready(12)
            try:
                c2, sb = fr.call("GET", "/api/stats", timeout=8)
                if c2 == 200:
                    stats = json.loads(sb or "{}")
                    cam_fps = (stats.get("cameras", {}).get(CAMERA, {}).get("camera_fps"))
            except Exception:
                pass
        if cam_fps is not None and cam_fps >= 1:
            add("preview", "pass", "摄像头画面", f"画面正常，约 {cam_fps} fps")
        else:
            add("preview", "fail", "摄像头画面", "未收到有效画面" if cap_pid_ok else "采集未启动",
                "检查 USB 摄像头连接、分辨率和是否被占用")
        # 麦克风电平
        if not st.get("audio_enabled"):
            add("audio", "warn", "麦克风电平", "当前关闭了录音", "如需录音请在拍摄设置中开启并选择麦克风")
        elif not ver_ok or not cap_pid_ok:
            add("audio", "fail", "麦克风电平", "无法采样（采集或 RTSP 未就绪）", "先解决采集/RTSP 问题")
        else:
            al = measure_audio_level()
            if al.get("ok"):
                audio_metrics = {"mean_db": al.get("mean_db"), "max_db": al.get("max_db")}
            if not al.get("ok"):
                add("audio", "fail", "麦克风电平", al.get("error") or "未检测到音频", "检查麦克风选择、线缆和系统输入音量")
            else:
                mean_db, max_db = al.get("mean_db"), al.get("max_db")
                txt = f"平均 {mean_db} dB" + (f" · 峰值 {max_db} dB" if max_db is not None else "")
                if max_db is not None and max_db > -45:
                    add("audio", "pass", "麦克风电平", "检测到声音：" + txt)
                else:
                    add("audio", "warn", "麦克风电平", "音量偏低：" + txt, "请在考前对着麦克风说话确认电平变化")
        # 磁盘
        try:
            du = shutil.disk_usage(str(MEDIA_DIR if MEDIA_DIR.exists() else PROJECT_ROOT))
            free_gb = du.free / (1024 ** 3)
            low = float(st.get("low_disk_gb", 2.0) or 2.0)
            if free_gb < max(low, 5):
                add("disk", "fail", "磁盘空间", f"剩余 {free_gb:.1f} GB，低于安全阈值", "清理磁盘或更换更大磁盘/导出目录")
            elif free_gb < 10:
                add("disk", "warn", "磁盘空间", f"剩余 {free_gb:.1f} GB，建议清出 10 GB 以上", "")
            else:
                add("disk", "pass", "磁盘空间", f"剩余 {free_gb:.1f} GB")
        except Exception as e:
            add("disk", "warn", "磁盘空间", str(e)[:120], "")
        # 导出目录写权限
        try:
            dst = Path(st.get("export_dir") or EXPORTS_DIR)
            dst.mkdir(parents=True, exist_ok=True)
            probe = dst / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            add("export_dir", "pass", "导出目录", str(dst))
        except Exception as e:
            add("export_dir", "fail", "导出目录", f"不可写: {str(e)[:120]}", "在设置里更换导出文件夹路径")
        zl, zt, za = selfcheck_zone_info()
        add("zone", zl, "考区 exam_zone", zt, za)
        passed = not any(c["level"] == "fail" for c in checks)
        res = {"ok": True, "passed": passed, "checked_at": time.time(),
               "checked_at_text": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "checks": checks,
               "audio_level": audio_metrics,
               "levels": {"pass": sum(1 for c in checks if c["level"] == "pass"),
                          "warn": sum(1 for c in checks if c["level"] == "warn"),
                          "fail": sum(1 for c in checks if c["level"] == "fail")}}
        old = load_selfcheck_result()
        if old.get("test"):
            res["test"] = old["test"]
        save_selfcheck_result(res)
        return res
    finally:
        _selfcheck_running = False
        try:
            _selfcheck_lock.release()
        except Exception:
            pass


def record_selfcheck_video(seconds=10):
    """试录 10 秒 RTSP 画面并 ffprobe 校验，供考前自检回放。"""
    if session_exam_mode() or load_session().get("needs_recovery"):
        return {"ok": False, "error": "考试进行中或存在待恢复考试，暂不能试录"}
    st = load_settings()
    if not st.get("video_device"):
        return {"ok": False, "error": "请先选择摄像头"}
    if not _selfcheck_lock.acquire(blocking=False):
        return {"ok": False, "error": "自检或试录正在运行，请稍候"}
    try:
        SELFCHECK_DIR.mkdir(parents=True, exist_ok=True)
        if not tcp_open(RTSP_PORT):
            ensure_mediamtx()
        cap_ok = False
        try:
            if CAPTURE_PID.exists():
                cap_ok = pid_alive(int(CAPTURE_PID.read_text().strip()))
        except Exception:
            pass
        if not cap_ok:
            ok, msg = start_capture(st)
            if not ok:
                return {"ok": False, "error": "启动采集失败: " + msg}
        if not _wait_camera_ready(20):
            return {"ok": False, "error": "等待摄像头画面超时，无法试录"}
        try:
            SELFCHECK_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        common = [str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
                  "-rtsp_transport", "tcp", "-i", RTSP_URL, "-t", str(int(seconds))]
        attempts = [
            common + ["-c", "copy", "-movflags", "+faststart", str(SELFCHECK_FILE)],
            common + ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                      "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(SELFCHECK_FILE)],
        ]
        last_err = ""
        ok_run = False
        for cmd in attempts:
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   timeout=int(seconds) + 25, creationflags=CREATE_NO_WINDOW)
                last_err = (p.stderr or p.stdout or "")[-300:]
                if p.returncode == 0 and SELFCHECK_FILE.exists() and SELFCHECK_FILE.stat().st_size > 1000:
                    ok_run = True
                    break
            except Exception as e:
                last_err = str(e)
        if not ok_run:
            return {"ok": False, "error": "试录失败: " + (last_err or "未知错误")}
        info = ffprobe_info(SELFCHECK_FILE)
        dur = float(info.get("duration") or 0)
        test = {"ok": dur >= max(3, seconds * 0.6) and bool(info.get("has_video")),
                "duration": round(dur, 2), "has_video": bool(info.get("has_video")),
                "has_audio": bool(info.get("has_audio")),
                "size_mb": round(SELFCHECK_FILE.stat().st_size / 1048576, 2),
                "tested_at": time.time(),
                "tested_at_text": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "url": f"/api/selfcheck/video?t={int(time.time())}"}
        if not test["ok"]:
            test["error"] = f"试录时长或视频流异常（{dur:.1f}s, video={info.get('has_video')}）"
        old = load_selfcheck_result()
        old["test"] = test
        save_selfcheck_result(old)
        return test
    finally:
        try:
            _selfcheck_lock.release()
        except Exception:
            pass


# ---------------------------------------------------------------- 考试报告 / 录像缺段检测
def _merge_time_ranges(ranges, tol=1.5):
    cleaned = []
    for pair in ranges or []:
        try:
            a, b = float(pair[0]), float(pair[1])
        except Exception:
            continue
        if b > a:
            cleaned.append([a, b])
    cleaned.sort()
    merged = []
    for a, b in cleaned:
        if merged and a <= merged[-1][1] + tol:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def _subtract_time_ranges(start, end, excludes):
    active = [[float(start), float(end)]]
    for a, b in _merge_time_ranges(excludes, tol=0):
        nxt = []
        for x, y in active:
            if b <= x or a >= y:
                nxt.append([x, y])
                continue
            if a > x:
                nxt.append([x, min(a, y)])
            if b < y:
                nxt.append([max(b, x), y])
        active = nxt
    return [[x, y] for x, y in active if y - x > 0.01]


def session_recording_gaps(start, end, pause_ranges=None):
    """检测录像缺段；手动暂停区间不算缺段，但会原样记录并在报告中说明。"""
    start, end = int(start), int(end)
    out = {"ok": False, "intervals": [], "gaps": [], "coverage_pct": None,
           "pause_ranges": [], "paused_sec": 0, "error": None}
    try:
        pauses = []
        for r in pause_ranges or []:
            if isinstance(r, dict):
                a, b = r.get("start"), r.get("end")
            else:
                try:
                    a, b = r[0], r[1]
                except Exception:
                    continue
            try:
                a, b = float(a or 0), float(b if b is not None else end)
            except Exception:
                continue
            a, b = max(a, start), min(b, end)
            if a > 0 and b > a:
                pauses.append([a, b])
        pauses = _merge_time_ranges(pauses, tol=0)
        out["pause_ranges"] = [[int(a), int(b)] for a, b in pauses]
        out["paused_sec"] = int(round(sum(b - a for a, b in pauses)))
        active_ranges = _subtract_time_ranges(start, end, pauses)
        fr = frigate()
        q = f"/api/{CAMERA}/recordings?after={max(0, start - 3)}&before={end + 5}"
        code, body = fr.call("GET", q, timeout=12)
        if code != 200:
            out["error"] = f"Frigate 返回 {code}"
            return out
        segs = json.loads(body or "[]")
        intervals = []
        for x in segs:
            try:
                a = float(x.get("start_time") or x.get("start") or 0)
                b = float(x.get("end_time") or x.get("start_time") or a)
            except Exception:
                continue
            a = max(a, start)
            b = min(b, end)
            if b > a:
                intervals.append([a, b])
        merged = _merge_time_ranges(intervals, tol=1.5)
        gaps = []
        covered = 0.0
        for ra, rb in active_ranges:
            pieces = []
            for a, b in merged:
                ca, cb = max(a, ra), min(b, rb)
                if cb > ca:
                    pieces.append([ca, cb])
                    covered += cb - ca
            cursor = ra
            for a, b in pieces:
                if a - cursor > 3:
                    gaps.append({"start": int(cursor), "end": int(a), "duration": int(a - cursor)})
                cursor = max(cursor, b)
            tail = rb - cursor
            tail_limit = 5 if abs(rb - end) < 0.01 else 3
            if tail > tail_limit:
                gaps.append({"start": int(cursor), "end": int(rb), "duration": int(tail)})
        active_total = max(0.01, sum(b - a for a, b in active_ranges))
        out.update({"ok": True, "intervals": merged, "gaps": gaps,
                    "coverage_pct": round(min(100.0, covered / active_total * 100), 1)})
    except Exception as e:
        out["error"] = str(e)[:200]
    return out


def build_report_data():
    s = load_session()
    b = load_batch()
    meta = exam_meta()
    settings = load_settings()
    acc = load_account() if ACCOUNT_FEATURE_ENABLED else {}
    operator = (acc.get("operator") or {}).get("display_name") or (acc.get("operator") or {}).get("username") \
        or settings.get("operator_name") or "本地操作员"
    items = []
    if b:
        for it in b.get("items", []):
            fp = Path(it.get("file") or "")
            exists = bool(it.get("file") and fp.exists())
            sha = it.get("sha256") or ""
            size_mb = it.get("file_size_mb")
            if exists and not sha:
                sha = sha256_file(fp)
                it["sha256"] = sha
            if exists and size_mb is None:
                try:
                    size_mb = round(fp.stat().st_size / 1048576, 2)
                except Exception:
                    pass
            f = it.get("fields") or {}
            items.append({
                "index": it.get("index"), "key": it.get("key"), "source": it.get("source"),
                "start": it.get("start"), "end": it.get("end"),
                "time_range": f"{datetime.fromtimestamp(int(it['start'])).strftime('%Y-%m-%d %H:%M:%S')} – "
                              f"{datetime.fromtimestamp(int(it['end'])).strftime('%H:%M:%S')}" if it.get("start") and it.get("end") else "",
                "duration": it.get("duration"), "has_audio": it.get("has_audio"),
                "fields": f, "match": it.get("match"), "exam_status": it.get("exam_status") or "正常",
                "final_name": it.get("final_name"), "file": it.get("file"), "exists": exists,
                "status": it.get("status"), "error": it.get("error"),
                "file_size_mb": size_mb, "sha256": sha,
            })
    start, end = s.get("start_at"), s.get("end_at")
    pause_ranges = _normalized_pause_ranges(s, end) if s.get("pause_ranges") else []
    gap_info = session_recording_gaps(start, end, pause_ranges) if (start and end and not s.get("needs_recovery")) else \
        {"ok": False, "gaps": [], "coverage_pct": None, "pause_ranges": [], "paused_sec": 0,
         "error": "考试尚未结束或存在待恢复状态"}
    issues = []
    if s.get("needs_recovery"):
        issues.append({"level": "bad", "text": "上次考试异常中断，尚未选择继续或结束处理"})
    if s.get("stop_reason"):
        issues.append({"level": "warn", "text": "结束/停止说明：" + str(s.get("stop_reason"))})
    if s.get("resumed_at"):
        issues.append({"level": "warn", "text": f"考试曾在异常中断后恢复录制（中断时间 {datetime.fromtimestamp(int(s['interrupted_at'])).strftime('%H:%M:%S') if s.get('interrupted_at') else '未知'}，恢复 {datetime.fromtimestamp(int(s['resumed_at'])).strftime('%H:%M:%S')}），中断期间无录像"})
    if s.get("forced_start"):
        issues.append({"level": "warn", "text": "本场考试在自检未通过/未完成的情况下被强制开始"})
    if s.get("export_status") == "failed" and s.get("export_error"):
        issues.append({"level": "bad", "text": "整场录像导出失败：" + str(s.get("export_error"))})
    if gap_info.get("error") and start and end and not s.get("needs_recovery"):
        issues.append({"level": "warn", "text": "录像时间轴检查失败：" + str(gap_info.get("error"))})
    for p in gap_info.get("pause_ranges") or []:
        try:
            pa, pb = int(p[0]), int(p[1])
            issues.append({"level": "warn", "text":
                f"自动录像已手动暂停：{datetime.fromtimestamp(pa).strftime('%H:%M:%S')}–"
                f"{datetime.fromtimestamp(pb).strftime('%H:%M:%S')}（{pb - pa} 秒），"
                "暂停期间无录像，不计入缺段"})
        except Exception:
            pass
    for g in gap_info.get("gaps") or []:
        issues.append({"level": "bad", "text": f"录像存在缺段：{datetime.fromtimestamp(g['start']).strftime('%H:%M:%S')}–{datetime.fromtimestamp(g['end']).strftime('%H:%M:%S')}（{g['duration']} 秒）"})
    if b:
        for it in items:
            if it["status"] == "failed":
                issues.append({"level": "bad", "text": f"第 {it['index']} 段导出失败：{it.get('error') or '未知错误'}"})
            elif it["status"] == "done" and not it["exists"]:
                issues.append({"level": "bad", "text": f"第 {it['index']} 段文件缺失：{it.get('final_name')}"})
            if it["status"] == "done" and it.get("has_audio") is False and settings.get("audio_enabled"):
                issues.append({"level": "warn", "text": f"第 {it['index']} 段无音轨：{it.get('final_name')}"})
            if it["status"] == "done" and it.get("source") == "frigate" and it.get("duration") is not None:
                try:
                    exp = float(it["end"]) - float(it["start"])
                    got = float(it["duration"])
                    if exp > 0 and exp - got > 2.0:
                        issues.append({"level": "bad", "text":
                            f"第 {it['index']} 段导出时长 {got:.1f} 秒，比考生段应有时长 {exp:.0f} 秒少 {exp - got:.1f} 秒（录像缺段）"})
                except Exception:
                    pass
    done = sum(1 for x in items if x["status"] == "done")
    failed = sum(1 for x in items if x["status"] == "failed")
    no_audio = sum(1 for x in items if x["status"] == "done" and x.get("has_audio") is False)
    overall_ok = (not any(x["level"] == "bad" for x in issues)) and (not s.get("needs_recovery"))
    return {
        "generated_at": time.time(),
        "generated_at_text": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "room": meta.get("room"), "exam_session": meta.get("session"), "operator": operator,
        "session": s, "batch": b, "items": items, "gap_info": gap_info,
        "issues": issues, "overall_ok": overall_ok,
        "stats": {"total": len(items), "done": done, "failed": failed, "no_audio": no_audio},
    }


def report_html(download=False):
    d = build_report_data()
    esc = lambda x: html.escape(str(x if x is not None else ""))
    s = d["session"]
    b = d["batch"]
    def fmt_ts(ts):
        try:
            return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return "-"
    overall = "通过" if d["overall_ok"] else "存在异常"
    overall_cls = "ok" if d["overall_ok"] else "bad"
    issues_html = "".join(
        f'<li class="{esc(x["level"])}">{esc(x["text"])}</li>' for x in d["issues"]
    ) or '<li class="ok">未发现异常</li>'
    full_files = []
    try:
        dst = Path(load_settings().get("export_dir") or EXPORTS_DIR)
        if s.get("export_name") and dst.exists():
            for f in dst.iterdir():
                if f.is_file() and s.get("export_name") in f.name:
                    full_files.append(f)
    except Exception:
        pass
    full_rows = "".join(
        f"<tr><td>整场录像</td><td>{esc(f.name)}</td><td>{round(f.stat().st_size/1048576, 2)}</td>"
        f"<td>-</td><td><code>{esc(sha256_file(f))}</code></td><td>已保存</td></tr>"
        for f in full_files
    )
    item_rows = "".join(
        f"<tr><td>{esc(it['index'])}</td><td>{'手动' if it['source']=='manual' else 'Frigate'}</td>"
        f"<td>{esc(it['time_range'])}</td><td>{esc(it['duration'])}</td><td>{'有' if it['has_audio'] else '无'}</td>"
        f"<td>{esc((it['fields'] or {}).get('seq',''))} / {esc((it['fields'] or {}).get('name',''))}</td>"
        f"<td>{esc(it['match'])}</td><td>{esc(it['exam_status'])}</td><td>{esc(it['status'])}</td>"
        f"<td>{esc(it['final_name'])}{'<br><small class=bad>' + esc(it['error']) + '</small>' if it['error'] else ''}</td>"
        f"<td>{esc(it['file_size_mb'] or '')}</td><td class='sha'>{esc(it['sha256'] or '未生成')}</td></tr>"
        for it in d["items"]
    )
    gaps_html = ""
    if d.get("gap_info", {}).get("gaps"):
        gaps_html = "<p class='bad'>发现录像缺段：" + "、".join(
            f"{fmt_ts(g['start'])[-8:]}–{fmt_ts(g['end'])[-8:]}（{g['duration']} 秒）"
            for g in d["gap_info"]["gaps"]) + "</p>"
    elif d.get("gap_info", {}).get("coverage_pct") is not None:
        gaps_html = f"<p class='ok'>时间轴覆盖 {d['gap_info']['coverage_pct']}%，未发现超过 3 秒的录像缺段。</p>"
    css = """
    *{box-sizing:border-box}body{margin:0;background:#eef2f7;color:#0f172a;font-family:"Segoe UI","PingFang SC","Microsoft YaHei",system-ui,sans-serif;font-size:13px;line-height:1.55}
    .wrap{max-width:1180px;margin:0 auto;padding:24px}.card{background:#fff;border:1px solid #e2e8f0;border-radius:18px;padding:20px 22px;margin-bottom:14px;box-shadow:0 8px 24px rgba(15,23,42,.05)}
    h1{font-size:22px;margin:0 0 4px}h2{font-size:15px;margin:0 0 10px;color:#334155}.sub{color:#64748b;font-size:12px}
    .banner{border-radius:14px;padding:12px 15px;margin-bottom:14px;font-weight:700}.banner.ok{background:#dcfce7;color:#166534}.banner.bad{background:#ffe4e6;color:#9f1239}
    .grid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-top:12px}.kv{background:#f8fafc;border:1px solid #eef2f7;border-radius:12px;padding:10px 12px}.kv b{display:block;font-size:11px;color:#64748b;font-weight:600}.kv span{font-size:14px;font-weight:700}
    table{width:100%;border-collapse:collapse;font-size:11.5px}th,td{padding:7px 6px;border-bottom:1px solid #eef2f7;text-align:left;vertical-align:top}th{color:#64748b;font-size:10.5px;background:#f8fafc;white-space:nowrap}
    code,.sha{font-family:ui-monospace,Consolas,monospace;font-size:10px;word-break:break-all}.bad{color:#be123c}.ok{color:#15803d}.warn{color:#b45309}
    ul{margin:8px 0 0;padding-left:20px}li{margin:3px 0}.tools{display:flex;gap:8px;margin-bottom:14px}.btn{display:inline-block;text-decoration:none;border:1px solid #cbd5e1;background:#fff;color:#0f172a;border-radius:10px;padding:8px 13px;font-weight:650;cursor:pointer}.btn.primary{background:#2563eb;border-color:#2563eb;color:#fff}
    @media print{body{background:#fff}.wrap{max-width:none;padding:0}.card{box-shadow:none;border:0;padding:0 0 10px;break-inside:avoid}.tools{display:none}table{font-size:10px}th,td{padding:3px 4px}}
    @media(max-width:720px){.grid{grid-template-columns:1fr 1fr}.wrap{padding:12px}}
    """
    body = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>考试录像完整性报告</title><style>{css}</style></head><body><div class="wrap">
    <div class="tools"><button class="btn primary" onclick="window.print()">打印 / 导出 PDF</button><a class="btn" href="/report?download=1">下载 HTML</a><a class="btn" href="/">返回控制台</a><a class="btn" href="/review">人工校对页</a></div>
    <div class="card"><h1>考试录像完整性报告</h1><div class="sub">生成时间 {esc(d['generated_at_text'])} · 本报告由本地录像系统自动生成</div>
      <div class="banner {overall_cls}">完整性结论：{overall} · 导出 {d['stats']['done']}/{d['stats']['total']} · 失败 {d['stats']['failed']} · 无音轨 {d['stats']['no_audio']}</div>
      <div class="grid">
        <div class="kv"><b>考场</b><span>{esc(d['room'] or '未填写')}</span></div>
        <div class="kv"><b>场次</b><span>{esc(d['exam_session'] or '未填写')}</span></div>
        <div class="kv"><b>操作员</b><span>{esc(d['operator'])}</span></div>
        <div class="kv"><b>录制时长</b><span>{esc((s.get('end_at') or 0) - (s.get('start_at') or 0) if s.get('start_at') and s.get('end_at') else '-')} 秒</span></div>
        <div class="kv"><b>考试开始</b><span>{esc(fmt_ts(s.get('start_at')))}</span></div>
        <div class="kv"><b>考试结束</b><span>{esc(fmt_ts(s.get('end_at')))}</span></div>
        <div class="kv"><b>整场导出</b><span>{esc(s.get('export_status') or '-')}</span></div>
        <div class="kv"><b>导出批次</b><span>{esc(b.get('label') if b else '无')}</span></div>
      </div>
      <h2 style="margin-top:16px">异常与提示</h2><ul>{issues_html}</ul>{gaps_html}
    </div>
    <div class="card"><h2>整场录像文件</h2><table><thead><tr><th>类型</th><th>文件名</th><th>大小(MB)</th><th>时长(秒)</th><th>SHA256</th><th>状态</th></tr></thead><tbody>{full_rows or '<tr><td colspan="6" class="warn">未找到整场录像文件</td></tr>'}</tbody></table></div>
    <div class="card"><h2>考生段与手动素材</h2><table><thead><tr><th>#</th><th>来源</th><th>起止时间</th><th>时长</th><th>音轨</th><th>序号/姓名</th><th>对号</th><th>考试状态</th><th>导出</th><th>文件名</th><th>MB</th><th>SHA256</th></tr></thead><tbody>{item_rows or '<tr><td colspan="12" class="warn">还没有导出批次</td></tr>'}</tbody></table></div>
    <div class="card"><h2>校验说明</h2><div class="sub">SHA256 用于核对导出文件是否被修改；导出文件默认只读。时间轴缺段检测阈值为 3 秒，检测基于 Frigate 录像片段记录；考试中手动暂停自动录像的时间段不计入缺段，但会在问题列表中注明。如对分段起止时间或考生信息有疑问，请到「人工校对页」修改并重新导出后再打印本报告。</div></div>
    </div></body></html>"""
    return body, d


# ---------------------------------------------------------------- 告警 / 恢复 / 防休眠 / 低磁盘保护
def load_update_status():
    if UPDATE_STATUS_FILE.exists():
        try:
            return json.loads(UPDATE_STATUS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"available": False, "message": "尚未运行自动更新检查"}


def compute_alerts(o):
    alerts = []
    s = load_settings()
    st = o.get("settings") or s
    exam = o.get("exam") or {}
    phase = exam.get("phase") or "idle"
    disk = o.get("disk") or {}
    fr = o.get("frigate") or {}
    rec = o.get("recording") or {}
    low = float(st.get("low_disk_gb", 2.0) or 2.0)

    def add(level, code, title, detail=""):
        alerts.append({"level": level, "code": code, "title": title, "detail": detail})

    if exam.get("needs_recovery"):
        add("bad", "recovery", "上次考试异常中断，等待处理",
            "请选择「继续本场录制」或「立即结束并整理导出」")
    free_gb = disk.get("free_gb")
    if free_gb is not None:
        if free_gb < low:
            add("bad", "disk_low", f"磁盘仅剩 {free_gb} GB",
                f"低于自动收尾阈值 {low} GB，考试中会自动停止并导出")
        elif free_gb < 5:
            add("bad", "disk", f"磁盘空间不足：剩余 {free_gb} GB", "请立即清理磁盘或更换导出目录")
        elif free_gb < 10:
            add("warn", "disk", f"磁盘剩余 {free_gb} GB", "建议清出 10 GB 以上空间")
    cap = o.get("capture") or {}
    if not cap.get("running") and cap.get("error"):
        add("bad", "capture", "摄像头采集启动失败", str(cap.get("error"))[:180])
    elif cap.get("warning"):
        add("warn", "audio", "麦克风不可用，当前仅采集画面", str(cap.get("warning"))[:180])
    if phase in ("preparing", "recording"):
        if not cap.get("running"):
            add("bad", "capture", "采集程序已停止", "摄像头没有在向录像系统推流")
        if not (o.get("mediamtx") or {}).get("listening"):
            add("bad", "mediamtx", "RTSP 转发服务未监听", "请检查 mediamtx")
        if not fr.get("ok"):
            add("bad", "frigate", "Frigate 未连接", str(fr.get("error") or "录像检测服务离线"))
        cam = fr.get("camera") or {}
        if fr.get("ok") and not (cam.get("camera_fps") or 0) > 0:
            add("bad", "preview", "摄像头无画面", "画面帧率为 0，请检查摄像头连接或占用")
        if phase == "recording" and rec.get("state") == "stopped":
            add("bad", "recording", "Frigate 录像已停止", "考试进行中但没有新的录像片段写入")
        if phase == "recording" and exam.get("record_paused"):
            add("warn", "record_paused", "自动录像已暂停",
                "考试仍在进行，暂停期间不会写入录像；处理完后请点击「恢复自动录像」")
        if phase == "recording" and not exam.get("record_paused") and \
                st.get("audio_enabled") and rec.get("audio_ok") is False:
            add("bad", "audio", "最近录像片段没有音轨", "请检查麦克风连接与输入电平")
    elif phase == "exporting":
        add("warn", "exporting", "整场录像正在导出", "请勿关闭控制台，等待导出完成")
    elif fr and not fr.get("ok") and fr.get("error"):
        add("warn", "frigate", "Frigate 离线", "开始考试前请先启动控制台/检查 Docker")
    return alerts


def _archive_previous_exports():
    """把上一次运行留下的导出文件移到 data/previous_runs，界面上保持全新空列表。"""
    try:
        dst = Path(load_settings().get("export_dir") or EXPORTS_DIR)
    except Exception:
        dst = EXPORTS_DIR
    if not dst.exists():
        return
    items = []
    try:
        for f in dst.iterdir():
            if f.is_file() and (f.suffix.lower() in VIDEO_EXTS or f.name == "manifest.csv"
                                or f.name.startswith("考试报告_")):
                items.append(f)
            elif f.is_dir() and f.name in ("manual", AUTO_DIR_NAME):
                items.append(f)
    except Exception:
        return
    if not items:
        return
    # 归档目录必须与导出目录在同一卷：同卷只需重命名（毫秒级），不会在启动时
    # 跨盘复制几 GB 录像把控制台启动拖到超过启动器 25 秒等待上限。
    base = dst.parent / ".previous_runs"
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    arch = base / ts / "exports"
    n = 1
    while arch.parent.exists():
        arch = base / f"{ts}_{n}" / "exports"
        n += 1
    arch.mkdir(parents=True, exist_ok=True)

    def _move_all():
        for p in items:
            try:
                shutil.move(str(p), str(arch / p.name))
            except Exception:
                # 归档失败时至少不要让它出现在本次已保存列表里
                try:
                    if p.is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        remove_file_safe(p)
                except Exception:
                    pass

    # 正常情况下同卷重命名非常快；即使是慢盘/网络盘，也不能阻塞控制台监听启动。
    t = threading.Thread(target=_move_all, daemon=True)
    t.start()
    t.join(timeout=1.5)


def reset_runtime_state_on_boot():
    """每次打开控制台都重置为全新考场：清空考生段、考务信息与已保存录像记录。"""
    _archive_previous_exports()
    for f in (ROSTER_FILE, BATCH_FILE, MANUAL_FILE, HISTORY_FILE,
              MANIFEST_RECORDS, SELFCHECK_RESULT, SELFCHECK_FILE, AUTO_STATE_FILE):
        try:
            remove_file_safe(f)
        except Exception:
            pass
    try:
        save_session(dict(_IDLE_SESSION, stop_reason="控制台启动，已重置为全新状态"))
    except Exception:
        pass
    try:
        save_manual_record(dict(_IDLE_MANUAL))
    except Exception:
        pass
    try:
        save_export_state({"copied": {}})
    except Exception:
        pass
    try:
        st = load_settings()
        changed = False
        for k in ("exam_room", "exam_session", "manual_dir", "last_encoder"):
            if st.get(k):
                st[k] = ""
                changed = True
        if changed:
            save_settings(st)
    except Exception:
        pass
    try:
        _seg_cache.update({"key": None, "ts": 0, "data": []})
        _invalidate_rec_state()
    except Exception:
        pass


def detect_interrupted_session_on_boot():
    s = load_session()
    phase = s.get("phase")
    if phase == "preparing":
        save_session(dict(_IDLE_SESSION, stop_reason="上次考试尚未开始即中断，已复位"))
    elif phase == "recording" and s.get("start_at"):
        now = int(time.time())
        if s.get("record_paused"):
            s["pause_ranges"] = _close_open_pause(s.get("pause_ranges"), now)
            s["record_paused"] = False
            s["paused_at"] = None
        s["needs_recovery"] = True
        s["interrupted_at"] = now
        save_session(s)
        _invalidate_rec_state()
    elif phase == "exporting" and s.get("export_name"):
        # 如果崩溃前导出文件已经落盘，直接收尾；否则标记为待恢复并允许重新提交导出
        try:
            dst = Path(load_settings().get("export_dir") or EXPORTS_DIR)
            if dst.exists() and any(s["export_name"] in f.name for f in dst.iterdir() if f.is_file()):
                s.update({"phase": "idle", "active": False, "export_status": "done", "needs_recovery": False})
                save_session(s)
                return
        except Exception:
            pass
        s["needs_recovery"] = True
        s["interrupted_at"] = int(time.time())
        save_session(s)


_sleep_proc = None


def sleep_guard_thread():
    """考试期间阻止系统休眠/息屏；Windows 用 SetThreadExecutionState，macOS 用 caffeinate。"""
    global _sleep_proc
    if IS_WIN:
        try:
            import ctypes
            ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002
        except Exception:
            ES_CONTINUOUS = ES_SYSTEM_REQUIRED = ES_DISPLAY_REQUIRED = None
    while True:
        try:
            phase = load_session().get("phase")
            active = phase in ("preparing", "recording") or load_manual_record().get("state") == "recording"
            if IS_WIN and ES_CONTINUOUS is not None:
                flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED if active else 0)
                ctypes.windll.kernel32.SetThreadExecutionState(flags)
            elif IS_MAC:
                if active and (_sleep_proc is None or _sleep_proc.poll() is not None):
                    _sleep_proc = subprocess.Popen(["caffeinate", "-dimsu"],
                                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                elif not active and _sleep_proc is not None and _sleep_proc.poll() is None:
                    _sleep_proc.terminate()
                    _sleep_proc = None
            elif active:
                try:
                    subprocess.run(["xset", "s", "reset"], capture_output=True, timeout=3)
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(15)


def disk_guard_thread():
    """考试录制中磁盘过低时自动结束并导出，避免录到一半磁盘写满。"""
    while True:
        try:
            s = load_session()
            if s.get("phase") == "recording" and not s.get("needs_recovery"):
                st = load_settings()
                low = float(st.get("low_disk_gb", 2.0) or 2.0)
                du = shutil.disk_usage(str(MEDIA_DIR if MEDIA_DIR.exists() else PROJECT_ROOT))
                free_gb = du.free / (1024 ** 3)
                if free_gb < low:
                    res = stop_exam(reason=f"磁盘剩余 {free_gb:.2f} GB，低于阈值 {low} GB，已自动结束考试并导出", auto=True)
                    if res.get("ok"):
                        try:
                            (DATA_DIR / "auto_stop_notice.txt").write_text(
                                f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} 磁盘剩余 {free_gb:.2f} GB，低于阈值 {low} GB，已自动结束考试并导出\n",
                                encoding="utf-8")
                        except Exception:
                            pass
        except Exception:
            pass
        time.sleep(8)


def run_update_background():
    if session_exam_mode() or load_session().get("needs_recovery"):
        return {"ok": False, "error": "考试进行中或存在待恢复考试，暂不能更新项目"}
    try:
        log = open(UPDATE_LOG, "ab")
        kw = {"stdout": log, "stderr": log, "stdin": subprocess.DEVNULL, "cwd": str(ROOT)}
        if IS_WIN:
            kw["creationflags"] = CREATE_NO_WINDOW
        else:
            kw["start_new_session"] = True
        subprocess.Popen([sys.executable, str(ROOT / "update.py"), "--on-start", "--manual"], **kw)
        log.close()
        return {"ok": True, "message": "已开始检查更新，完成后刷新此页面查看状态"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def find_review_item(key):
    b = load_batch() or {}
    for it in b.get("items", []):
        if it.get("key") == key:
            return it
    return None


def export_report_file():
    body, d = report_html()
    dst_dir = Path(load_settings().get("export_dir") or EXPORTS_DIR)
    dst_dir.mkdir(parents=True, exist_ok=True)
    label = "_".join(x for x in (d.get("room") or "考场", d.get("exam_session") or "场次",
                                 datetime.now().strftime("%Y%m%d-%H%M%S")) if x)
    p = dst_dir / ("考试报告_" + sanitize_name(label) + ".html")
    p.write_text(body, encoding="utf-8")
    try:
        os.chmod(p, stat.S_IREAD if IS_WIN else 0o444)
    except Exception:
        pass
    return {"ok": True, "file": str(p), "name": p.name,
            "overall_ok": d["overall_ok"], "stats": d["stats"], "issues": len(d["issues"])}


def update_status_view():
    d = load_update_status()
    d["running"] = False
    return d


# ---------------------------------------------------------------- misc
_pick_folder_lock = threading.Lock()


def _existing_dir_hint(path_text):
    """把不存在或非目录的初始路径退到最近存在的目录，避免系统对话框定位失败。"""
    try:
        p = Path(str(path_text or "").strip()).expanduser()
        if not str(p) or not p.is_absolute():
            return ""
        while p != p.parent and not p.exists():
            p = p.parent
        if p.exists() and p.is_file():
            p = p.parent
        return str(p) if p.exists() and p.is_dir() else ""
    except Exception:
        return ""


def pick_folder_dialog(title="选择文件夹", initial=""):
    """在运行控制台的电脑上打开系统原生文件夹选择窗口（调用资源管理器/GTK/macOS 选择器）。
    阻塞等待用户选择；取消返回 cancelled=True，不改变任何设置。"""
    if not _pick_folder_lock.acquire(blocking=False):
        return {"ok": False, "error": "文件夹选择窗口已打开，请先完成或关闭它"}
    try:
        title = (str(title or "选择文件夹").strip() or "选择文件夹")[:60]
        hint = _existing_dir_hint(initial)
        if IS_WIN:
            script = ROOT / "pick_folder.ps1"
            if not script.exists():
                return {"ok": False, "error": "缺少 bin/pick_folder.ps1"}
            ps = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            if not ps.exists():
                ps = "powershell.exe"
            tmp_dir = Path(tempfile.mkdtemp(prefix="exam_pick_"))
            out_file = tmp_dir / "selected.txt"
            try:
                cmd = [str(ps), "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass",
                       "-File", str(script), "-Title", title, "-Initial", hint or "",
                       "-OutputPath", str(out_file)]
                env = os.environ.copy()
                env["PSModulePath"] = env.get("PSModulePath", "")
                p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   timeout=900, env=env, creationflags=CREATE_NO_WINDOW)
                if p.returncode == 2:
                    return {"ok": False, "cancelled": True}
                if p.returncode == 0 and out_file.exists():
                    selected = out_file.read_text(encoding="utf-8-sig").strip()
                    if selected:
                        return {"ok": True, "path": selected}
                err = ((p.stderr or "") + "\n" + (p.stdout or "")).strip()
                err = re.sub(r"#< CLIXML|<Objs[\s\S]*", "", err).strip()
                return {"ok": False, "error": (err[-300:] if err else f"文件夹选择窗口异常退出（code {p.returncode}）")}
            finally:
                try:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                except Exception:
                    pass
        if IS_MAC:
            osa = (
                'on run argv\n'
                '  set promptText to item 1 of argv\n'
                '  set startPath to item 2 of argv\n'
                '  try\n'
                '    if startPath is "" then\n'
                '      set chosen to choose folder with prompt promptText\n'
                '    else\n'
                '      set chosen to choose folder with prompt promptText default location (POSIX file startPath)\n'
                '    end if\n'
                '  on error number -128\n'
                '    error number -128\n'
                '  end try\n'
                '  return POSIX path of chosen\n'
                'end run'
            )
            p = subprocess.run(["osascript", "-e", osa, title, hint or str(Path.home())],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
            if p.returncode == 0:
                selected = (p.stdout or "").strip().rstrip("/") or "/"
                return {"ok": True, "path": selected}
            if "-128" in (p.stderr or "") or "User canceled" in (p.stderr or ""):
                return {"ok": False, "cancelled": True}
            return {"ok": False, "error": ((p.stderr or p.stdout or "无法打开文件夹选择窗口").strip()[-300:])}
        # Linux：优先 zenity，其次 kdialog
        if shutil.which("zenity"):
            args = ["zenity", "--file-selection", "--directory", "--title", title]
            args += ["--filename", (hint or str(Path.home())).rstrip("/") + "/"]
            p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
            if p.returncode == 0:
                selected = (p.stdout or "").strip()
                if selected:
                    return {"ok": True, "path": selected}
            if p.returncode == 1:
                return {"ok": False, "cancelled": True}
            return {"ok": False, "error": ((p.stderr or p.stdout or "文件夹选择窗口打开失败").strip()[-300:])}
        if shutil.which("kdialog"):
            args = ["kdialog", "--getexistingdirectory", hint or str(Path.home()), "--title", title]
            p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
            if p.returncode == 0:
                selected = (p.stdout or "").strip()
                if selected:
                    return {"ok": True, "path": selected}
            if p.returncode == 1:
                return {"ok": False, "cancelled": True}
            return {"ok": False, "error": ((p.stderr or p.stdout or "文件夹选择窗口打开失败").strip()[-300:])}
        return {"ok": False, "error": "未找到系统文件夹选择对话框（请安装 zenity 或 kdialog，或直接手动输入路径）"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "等待选择文件夹超时，请重新打开"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}
    finally:
        try:
            _pick_folder_lock.release()
        except Exception:
            pass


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

    def _send_file(self, path, ctype="application/octet-stream", download_name=None):
        p = Path(path)
        if not p.exists() or not p.is_file():
            self._send(404, "not found", "text/plain; charset=utf-8")
            return
        size = p.stat().st_size
        start, end = 0, size - 1
        status = 200
        rng = self.headers.get("Range") or ""
        m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
        if m and size > 0:
            a, b = m.group(1), m.group(2)
            if a == "" and b:
                start = max(0, size - int(b))
                end = size - 1
            else:
                start = int(a or 0)
                end = int(b) if b else size - 1
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            end = min(end, size - 1)
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        length = end - start + 1 if size else 0
        self.send_header("Content-Length", str(length))
        if download_name:
            from urllib.parse import quote
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(download_name)}")
        self.end_headers()
        try:
            with open(p, "rb") as fp:
                fp.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fp.read(min(256 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except Exception:
            pass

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
            if path == "/api/selfcheck":
                self._json({"result": load_selfcheck_result()})
                return
            if path == "/api/selfcheck/video":
                self._send_file(SELFCHECK_FILE, "video/mp4")
                return
            if path == "/api/review/media":
                from urllib.parse import urlparse, parse_qs
                qs = parse_qs(urlparse(self.path).query)
                key = (qs.get("key") or [""])[0]
                it = find_review_item(key)
                fp = Path(it.get("file") or "") if it else None
                if not fp or not fp.exists():
                    self._send(404, "video not found", "text/plain; charset=utf-8")
                    return
                self._send_file(fp, "video/mp4")
                return
            if path == "/api/update/status":
                self._json(update_status_view())
                return
            if path == "/api/report":
                self._json(build_report_data())
                return
            if path == "/report":
                body, _ = report_html()
                download = "download=1" in self.path
                if download:
                    from urllib.parse import quote
                    data = body.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Disposition",
                                     "attachment; filename*=UTF-8''" + quote("考试录像完整性报告.html"))
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    try:
                        self.wfile.write(data)
                    except Exception:
                        pass
                else:
                    self._send(200, body, "text/html; charset=utf-8")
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
                            "roster": load_roster().get("students", []),
                            "session": load_session()})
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
                self._json(start_exam(body))
                return
            if path == "/api/exam/stop":
                self._json(stop_exam())
                return
            if path == "/api/exam/resume":
                self._json(resume_interrupted_exam())
                return
            if path == "/api/exam/finish":
                self._json(finish_interrupted_exam())
                return
            if path == "/api/selfcheck/run":
                self._json(run_selfcheck())
                return
            if path == "/api/selfcheck/test-record":
                try:
                    sec = int(body.get("seconds") or 10)
                except Exception:
                    sec = 10
                self._json(record_selfcheck_video(max(3, min(60, sec))))
                return
            if path == "/api/report/export":
                self._json(export_report_file())
                return
            if path == "/api/update/run":
                self._json(run_update_background())
                return
            if path == "/api/manual_record/start":
                self._json(start_manual_record())
                return
            if path == "/api/manual_record/stop":
                self._json(stop_manual_record())
                return
            if path == "/api/exam/record/pause":
                self._json(pause_exam_recording())
                return
            if path == "/api/exam/record/resume":
                self._json(resume_exam_recording())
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
            if path == "/api/pick-folder":
                self._json(pick_folder_dialog(body.get("title"), body.get("initial")))
                return
            if path == "/api/open-folder":
                s = load_settings()
                dst = Path(s.get("export_dir") or EXPORTS_DIR)
                dst.mkdir(parents=True, exist_ok=True)
                open_folder(str(dst))
                self._json({"ok": True})
                return
            if path == "/api/diagnostics/open-camera-settings":
                self._json(open_camera_privacy_settings())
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
            if path == "/api/review/merge":
                self._json(review_merge(body))
                return
            if path == "/api/review/split":
                self._json(review_split(body))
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
        if "encoder_mode" in body:
            mode = str(body.get("encoder_mode") or "auto").strip().lower()
            if mode not in ("auto", "hardware", "software"):
                return {"ok": False, "error": "无效的视频编码模式"}
            if mode == "hardware" and not hardware_encoder_candidates():
                return {"ok": False, "error": "当前未检测到可用硬件编码器，请选择「自动」或「软件编码」"}
            s["encoder_mode"] = mode
            s["last_encoder"] = ""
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
    global SERVER_BOOT_TS
    SERVER_BOOT_TS = int(time.time())
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "server.pid").write_text(str(os.getpid()))
    # 先绑定监听端口再重置运行状态：启动器等端口就绪（25 秒上限）不能
    # 被清理/归档历史录像阻塞；serve_forever 在状态复位完成后才开始接收请求。
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"[frigate-exam] listening http://127.0.0.1:{PORT}", flush=True)
    try:
        reset_runtime_state_on_boot()
    except Exception:
        pass
    threading.Thread(target=export_watcher, daemon=True).start()
    threading.Thread(target=auto_save_watcher, daemon=True).start()
    threading.Thread(target=enum_watcher, daemon=True).start()
    threading.Thread(target=capture_watchdog, daemon=True).start()
    threading.Thread(target=frigate_watchdog, daemon=True).start()
    threading.Thread(target=sleep_guard_thread, daemon=True).start()
    threading.Thread(target=disk_guard_thread, daemon=True).start()
    try:
        cur_b = load_batch()
        if cur_b and cur_b.get("status") in ("queued", "running"):
            start_batch_worker()   # 断点续跑：重启后自动接着导出未完成/失败的批次
    except Exception:
        pass
    srv.serve_forever()


if __name__ == "__main__":
    main()