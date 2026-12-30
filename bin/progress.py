#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""终端进度条 / 实时子进程 / 多源下载工具（仅标准库，Windows / macOS / Linux 通用）。

- download()：带百分比、速度、ETA 的流式下载，临时文件写完再替换。
- download_first()：多源依次尝试，支持 SHA-256 校验。
- run_live()：不捕获输出，子进程直接继承终端（docker pull / git fetch 自带进度条）。
"""
import hashlib
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0


def human_size(num):
    try:
        num = float(num)
    except Exception:
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(num)} {unit}"
            return f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} TB"


def human_rate(bps):
    return human_size(bps) + "/s"


def _term_width():
    try:
        return max(40, shutil.get_terminal_size((80, 24)).columns)
    except Exception:
        return 80


class ProgressBar:
    """简单的 ASCII 进度条；非 TTY（日志重定向）时每 10% 打印一行。"""

    def __init__(self, total=0, label="", width=26, stream=None):
        self.total = int(total or 0)
        self.label = label or ""
        self.width = width
        self.stream = stream or sys.stdout
        self.t0 = time.time()
        self.done = 0
        self._last_pct = -10
        self.is_tty = bool(getattr(self.stream, "isatty", lambda: False)())

    def update(self, done):
        self.done = int(done)
        if self.total > 0:
            pct = min(100.0, self.done * 100.0 / self.total)
        else:
            pct = 0.0
        elapsed = max(0.001, time.time() - self.t0)
        speed = self.done / elapsed
        if self.is_tty:
            if self.total > 0:
                filled = int(self.width * pct / 100.0)
                bar = "#" * filled + "-" * (self.width - filled)
                eta = (self.total - self.done) / speed if speed > 0 else 0
                msg = (f"\r  {self.label} [{bar}] {pct:5.1f}%  "
                       f"{human_size(self.done)}/{human_size(self.total)}  "
                       f"{human_rate(speed)}  ETA {int(eta)}s")
            else:
                msg = (f"\r  {self.label} {human_size(self.done)}  "
                       f"{human_rate(speed)}")
            self.stream.write(msg[:_term_width()])
            self.stream.flush()
        else:
            pct_int = int(pct // 10 * 10)
            if self.total > 0 and pct_int >= self._last_pct + 10:
                self._last_pct = pct_int
                self.stream.write(
                    f"  {self.label} {pct_int}%  {human_size(self.done)}/{human_size(self.total)}\n")
                self.stream.flush()

    def finish(self, ok=True):
        if self.is_tty:
            if self.total > 0:
                self.update(self.total)
            self.stream.write("\n")
            self.stream.flush()
        elif ok:
            self.stream.write(f"  {self.label} 完成（{human_size(self.done)}）\n")
            self.stream.flush()


def _http_open(url, timeout=60, head=False):
    req = urllib.request.Request(url, headers={
        "User-Agent": "exam-record-launcher/1.0 (cross-platform; +https://github.com/liang1481624299/exam_record_frigate_plugin)",
        "Accept": "*/*",
    }, method="HEAD" if head else "GET")
    return urllib.request.urlopen(req, timeout=timeout)


def download(url, dest, label="下载", timeout=60, expected_sha256=None, progress=True):
    """流式下载到 dest（先写 dest + '.part'，完成后原子替换）。成功返回 dest。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    total = 0
    try:
        with _http_open(url, timeout=timeout) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            bar = ProgressBar(total, label) if progress else None
            got = 0
            with open(part, "wb") as fp:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    fp.write(chunk)
                    got += len(chunk)
                    if bar:
                        bar.update(got)
            if bar:
                bar.finish(True)
        if expected_sha256:
            h = hashlib.sha256()
            with open(part, "rb") as fp:
                for blk in iter(lambda: fp.read(1024 * 1024), b""):
                    h.update(blk)
            actual = h.hexdigest().lower()
            if actual != expected_sha256.lower():
                part.unlink(missing_ok=True)
                raise ValueError(f"SHA-256 校验失败：期望 {expected_sha256[:12]}… 实际 {actual[:12]}…")
        os.replace(part, dest)
        return dest
    except Exception:
        part.unlink(missing_ok=True)
        raise


def url_reachable(url, timeout=8):
    """短超时 HEAD 探测；服务器不支持 HEAD（405/501）时认为可达，交给 GET 重试。"""
    try:
        with _http_open(url, timeout=timeout, head=True) as resp:
            return 200 <= getattr(resp, "status", 200) < 400
    except Exception as e:
        code = getattr(getattr(e, "code", None), "real", None) or getattr(e, "code", None)
        if code in (403, 405, 501):
            return True
        return False


def download_first(urls, dest, label="下载", expected_sha256=None, timeout=60,
                   head_timeout=8, progress=True, min_size=0):
    """按顺序尝试多个下载源；每个源先探测可达性，失败自动切换。全部失败抛出最后一个异常。"""
    last_err = None
    for idx, item in enumerate(urls):
        if isinstance(item, (tuple, list)):
            name, url = item[0], item[1]
        else:
            name, url = f"源{idx + 1}", item
        try:
            if not url_reachable(url, head_timeout):
                print(f"  [{label}] {name} 不可达，尝试下一个源…")
                continue
            print(f"  [{label}] 正在从 {name} 下载…")
            download(url, dest, label=f"{label} · {name}", timeout=timeout,
                     expected_sha256=expected_sha256, progress=progress)
            if min_size and dest.exists() and dest.stat().st_size < min_size:
                raise IOError(f"文件过小（{dest.stat().st_size} 字节），疑似下载不完整")
            print(f"  [{label}] 完成：{dest.name}（{human_size(dest.stat().st_size)}）")
            return dest
        except Exception as e:  # noqa: BLE001 - 多源回退需要吞掉单源异常
            last_err = e
            print(f"  [{label}] {name} 下载失败：{str(e)[:160]}")
            try:
                Path(dest).unlink(missing_ok=True)
            except Exception:
                pass
    raise RuntimeError(f"所有下载源均失败：{last_err}")


def run_live(cmd, timeout=None, env=None, cwd=None):
    """实时继承终端输出运行命令（不捕获 stdout/stderr），返回 returncode。"""
    kw = {"cwd": str(cwd) if cwd else None, "env": env}
    if IS_WIN:
        kw["creationflags"] = CREATE_NO_WINDOW
    try:
        return subprocess.run(cmd, timeout=timeout, **kw).returncode
    except subprocess.TimeoutExpired:
        print(f"  [超时] 命令超过 {timeout}s：{' '.join(map(str, cmd))}")
        return 124
    except FileNotFoundError:
        print(f"  [错误] 找不到命令：{cmd[0]}")
        return 127


def run_capture(cmd, timeout=30, env=None, cwd=None):
    """捕获输出运行命令，返回 (returncode, stdout, stderr)。"""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, env=env,
                           cwd=str(cwd) if cwd else None, creationflags=CREATE_NO_WINDOW)
        return r.returncode, r.stdout or "", r.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "命令超时"
    except FileNotFoundError as e:
        return 127, "", str(e)
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)
