#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""持续把 Frigate 容器日志写入 log/frigate/frigate.log。

由 launcher.py 在运行会话启动后后台拉起；停止时先杀本进程。
容器重启或重新创建后会自动重新连接 docker logs -f。
"""
import datetime as _dt
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import log_paths  # noqa: E402
import docker_runtime  # noqa: E402

DATA = ROOT / "data"
PID_FILE = DATA / "frigate_log.pid"
SESSION_FILE = DATA / "run_session.json"
LOG_FILE = log_paths.get_path("frigate", "frigate.log")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_STOP = False
_CHILD = None


def _on_signal(_signum, _frame):
    global _STOP
    _STOP = True


def _terminate_child():
    global _CHILD
    p = _CHILD
    _CHILD = None
    if not p:
        return
    try:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except Exception:
                p.kill()
    except Exception:
        pass


def _docker_cli():
    try:
        docker_runtime.ensure_path()
    except Exception:
        pass
    return shutil.which("docker") or "docker"


def _frigate_running(docker):
    try:
        r = subprocess.run([docker, "ps", "-q", "-f", "name=^/frigate$", "-f", "status=running"],
                           capture_output=True, text=True, timeout=10,
                           creationflags=CREATE_NO_WINDOW)
        return bool((r.stdout or "").strip())
    except Exception:
        return False


def main():
    global _CHILD
    DATA.mkdir(parents=True, exist_ok=True)
    log_paths.ensure_log_dirs()
    try:
        signal.signal(signal.SIGTERM, _on_signal)
        signal.signal(signal.SIGINT, _on_signal)
    except Exception:
        pass
    try:
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass
    first_connect = True
    try:
        while not _STOP:
            if not SESSION_FILE.exists():
                break
            docker = _docker_cli()
            if not _frigate_running(docker):
                time.sleep(3)
                continue
            tail = "200" if first_connect else "20"
            try:
                with open(LOG_FILE, "ab", buffering=0) as fp:
                    head = (f"\n=== frigate log capture {_dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
                            f"(tail {tail}) ===\n")
                    fp.write(head.encode("utf-8", "replace"))
                    kw = {"stdout": fp, "stderr": subprocess.STDOUT,
                          "stdin": subprocess.DEVNULL}
                    if os.name == "nt":
                        kw["creationflags"] = CREATE_NO_WINDOW
                    else:
                        kw["start_new_session"] = False
                    _CHILD = subprocess.Popen([docker, "logs", "--tail", tail, "-f", "frigate"], **kw)
                first_connect = False
                while _CHILD is not None and _CHILD.poll() is None:
                    if _STOP or not SESSION_FILE.exists():
                        break
                    time.sleep(0.5)
                _terminate_child()
            except Exception:
                _terminate_child()
                time.sleep(3)
            time.sleep(2)
    finally:
        _terminate_child()
        try:
            if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
                PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
