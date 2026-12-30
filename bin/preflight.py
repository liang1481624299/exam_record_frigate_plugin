# -*- coding: utf-8 -*-
"""
考场机离线预检（Windows / Linux / macOS 通用，仅用标准库）
用法：python bin/preflight.py
检查：目录、工具、Docker、Frigate 镜像、磁盘空间、控制台/Frigate 状态、摄像头与麦克风枚举、exam_zone。
退出码：0 表示无 FAIL（可能有 WARN），1 表示存在 FAIL。
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent          # bin/
PROJECT_ROOT = ROOT.parent
TOOLS = ROOT / "tools"
DATA = ROOT / "data"
EXPORTS = ROOT / "exports"
RECORDINGS = ROOT / "recordings"
CONFIG = DATA / "config" / "config.yaml"
URL = "http://127.0.0.1:8899"
IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0


def ensure_docker_path():
    if sys.platform == "darwin":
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


def ensure_git_path():
    candidates = [
        TOOLS / "git" / "cmd" / "git.exe",
        TOOLS / "git" / "bin" / "git.exe",
        TOOLS / "git" / "bin" / "git",
        TOOLS / "git" / "git.exe",
        TOOLS / "git" / "git",
        TOOLS / "git" / "mingw64" / "bin" / "git.exe",
    ]
    for exe in candidates:
        if exe.exists():
            d = str(exe.parent)
            cur = os.environ.get("PATH", "")
            parts = cur.split(os.pathsep) if cur else []
            if d not in parts:
                os.environ["PATH"] = d + os.pathsep + cur
            exec_path = TOOLS / "git" / "mingw64" / "libexec" / "git-core"
            if exec_path.exists():
                os.environ.setdefault("GIT_EXEC_PATH", str(exec_path))
            return exe
    return None


ensure_git_path()

results = []


def add(level, name, detail=""):
    results.append((level, name, detail))
    icon = {"PASS": "✅", "WARN": "⚠️ ", "FAIL": "❌"}[level]
    print(f"{icon} [{level}] {name}" + (f" —— {detail}" if detail else ""))


def run(cmd, timeout=20):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout,
                              creationflags=CREATE_NO_WINDOW)
    except Exception as e:
        class R:
            returncode = 1
            stdout = ""
            stderr = str(e)
        return R()


def http_json(path, timeout=4):
    with urllib.request.urlopen(URL + path, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def tool_path(name):
    exe = name + (".exe" if IS_WIN else "")
    p = TOOLS / exe
    if p.exists():
        return p
    found = shutil.which(exe)
    return Path(found) if found else None


def check_dirs():
    missing = [p.name for p in (DATA, EXPORTS, RECORDINGS, ROOT / "server", ROOT / "frontend") if not p.exists()]
    if missing:
        add("FAIL", "项目目录", "缺少: " + ", ".join(missing))
    else:
        add("PASS", "项目目录", "bin/data、bin/exports、bin/recordings、bin/server、bin/frontend 均存在")


def check_tools():
    for name in ("ffmpeg", "ffprobe", "mediamtx"):
        p = tool_path(name)
        if p:
            add("PASS", f"工具 {name}", str(p))
        else:
            add("FAIL", f"工具 {name}", "未找到（请放入 bin/tools/）")
    pg = ensure_git_path()
    if pg:
        add("PASS", "便携 Git", str(pg))
    else:
        sys_git = shutil.which("git")
        if sys_git:
            add("WARN", "便携 Git", f"未放入 bin/tools/git，将使用系统 Git: {sys_git}")
        else:
            add("WARN", "便携 Git", "未找到 Git，自动更新将跳过（可运行 bin/ensure_git.ps1）")
    if IS_WIN:
        py = TOOLS / "python" / "python.exe"
        pw = TOOLS / "python" / "pythonw.exe"
        if py.exists() and pw.exists():
            add("PASS", "便携 Python", str(py))
        else:
            # 系统 Python 也可运行，但双击启动脚本依赖便携 Python
            add("WARN", "便携 Python", "bin/tools/python/python.exe 缺失，双击启动脚本可能失败（系统 Python 可用）")


def check_docker():
    r = run(["docker", "info"], timeout=25)
    if r.returncode != 0:
        add("FAIL", "Docker 服务", "无法连接，请先启动 Docker Desktop / docker 服务")
        return False
    add("PASS", "Docker 服务", "可用")
    r = run(["docker", "compose", "version"], timeout=10)
    if r.returncode != 0:
        r2 = run(["docker-compose", "version"], timeout=10)
        if r2.returncode == 0:
            add("PASS", "docker compose", "docker-compose 可用")
        else:
            add("FAIL", "docker compose", "未找到 docker compose / docker-compose")
    else:
        add("PASS", "docker compose", (r.stdout or "").strip().splitlines()[0] if r.stdout else "可用")
    r = run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"], timeout=20)
    imgs = [x.strip() for x in (r.stdout or "").splitlines() if "frigate" in x.lower()]
    if imgs:
        add("PASS", "Frigate 镜像", " | ".join(imgs[:4]))
    else:
        add("FAIL", "Frigate 镜像", "本机未找到 frigate 镜像（离线环境需提前 docker load）")
    return True


def check_disk():
    for label, p in (("项目盘", PROJECT_ROOT), ("导出目录", EXPORTS)):
        try:
            st = shutil.disk_usage(str(p))
            free_gb = st.free / (1024 ** 3)
            if free_gb < 5:
                add("FAIL", f"磁盘空间（{label}）", f"剩余 {free_gb:.1f} GB，低于 5 GB")
            elif free_gb < 10:
                add("WARN", f"磁盘空间（{label}）", f"剩余 {free_gb:.1f} GB，建议清出 10 GB 以上")
            else:
                add("PASS", f"磁盘空间（{label}）", f"剩余 {free_gb:.1f} GB")
        except Exception as e:
            add("WARN", f"磁盘空间（{label}）", str(e))


def check_zone():
    if not CONFIG.exists():
        add("WARN", "exam_zone", "未找到 data/config/config.yaml（首次启动后自动生成）")
        return
    text = CONFIG.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"(?ms)^\s+exam_zone:\s*\n(.*?)(?=^\s{0,4}\S|\Z)", text)
    if not m:
        add("WARN", "exam_zone", "配置中未找到 exam_zone")
        return
    cm = re.search(r"coordinates:\s*[\"']?([0-9,.\s]+)[\"']?", m.group(1))
    if not cm:
        add("WARN", "exam_zone", "未读到 coordinates")
        return
    coord = cm.group(1).strip()
    if coord.replace(" ", "") == "0,0,1,0,1,1,0,1":
        add("WARN", "exam_zone", "当前为默认整幅画面；考前请在 Frigate 界面画好考区框（重写配置会保留）")
    else:
        add("PASS", "exam_zone", f"已保存自定义考区坐标: {coord}")


def check_runtime():
    try:
        ov = http_json("/api/overview")
    except Exception:
        add("WARN", "控制台服务", "未运行（启动控制台后会自动检查 Frigate 与摄像头）")
        return
    fr = ov.get("frigate", {})
    if fr.get("ok"):
        add("PASS", "Frigate 连接", "版本 " + str(fr.get("version")))
    else:
        add("FAIL", "Frigate 连接", str(fr.get("error") or "未连接"))
    add("PASS", "控制台服务", "运行中 (8899)")
    try:
        cam = http_json("/api/cameras")
        vids = cam.get("video") or []
        auds = cam.get("audio") or []
        if vids:
            add("PASS", "摄像头枚举", f"{len(vids)} 个: " + " | ".join(str(v.get("name") or v.get("id")) for v in vids[:4]))
        else:
            add("FAIL", "摄像头枚举", "未发现摄像头")
        if auds:
            add("PASS", "麦克风枚举", f"{len(auds)} 个: " + " | ".join(str(a) for a in auds[:4]))
        else:
            add("WARN", "麦克风枚举", "未发现麦克风（若不需要录音可忽略）")
        st = ov.get("settings", {})
        if st.get("video_device"):
            add("PASS", "当前摄像头设置", f"{st.get('video_device')} · {st.get('width')}x{st.get('height')}@{st.get('fps')} · {st.get('bitrate_mbps')}Mbps")
        else:
            add("WARN", "当前摄像头设置", "尚未选择摄像头")
    except Exception as e:
        add("WARN", "设备枚举", f"查询失败: {e}")
    try:
        acc = http_json("/api/account/status")
        add("PASS", "账号下发预留", "当前{}".format("已启用" if acc.get("enabled") else "未启用（预留）"))
    except Exception:
        pass


def main():
    print("== exam_record_frigate_plugin 考场机预检 ==")
    print(f"项目目录: {PROJECT_ROOT}\n")
    check_dirs()
    check_tools()
    if check_docker():
        pass
    check_disk()
    check_zone()
    check_runtime()
    fails = [r for r in results if r[0] == "FAIL"]
    warns = [r for r in results if r[0] == "WARN"]
    print("\n== 预检结果 ==")
    print(f"通过 {len(results) - len(fails) - len(warns)} 项，警告 {len(warns)} 项，失败 {len(fails)} 项")
    if fails:
        print("存在失败项，请先处理后再考试。")
        return 1
    print("预检通过（警告项请人工确认）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())