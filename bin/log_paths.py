#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一日志目录约定。

项目根目录下的 log/ 按来源分类：
  log/startup/   启动脚本、环境自检、更新脚本、launcher 控制台输出
  log/python/    Python 控制台服务、看门狗、自动保存、Frigate 看门狗日志
  log/frigate/   Frigate 容器日志
  log/capture/   摄像头采集 ffmpeg / mfcap 日志
  log/mediamtx/  MediaMTX 转发日志
  log/docker/    dockerd 兜底启动日志
"""
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent          # bin/
PROJECT_ROOT = ROOT.parent
BIN_DATA = ROOT / "data"
LOG_ROOT = PROJECT_ROOT / "log"

CATEGORIES = ("startup", "python", "frigate", "capture", "mediamtx", "docker")

LOG_REL = {
    "launcher.log": "startup/launcher.log",
    "bootstrap.log": "startup/bootstrap.log",
    "update.log": "startup/update.log",
    "wsl_update.log": "startup/wsl_update.log",
    "server.out.log": "python/server.out.log",
    "server.err.log": "python/server.err.log",
    "watchdog.log": "python/watchdog.log",
    "auto_save.log": "python/auto_save.log",
    "frigate_watchdog.log": "python/frigate_watchdog.log",
    "capture.log": "capture/capture.log",
    "capture.prev.log": "capture/capture.prev.log",
    "mfcap_build.log": "capture/mfcap_build.log",
    "mediamtx.log": "mediamtx/mediamtx.log",
    "frigate.log": "frigate/frigate.log",
    "dockerd.log": "docker/dockerd.log",
}


def ensure_log_dirs():
    for name in CATEGORIES:
        (LOG_ROOT / name).mkdir(parents=True, exist_ok=True)
    return LOG_ROOT


def get_path(category, filename):
    if category not in CATEGORIES:
        raise ValueError("未知日志分类: " + str(category))
    p = LOG_ROOT / category / filename
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def rel_for(filename):
    return LOG_REL.get(filename, "")


def migrate_legacy_logs():
    """把旧版散落在 bin/data/*.log 的日志移动到 log/<分类>/ 下，避免升级后丢日志。"""
    ensure_log_dirs()
    for name, rel in LOG_REL.items():
        dst = LOG_ROOT / rel
        for legacy_root in (BIN_DATA, PROJECT_ROOT / "data"):
            legacy = legacy_root / name
            if not legacy.is_file():
                continue
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if not dst.exists():
                    shutil.move(str(legacy), str(dst))
                else:
                    with open(legacy, "rb") as src, open(dst, "ab") as out:
                        out.write(b"\n--- migrated legacy log ---\n")
                        shutil.copyfileobj(src, out)
                    try:
                        legacy.unlink()
                    except Exception:
                        pass
            except Exception:
                pass
    return LOG_ROOT
