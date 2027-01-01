#!/usr/bin/env python3
"""收集考试录像控制台的诊断日志并上报到 GitHub Issue。

用法：
  python log_report.py                  # 打印报告摘要与预填好的 GitHub Issue 链接
  python log_report.py --open           # 无 token 时用浏览器打开预填 Issue 页面（仅手动模式）
  python log_report.py --auto --reason "控制台启动失败"
  python log_report.py --dry-run        # 只在本地生成报告，不上报也不打开浏览器

日志目录（项目根目录 log/，每次上报整份收集）：
  log/startup/   launcher、环境自检 bootstrap、更新 update、WSL 安装
  log/python/    控制台后端、看门狗 watchdog、自动保存、Frigate 看门狗
  log/frigate/   Frigate 容器日志
  log/capture/   ffmpeg 摄像头采集日志
  log/mediamtx/  MediaMTX 转发日志
  log/docker/    dockerd 兜底日志

自动触发：
  - 启动脚本：环境自检失败 / 控制台启动失败；
  - launcher.py：启动时摄像头采集未就绪；
  - launcher.py stop：正常停止时上传本次运行全部日志；
  - run_watchdog.py：运行中控制台无响应或考试采集意外停止（卡住）时上传。

自动上报配置（任选其一）：
  1) 环境变量 EXAM_GITHUB_TOKEN（或 GITHUB_TOKEN），需对仓库有 issue 写入权限；
  2) 文件 bin/data/github_report.json：{"token": "github_pat_xxx"}；
  3) 文件 bin/data/github_report.txt：直接写 token 纯文本。
  自动模式（--auto）只通过 GitHub API 提交 Issue，成功或失败都不会打开浏览器；
  没有 token 或 token 无效时只保留本地报告并返回非零退出码。
  手动模式没有 token 时会生成预填好的 GitHub New Issue 链接（加 --open 才打开浏览器）。
  日志在本地同时保存到 bin/data/reports/。
"""
import argparse
import datetime as _dt
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
DATA = ROOT / "data"
REPORT_DIR = DATA / "reports"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import log_paths  # noqa: E402

LOG_ROOT = log_paths.LOG_ROOT
REPO = "liang1481624299/exam_record_frigate_plugin"
MAX_TOTAL = 50000
MAX_FILE = 12000
URL_BODY_LIMIT = 5200
ISSUE_BODY_LIMIT = 64000

LOG_PRIORITY = [
    "startup/launcher.log",
    "startup/bootstrap.log",
    "startup/update.log",
    "startup/wsl_update.log",
    "python/server.err.log",
    "python/server.out.log",
    "python/frigate_watchdog.log",
    "python/watchdog.log",
    "python/auto_save.log",
    "capture/capture.log",
    "capture/capture.prev.log",
    "capture/mfcap_build.log",
    "frigate/frigate.log",
    "mediamtx/mediamtx.log",
    "docker/dockerd.log",
]
JSON_FILES = [
    "update_status.json",
    "wsl_update.json",
    "capture_status.json",
    "exam_session.json",
    "export_state.json",
    "manual_record.json",
    "run_session.json",
]
SETTINGS_KEYS = {
    "camera", "camera_name", "video_device", "mic", "microphone", "mic_name", "audio_device",
    "resolution", "width", "height", "input_codec", "fps", "bitrate", "bitrate_kbps",
    "bitrate_mbps", "encoder", "video_encoder", "encoder_mode", "last_encoder",
    "audio_enabled", "record_audio",
}


def _stdout_setup():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _portable_git():
    candidates = [
        ROOT / "tools" / "git" / "cmd" / "git.exe",
        ROOT / "tools" / "git" / "bin" / "git",
        ROOT / "tools" / "git" / "git",
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return shutil.which("git")


def _run_short(cmd, timeout=8, cwd=None):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=cwd or str(PROJECT_ROOT))
        raw = (r.stdout or b"") + b"\n" + (r.stderr or b"")
        if raw.count(b"\x00") > max(4, len(raw) // 8):
            text = raw.decode("utf-16-le", errors="replace")
        else:
            text = raw.decode("utf-8", errors="replace")
        return r.returncode, text.replace("\x00", "").strip()
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def _mask_ip(match):
    ip = match.group(0)
    # 版本号（如 WSL 3.0.5.0、驱动版本）不是 IP，保持原样便于排查
    s = match.string
    line_start = s.rfind("\n", 0, match.start()) + 1
    line_end = s.find("\n", match.end())
    if line_end < 0:
        line_end = len(s)
    context = s[line_start:line_end].lower()
    if any(k in context for k in ("wsl", "version", "版本", "kernel", "docker version", "windows version")):
        return ip
    parts = ip.split(".")
    try:
        a, b = int(parts[0]), int(parts[1])
    except Exception:
        return "x.x.x.x"
    if a == 127 or a == 10 or (a == 192 and b == 168) or (a == 172 and 16 <= b <= 31):
        return ip
    return "x.x.x.x"


def sanitize(text):
    if not text:
        return ""
    s = str(text)
    # 常见凭据形态
    s = re.sub(r"(?i)(password|passwd|pwd|token|secret|api[_-]?key|authorization)\s*[:=]\s*([^\s,;\"']+)",
               r"\1=<已脱敏>", s)
    s = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+", r"\1<已脱敏>", s)
    s = re.sub(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b", "<github-token>", s)
    s = re.sub(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b", "<github-token>", s)
    s = re.sub(r"([?&](?:k|token|key|password|pwd|secret)=)[^&\s]+", r"\1<已脱敏>", s, flags=re.I)
    # 本机用户名路径
    s = re.sub(r"(?i)\b([A-Za-z]):\\Users\\[^\\\s\"']+", r"\1:\\Users\\<USER>", s)
    s = re.sub(r"(/Users/)[^/\s\"']+", r"\1<USER>", s)
    s = re.sub(r"(/home/)[^/\s\"']+", r"\1<USER>", s)
    # 公网 IPv4 脱敏，保留本机/内网地址便于排查
    s = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", _mask_ip, s)
    return s


def _tail(text, limit):
    text = text or ""
    if len(text) <= limit:
        return text
    head = text[:1200]
    tail = text[-(limit - 1400):]
    return head + "\n...（中间省略）...\n" + tail


def _read_text(path, limit=MAX_FILE):
    try:
        raw = path.read_bytes()
        if raw.count(b"\x00") > max(4, len(raw) // 8):
            text = raw.decode("utf-16-le", errors="replace")
        else:
            text = raw.decode("utf-8-sig", errors="replace")
        return _tail(sanitize(text.replace("\x00", "")), limit)
    except Exception as e:  # noqa: BLE001
        return f"（读取失败：{e}）"


def _whitelist_settings(obj, out, prefix=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                _whitelist_settings(v, out, prefix + str(k) + ".")
            elif str(k) in SETTINGS_KEYS:
                out[prefix + str(k)] = v
    elif isinstance(obj, list):
        for item in obj[:5]:
            _whitelist_settings(item, out, prefix)


def collect_info():
    info = {
        "time": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "hostname": platform.node() or "unknown",
        "platform": platform.platform(),
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
    }
    git = _portable_git()
    if git:
        rc, sha = _run_short([git, "-C", str(PROJECT_ROOT), "rev-parse", "--short", "HEAD"])
        info["commit"] = sha if rc == 0 else "unknown"
        rc2, branch = _run_short([git, "-C", str(PROJECT_ROOT), "rev-parse", "--abbrev-ref", "HEAD"])
        info["branch"] = branch if rc2 == 0 else "unknown"
        rc3, st = _run_short([git, "-C", str(PROJECT_ROOT), "status", "--porcelain"])
        info["dirty"] = sanitize(st)[:2000] if rc3 == 0 else ""
    else:
        info["commit"] = "unknown"
        info["branch"] = "unknown"
        info["dirty"] = ""
    docker = shutil.which("docker")
    if docker:
        rc, dv = _run_short([docker, "--version"], timeout=6)
        info["docker_cli"] = dv if rc == 0 else "unknown"
        rc, sv = _run_short([docker, "info", "--format", "{{.ServerVersion}}"], timeout=8)
        info["docker_server"] = sv if rc == 0 and sv else "未就绪"
    else:
        info["docker_cli"] = "未安装"
        info["docker_server"] = "未安装"
    if platform.system() == "Windows":
        rc, wv = _run_short(["wsl.exe", "--version"], timeout=8)
        if rc == 0 and wv:
            m = re.search(r"(?im)WSL\s*(?:version|版本)\s*[:：]?\s*([0-9.]+)", wv)
            info["wsl"] = m.group(1) if m else "；".join(wv.splitlines()[:2])
        else:
            info["wsl"] = "未安装或不可用"
    return info


def collect_settings():
    out = {}
    for name in ("settings.json", "config.json"):
        p = DATA / name
        if not p.exists():
            continue
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
            _whitelist_settings(raw, out)
        except Exception:
            continue
    return {k: sanitize(v) for k, v in out.items()}


def _discover_log_paths():
    """递归收集 log/ 下全部日志：固定优先级在前，其余按相对路径补齐。"""
    try:
        log_paths.ensure_log_dirs()
        log_paths.migrate_legacy_logs()
    except Exception:
        pass
    paths = []
    for rel in LOG_PRIORITY:
        p = LOG_ROOT / rel
        if p.is_file() and p not in paths:
            paths.append(p)
    try:
        for p in sorted(LOG_ROOT.rglob("*")):
            if p.is_file() and p not in paths:
                paths.append(p)
    except OSError:
        pass
    return paths


def _fit_issue_body(body, limit=ISSUE_BODY_LIMIT):
    if len(body) <= limit:
        return body
    marker = "\n\n...（Issue 正文超出 GitHub 长度限制，中间部分已截断；完整报告见本地 bin/data/reports/）...\n\n"
    keep_head = 2500
    keep_tail = max(0, limit - keep_head - len(marker))
    return body[:keep_head] + marker + body[-keep_tail:]


def build_report(reason=""):
    info = collect_info()
    lines = []
    lines.append("## 自动生成的问题报告" + (f"（{sanitize(reason)}）" if reason else ""))
    lines.append("")
    lines.append("### 运行环境")
    lines.append("```")
    env_lines = []
    for k, v in info.items():
        if k == "dirty":
            continue
        env_lines.append(f"{k}: {v}")
    lines.append(sanitize("\n".join(env_lines)))
    lines.append("```")
    if info.get("dirty"):
        lines.append("")
        lines.append("### 本地未提交改动（git status --porcelain）")
        lines.append("```")
        lines.append(info["dirty"])
        lines.append("```")
    settings = collect_settings()
    if settings:
        lines.append("")
        lines.append("### 采集配置（已脱敏）")
        lines.append("```json")
        lines.append(json.dumps(settings, ensure_ascii=False, indent=2)[:2500])
        lines.append("```")

    log_paths_list = _discover_log_paths()
    lines.append("")
    lines.append("### log/ 日志目录清单（整份收集）")
    lines.append("```")
    if not log_paths_list:
        lines.append("（log/ 目录暂无日志文件）")
    for p in log_paths_list:
        try:
            rel = p.relative_to(LOG_ROOT).as_posix()
            st = p.stat()
            mtime = _dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            lines.append(f"log/{rel}  |  {st.st_size} 字节  |  {mtime}")
        except Exception:
            lines.append(f"log/{p.name}")
    for cat in log_paths.CATEGORIES:
        if not any(LOG_ROOT in p.parents and cat in p.relative_to(LOG_ROOT).parts for p in log_paths_list):
            lines.append(f"log/{cat}/  |  （空）")
    lines.append("```")

    used = 0
    for p in log_paths_list:
        try:
            rel = p.relative_to(LOG_ROOT).as_posix()
            size = p.stat().st_size
        except Exception:
            continue
        if size <= 0:
            continue
        budget = min(MAX_FILE, max(1500, MAX_TOTAL - used))
        if used >= MAX_TOTAL:
            lines.append(f"\n（总日志预算已满，省略 log/{rel}，原始文件大小 {size} 字节；本地 reports 中保留报告）")
            continue
        block = _read_text(p, budget)
        used += len(block)
        note = f"（原始文件 {size} 字节，已脱敏；受单文件/总预算限制展示首尾）"
        lines.append("")
        lines.append(f"### 日志：log/{rel}{note}")
        lines.append("```")
        lines.append(block.strip())
        lines.append("```")
    for name in JSON_FILES:
        p = DATA / name
        if not p.exists():
            continue
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
            # 去掉可能很长的列表，只保留关键状态
            if isinstance(raw, dict):
                for big in ("files", "segments", "exports", "history"):
                    if isinstance(raw.get(big), list) and len(raw[big]) > 20:
                        raw[big] = raw[big][-5:]
            text = sanitize(json.dumps(raw, ensure_ascii=False, indent=2))
            lines.append("### 状态：bin/data/" + name)
            lines.append("```json")
            lines.append(text[:2000])
            lines.append("```")
        except Exception:
            continue
    lines.append("")
    lines.append("### 上报信息")
    lines.append(f"- 时间：{info['time']}")
    lines.append(f"- 原因：{sanitize(reason) or '用户手动上报'}")
    lines.append("- 本报告由 exam_record_frigate_plugin/bin/log_report.py 自动生成，敏感信息已脱敏。")
    body = _fit_issue_body("\n".join(lines))
    title = sanitize(reason) or "启动/运行异常自动报告"
    title = f"[自动上报] {title} | {info.get('system', '')} | {info.get('commit', 'unknown')}"
    return title, body, info


def _token():
    for k in ("EXAM_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
        v = (os.environ.get(k) or "").strip()
        if v:
            return v
    for name in ("github_report.json", "github_report.txt"):
        p = DATA / name
        if not p.exists():
            continue
        try:
            raw = p.read_text(encoding="utf-8-sig")
            v = ""
            if p.suffix.lower() == ".json":
                cfg = json.loads(raw)
                v = str(cfg.get("token") or cfg.get("github_token") or "").strip()
            else:
                for line in raw.splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if line.lower().startswith(("token=", "github_token=")):
                        line = line.split("=", 1)[1].strip()
                    v = line.strip().strip("\"'")
                    break
            if v:
                return v
        except Exception:
            pass
    return ""


def _url_friendly_body(body):
    if len(body) <= URL_BODY_LIMIT:
        return body
    keep_head = 1800
    keep_tail = URL_BODY_LIMIT - keep_head - 120
    return body[:keep_head] + "\n\n...（正文较长已截断，完整报告已保存在 bin/data/reports/）...\n\n" + body[-keep_tail:]


def prefilled_issue_url(title, body):
    # GitHub 预填链接对中文等非 ASCII 也需要百分号编码；换行用 %0A 更稳定
    q = urllib.parse.urlencode({"title": title[:120], "body": _url_friendly_body(body)})
    return f"https://github.com/{REPO}/issues/new?{q}"


def post_issue(token, title, body):
    url = f"https://api.github.com/repos/{REPO}/issues"
    body = _fit_issue_body(body)
    payload = json.dumps({"title": title[:120], "body": body}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    req.add_header("User-Agent", "exam-record-frigate-plugin-log-reporter")
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
            return True, data.get("html_url") or data.get("url") or "created", ""
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        return False, "", f"HTTP {e.code}: {detail}"
    except Exception as e:  # noqa: BLE001
        return False, "", str(e)[:300]


def save_report(title, body):
    try:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        p = REPORT_DIR / f"report_{ts}.md"
        p.write_text(body, encoding="utf-8")
        # 仅保留最近 20 份
        files = sorted(REPORT_DIR.glob("report_*.md"), key=lambda x: x.stat().st_mtime, reverse=True)
        for old in files[20:]:
            try:
                old.unlink()
            except Exception:
                pass
        return p
    except Exception:
        return None


def open_url(url):
    try:
        import webbrowser
        if webbrowser.open(url, new=2):
            return True
    except Exception:
        pass
    if platform.system() == "Windows":
        try:
            os.startfile(url)  # type: ignore[attr-defined]
            return True
        except Exception:
            pass
    elif platform.system() == "Darwin":
        try:
            return subprocess.call(["open", url], timeout=10) == 0
        except Exception:
            pass
    else:
        for cmd in (["xdg-open", url], ["gio", "open", url]):
            try:
                return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, start_new_session=True) is not None
            except Exception:
                continue
    return False


def main(argv=None):
    _stdout_setup()
    ap = argparse.ArgumentParser(description="收集并上报考试录像控制台日志到 GitHub")
    ap.add_argument("--auto", action="store_true", help="自动模式（启动失败时由启动脚本调用）")
    ap.add_argument("--open", action="store_true", help="手动模式下无 token 时打开浏览器填写预填 Issue；自动模式忽略")
    ap.add_argument("--dry-run", action="store_true", help="只生成并在本地保存报告，不上报、不打开浏览器")
    ap.add_argument("--print", dest="do_print", action="store_true", help="打印完整报告正文")
    ap.add_argument("--reason", default="", help="上报原因/标题前缀")
    ap.add_argument("--token", default="", help="GitHub token（默认读环境变量或 data/github_report.json）")
    args = ap.parse_args(argv)

    reason = args.reason or ("启动失败自动上报" if args.auto else "")
    title, body, _info = build_report(reason)
    saved = save_report(title, body)
    if args.do_print:
        print(body)

    print(f"[log_report] 报告已生成：{saved if saved else '(本地保存失败)'}")
    if args.dry_run:
        print("[log_report] dry-run：未提交到 GitHub")
        return 0

    token = (args.token or "").strip() or _token()
    token_failed = False
    if token:
        ok, url, err = post_issue(token, title, body)
        if ok:
            print(f"[log_report] 已自动提交 GitHub Issue：{url}")
            return 0
        token_failed = True
        print(f"[log_report] 自动提交失败（{sanitize(err)}）", file=sys.stderr)
    else:
        print("[log_report] 未配置可用的 GitHub token", file=sys.stderr)

    if args.auto:
        print("[log_report] 自动模式下不会打开浏览器；日志已保存在本地报告目录", file=sys.stderr)
        if saved:
            print(f"[log_report] 本地报告：{saved}", file=sys.stderr)
        return 1

    url = prefilled_issue_url(title, body)
    if len(url) > 7500:
        url = prefilled_issue_url(title, _url_friendly_body(body)[:2000])
    print(f"[log_report] GitHub Issue 预填链接：{url}")
    if not token:
        print("[log_report] 提示：未配置 EXAM_GITHUB_TOKEN，需要在打开的页面点击提交；"
              "配置 token 后可全自动提交。")
    if args.open:
        opened = open_url(url)
        print(f"[log_report] 浏览器打开结果：{'成功' if opened else '未打开（可手动复制上面的链接）'}")
    return 1 if token_failed else 0


if __name__ == "__main__":
    sys.exit(main())
