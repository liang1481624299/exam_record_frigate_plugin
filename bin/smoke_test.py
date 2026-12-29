# -*- coding: utf-8 -*-
"""
考试链路自动冒烟测试（Windows / Linux / macOS 通用，仅用标准库）。
流程：开始考试 → 录 N 秒 → 停止考试 → 等自动导出 → ffprobe 校验视频/音轨。
用法：python bin/smoke_test.py [--seconds 12] [--no-audio]
说明：会真实调用本机控制台 127.0.0.1:8899，并生成一份测试导出文件到 exports/。
"""
import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
TOOLS = ROOT / "tools"
URL = "http://127.0.0.1:8899"
IS_WIN = False if sys.platform != "win32" else True


def req(method, path, body=None, timeout=30):
    data = json.dumps(body or {}).encode("utf-8") if method == "POST" else None
    r = urllib.request.Request(URL + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def find_tool(name):
    exe = name + (".exe" if IS_WIN else "")
    p = TOOLS / exe
    return str(p) if p.exists() else exe


def probe(path):
    cmd = [find_tool("ffprobe"), "-v", "error", "-show_entries",
           "format=duration,size:stream=codec_type,codec_name,width,height",
           "-of", "json", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    if r.returncode != 0:
        raise RuntimeError("ffprobe 失败: " + (r.stderr or "")[:300])
    return json.loads(r.stdout)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=12, help="录制时长（秒）")
    args = ap.parse_args()
    print("== 考试链路冒烟测试 ==")
    try:
        ov = req("GET", "/api/overview", timeout=8)
    except Exception as e:
        print("[FAIL] 控制台未运行：", e)
        return 1
    if ov.get("exam", {}).get("phase") not in ("idle", "stopped"):
        print("[FAIL] 当前考试状态为", ov.get("exam", {}).get("phase"), "，请先停止/等待空闲")
        return 1
    if not ov.get("frigate", {}).get("ok"):
        print("[FAIL] Frigate 未连接")
        return 1
    print("[1/4] 开始考试（等待画面就绪，最长 180 秒）...")
    try:
        req("POST", "/api/exam/start", timeout=180)
    except Exception as e:
        print("[FAIL] 开始考试失败：", e)
        return 1
    deadline = time.time() + 180
    while time.time() < deadline:
        ov = req("GET", "/api/overview", timeout=8)
        if ov.get("exam", {}).get("phase") == "recording":
            break
        if ov.get("exam", {}).get("phase") == "idle":
            print("[FAIL] 考试启动后回落到 idle：", ov.get("exam"))
            return 1
        time.sleep(2)
    else:
        print("[FAIL] 等待进入 recording 超时")
        return 1
    print(f"       已进入录制，采集运行={ov.get('capture', {}).get('running')}，等待 {args.seconds} 秒...")
    time.sleep(args.seconds)
    print("[2/4] 停止考试（等待导出完成，最长 180 秒）...")
    try:
        req("POST", "/api/exam/stop", timeout=60)
    except Exception as e:
        print("[FAIL] 停止考试请求失败：", e)
        return 1
    name = None
    deadline = time.time() + 180
    while time.time() < deadline:
        try:
            ov = req("GET", "/api/overview", timeout=8)
        except Exception:
            time.sleep(2)
            continue
        ex = ov.get("exam", {})
        if ex.get("phase") == "idle" and not ex.get("exporting"):
            if ex.get("export_status") == "done":
                name = ex.get("export_name")
                break
            if ex.get("export_status") == "failed":
                print("[FAIL] 自动导出失败：", ex.get("export_error"))
                return 1
        time.sleep(3)
    if not name:
        print("[FAIL] 等待自动导出超时")
        return 1
    print("[3/4] 导出完成：", name)
    exports = PROJECT_ROOT / "exports"
    files = sorted([p for p in exports.glob("*.mp4") if p.is_file()], key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        print("[FAIL] exports/ 下没有 mp4 文件")
        return 1
    target = files[0]
    info = probe(target)
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = float(info.get("format", {}).get("duration") or 0)
    size_mb = target.stat().st_size / (1024 * 1024)
    if not v:
        print("[FAIL] 导出文件没有视频流")
        return 1
    if not a:
        print("[WARN] 导出文件没有音轨（若本次关闭了录音可忽略）")
    if duration < max(1, args.seconds - 5):
        print(f"[FAIL] 导出时长过短: {duration:.2f}s")
        return 1
    print(f"[4/4] 校验通过：{target.name}")
    print(f"       视频 {v.get('codec_name')} {v.get('width')}x{v.get('height')} · 音频 {(a or {}).get('codec_name', '无')} · 时长 {duration:.2f}s · {size_mb:.2f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())