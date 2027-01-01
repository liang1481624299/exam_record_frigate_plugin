#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""运行期看门狗：检测控制台无响应 / 考试中采集进程挂掉等“卡住”情况并自动上报日志。

由 launcher.py 在控制台服务就绪后后台启动；正常停止时 launcher 会先杀掉本进程。
环境变量：
  EXAM_WATCHDOG_HANG_SECONDS  连续异常多少秒后触发上报（默认 30）
  EXAM_WATCHDOG_INTERVAL      探测间隔秒数（默认 5）
  EXAM_WATCHDOG_MAX_REPORTS   单次运行最多自动上报次数（默认 3）
  EXAM_AUTO_REPORT=0          关闭自动上报
"""
import argparse
import datetime as _dt
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import log_paths  # noqa: E402

DATA = ROOT / "data"
PID_FILE = DATA / "watchdog.pid"
SESSION_FILE = DATA / "run_session.json"
LOG_FILE = log_paths.get_path("python", "watchdog.log")
SERVER_PID = DATA / "server.pid"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_STOP = False


def _on_signal(_signum, _frame):
    global _STOP
    _STOP = True


def _log(msg):
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        ts = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(LOG_FILE, "a", encoding="utf-8") as fp:
            fp.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def _pid_alive(pid):
    try:
        pid = int(pid)
        if pid <= 0:
            return False
        if os.name == "nt":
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


def _server_process_alive():
    try:
        if not SERVER_PID.exists():
            return False
        return _pid_alive(int(SERVER_PID.read_text(encoding="utf-8").strip()))
    except Exception:
        return False


def _api_overview(port):
    url = f"http://127.0.0.1:{port}/api/overview"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _trigger_report(reason):
    if not SESSION_FILE.exists():
        _log("运行会话已结束，跳过上报：" + reason)
        return False
    reporter = ROOT / "log_report.py"
    if not reporter.exists():
        _log("未找到 log_report.py，无法上报：" + reason)
        return False
    try:
        _log("触发自动上报：" + reason)
        cmd = [sys.executable, str(reporter), "--auto", "--reason", reason]
        r = subprocess.run(cmd, cwd=str(ROOT), timeout=120)
        _log(f"自动上报进程结束，退出码 {r.returncode}")
        return r.returncode == 0
    except Exception as e:  # noqa: BLE001
        _log("自动上报启动/执行失败：" + str(e)[:200])
        return False


def main(argv=None):
    global _STOP
    _stdout_setup = getattr(sys, "stdout", None)
    if _stdout_setup is not None:
        try:
            _stdout_setup.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="考试录像控制台运行期看门狗")
    ap.add_argument("--port", type=int, default=int(os.environ.get("EXAM_PORT", "8899")))
    args = ap.parse_args(argv)

    try:
        hang_seconds = max(10, int(os.environ.get("EXAM_WATCHDOG_HANG_SECONDS", "30")))
    except ValueError:
        hang_seconds = 30
    try:
        interval = max(2.0, float(os.environ.get("EXAM_WATCHDOG_INTERVAL", "5")))
    except ValueError:
        interval = 5.0
    try:
        max_reports = max(1, int(os.environ.get("EXAM_WATCHDOG_MAX_REPORTS", "3")))
    except ValueError:
        max_reports = 3

    DATA.mkdir(parents=True, exist_ok=True)
    if os.environ.get("EXAM_AUTO_REPORT", "1").lower() in ("0", "false", "no"):
        _log("EXAM_AUTO_REPORT 已关闭，看门狗退出")
        return 0
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    _log(f"看门狗启动 pid={os.getpid()} port={args.port} 阈值={hang_seconds}s")
    try:
        signal.signal(signal.SIGTERM, _on_signal)
        signal.signal(signal.SIGINT, _on_signal)
    except Exception:
        pass

    fail_since = None
    capture_bad_since = None
    reported_outages = 0
    outage_reported = False
    capture_reported = False
    try:
        while not _STOP:
            if not SESSION_FILE.exists():
                _log("运行会话已结束，看门狗退出")
                break
            now = time.time()
            info = _api_overview(args.port)
            if info is not None and _server_process_alive():
                if fail_since is not None:
                    _log("控制台恢复响应")
                fail_since = None
                outage_reported = False

                exam = info.get("exam") or {}
                cap = info.get("capture") or {}
                phase = str(exam.get("phase") or "idle")
                cap_running = bool(cap.get("running"))
                if phase == "recording" and not cap_running:
                    if capture_bad_since is None:
                        capture_bad_since = now
                        _log("检测到考试录制中但采集进程未运行，开始计时")
                    elif not capture_reported and now - capture_bad_since >= hang_seconds:
                        if reported_outages < max_reports:
                            reported_outages += 1
                            _trigger_report(f"运行卡住：考试录制中采集进程未运行（连续 {int(now - capture_bad_since)} 秒）")
                        capture_reported = True
                else:
                    if capture_bad_since is not None:
                        _log("考试/采集状态已恢复")
                    capture_bad_since = None
                    capture_reported = False
            else:
                if fail_since is None:
                    fail_since = now
                    _log("控制台服务无响应或进程已退出，开始计时")
                elif not outage_reported and now - fail_since >= hang_seconds:
                    if reported_outages < max_reports:
                        reported_outages += 1
                        _trigger_report(f"运行卡住：控制台服务无响应或已退出（连续 {int(now - fail_since)} 秒）")
                    outage_reported = True
                    if reported_outages >= max_reports:
                        _log("已达到本次运行自动上报次数上限")
            time.sleep(interval)
    finally:
        try:
            if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
                PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        _log("看门狗结束")
    return 0


if __name__ == "__main__":
    sys.exit(main())
