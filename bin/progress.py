#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""终端进度条 / 多源测速下载 / 实时子进程工具（仅标准库，Windows / macOS / Linux 通用）。

- download()：带百分比、速度、ETA 的彩色进度条，临时文件写完再替换。
- probe_sources()：并行对多个下载源做小范围测速，挑最快的源，避免“能连上但只有几 KB/s”。
- download_first()：先测速排序，再按快慢依次尝试，支持 SHA-256 校验。
- run_live()：实时继承终端运行 docker pull / git fetch 等命令。
"""
import concurrent.futures
import hashlib
import math
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0

_VT_OK = True
if IS_WIN and sys.stdout is not None and sys.stdout.isatty():
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        else:
            _VT_OK = False
    except Exception:
        _VT_OK = False

_USE_COLOR = bool(sys.stdout is not None and sys.stdout.isatty() and _VT_OK
                  and os.environ.get("NO_COLOR") is None)

try:
    import ui as _ui
except Exception:  # noqa: BLE001 - progress 可独立运行，ui 缺失时退回本地实现
    _ui = None


def _c(text, code):
    if not _USE_COLOR:
        return text
    return f"\033[{code}m{text}\033[0m"


def _terminal_unicode():
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    return ("utf" in enc) or IS_WIN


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


def human_eta(sec):
    try:
        sec = max(0, int(sec))
    except Exception:
        return "-"
    if sec >= 3600:
        return f"{sec // 3600}h{(sec % 3600) // 60:02d}m"
    if sec >= 60:
        return f"{sec // 60}m{sec % 60:02d}s"
    return f"{sec}s"


def _term_width():
    if _ui is not None:
        try:
            return _ui.terminal_width()
        except Exception:
            pass
    try:
        return max(24, shutil.get_terminal_size((80, 24)).columns)
    except Exception:
        return 80


def _dwidth(text):
    if _ui is not None:
        try:
            return _ui.display_width(text)
        except Exception:
            pass
    return len(text or "")


def _dtruncate(text, width):
    if _ui is not None:
        try:
            return _ui.truncate(text, width)
        except Exception:
            pass
    text = str(text or "")
    return text if len(text) <= width else text[:max(0, width - 1)] + "…"


def _say_info(msg):
    if _ui is not None:
        _ui.info(msg)
    else:
        print("  " + msg)


def _say_ok(msg):
    if _ui is not None:
        _ui.ok(msg)
    else:
        print("  [OK] " + msg)


def _say_warn(msg):
    if _ui is not None:
        _ui.warn(msg)
    else:
        print("  [!] " + msg)


class ProgressBar:
    """彩色进度条；实时读取窗口宽度，窄窗口自动压缩进度条/字段，绝不折行。
    非 TTY（日志重定向）时每 10% 打印一行。
    """

    def __init__(self, total=0, label="", width=24, stream=None):
        self.total = int(total or 0)
        self.label = label or ""
        self.width = width
        self.stream = stream or sys.stdout
        self.t0 = time.time()
        self.done = 0
        self._last_pct = -10
        self.is_tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self.unicode = _terminal_unicode()

    def _bar(self, width, pct):
        filled = min(width, max(0, int(width * pct / 100.0)))
        if self.unicode:
            return _c("█" * filled, "96") + _c("░" * (width - filled), "90")
        return _c("#" * filled, "96") + _c("-" * (width - filled), "90")

    def update(self, done, force=False):
        self.done = int(done)
        pct = min(100.0, self.done * 100.0 / self.total) if self.total > 0 else 0.0
        elapsed = max(0.001, time.time() - self.t0)
        speed = self.done / elapsed
        if self.is_tty:
            now = time.time()
            if not force and now - getattr(self, "_last_draw", 0) < 0.08:
                return
            self._last_draw = now
            cols = max(20, _term_width() - 1)
            if self.total > 0:
                eta = (self.total - self.done) / speed if speed > 0 else 0
                pct_txt = f"{pct:5.1f}%"
                size_txt = f"{human_size(self.done)}/{human_size(self.total)}"
                rate_txt = human_rate(speed)
                eta_txt = f"剩余 {human_eta(eta)}"
                label = _dtruncate(self.label, max(8, min(20, cols // 3)))
                bar_w = min(self.width, max(8, cols // 4))
                show_eta = show_rate = show_size = True
                while True:
                    parts = [f"  {label}", f"[{'#' * bar_w}]", pct_txt]
                    if show_size:
                        parts.append(size_txt)
                    if show_rate:
                        parts.append(rate_txt)
                    if show_eta:
                        parts.append(eta_txt)
                    plain = "  ".join(parts)
                    if _dwidth(plain) <= cols:
                        break
                    if bar_w > 8:
                        bar_w -= 2
                    elif show_eta:
                        show_eta = False
                    elif show_rate:
                        show_rate = False
                    elif _dwidth(label) > 8:
                        label = _dtruncate(label, 8)
                    elif show_size:
                        show_size = False
                    else:
                        break
                bar = self._bar(bar_w, pct)
                line = f"\r\033[K  {_c(label, '1')} [{bar}] {pct_txt}"
                if show_size:
                    line += "  " + size_txt
                if show_rate:
                    line += "  " + _c(rate_txt, "92")
                if show_eta:
                    line += "  " + eta_txt
                self.stream.write(line)
            else:
                label = _dtruncate(self.label, max(8, min(24, cols // 3)))
                line = f"\r\033[K  {_c(label, '1')} {human_size(self.done)}  {_c(human_rate(speed), '92')}"
                self.stream.write(line)
            self.stream.flush()
        else:
            pct_int = int(pct // 10 * 10)
            if force or (self.total > 0 and pct_int >= self._last_pct + 10):
                self._last_pct = pct_int
                if self.total > 0:
                    msg = (f"  {self.label} {min(100, pct_int)}%  "
                           f"{human_size(self.done)}/{human_size(self.total)}")
                    if _ui is not None:
                        for ln in _ui.wrap(msg, _ui.content_width()):
                            self.stream.write(ln + "\n")
                    else:
                        self.stream.write(msg + "\n")
                else:
                    self.stream.write(f"  {self.label} {human_size(self.done)}\n")
                self.stream.flush()

    def finish(self, ok=True):
        if self.is_tty:
            if self.total > 0 and self.done < self.total:
                self.update(self.total, force=True)
            self.stream.write("\n")
            self.stream.flush()
        elif ok:
            msg = f"  {self.label} 完成（{human_size(self.done)}）"
            if _ui is not None:
                for ln in _ui.wrap(msg, _ui.content_width()):
                    self.stream.write(ln + "\n")
            else:
                self.stream.write(msg + "\n")
            self.stream.flush()


def _http_open(url, timeout=30, head=False, headers=None):
    hdr = {
        "User-Agent": "exam-record-launcher/2.0 (cross-platform; +https://github.com/liang1481624299/exam_record_frigate_plugin)",
        "Accept": "*/*",
    }
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(url, headers=hdr, method="HEAD" if head else "GET")
    return urllib.request.urlopen(req, timeout=timeout)


PARALLEL_MIN_SIZE = 8 * 1024 * 1024  # 8 MB 以上的文件才启用分片并发下载


def _range_probe(url, timeout=30):
    """探测服务器是否支持 Range 分片，返回文件总大小（字节）；不支持则返回 0。"""
    try:
        with _http_open(url, timeout=timeout, headers={"Range": "bytes=0-0"}) as resp:
            if getattr(resp, "status", 200) != 206:
                return 0
            cr = resp.headers.get("Content-Range") or ""
            if "/" not in cr:
                return 0
            total = int(cr.rsplit("/", 1)[1])
            return total if total > 0 else 0
    except Exception:
        return 0


def _fetch_range(url, part_path, start, end, timeout, on_bytes):
    """下载单个字节区间，断线或长时间无进展时从已写入位置重试。"""
    pos = start
    last_err = None
    # 分片使用较短的单次读超时与尝试总时限，避免一个卡住的 TCP 连接把整个补齐流程挂住。
    read_timeout = min(float(timeout or 30), 12.0)
    attempt_limit = 45.0
    for attempt in range(4):
        try:
            with _http_open(url, timeout=read_timeout,
                            headers={"Range": f"bytes={pos}-{end}"}) as resp:
                if getattr(resp, "status", 200) != 206:
                    raise IOError(f"服务器不支持分片（HTTP {getattr(resp, 'status', 200)}）")
                started = time.monotonic()
                with open(part_path, "r+b") as fp:
                    fp.seek(pos)
                    while pos <= end:
                        if time.monotonic() - started > attempt_limit:
                            raise TimeoutError("分片下载超时（长时间无足够进展）")
                        chunk = resp.read(64 * 1024)
                        if not chunk:
                            break
                        fp.write(chunk)
                        pos += len(chunk)
                        on_bytes(len(chunk))
            if pos <= end:
                raise IOError("分片连接提前结束")
            return
        except Exception as e:  # noqa: BLE001 - 重试同一分片
            last_err = e
            if attempt < 3:
                time.sleep(0.8 * (attempt + 1))
    raise last_err or IOError("分片下载失败")


def _download_segmented(url, part, total, label, timeout=30, progress=True):
    """将大文件切成多个 Range 分片并发下载，显著提升限速单连接的镜像速度。"""
    if total < PARALLEL_MIN_SIZE:
        return False
    connections = max(4, min(16, total // (2 * 1024 * 1024)))
    chunk = int(math.ceil(total / connections / 65536.0) * 65536)
    ranges = []
    start = 0
    while start < total:
        end = min(total - 1, start + chunk - 1)
        ranges.append((start, end))
        start = end + 1
    with open(part, "wb") as fp:
        fp.truncate(total)
    bar = ProgressBar(total, label) if progress else None
    done = [0]
    lock = threading.Lock()

    def on_bytes(n):
        with lock:
            done[0] += n
            if bar:
                bar.update(done[0])

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(ranges)) as pool:
        futs = [pool.submit(_fetch_range, url, str(part), s, e, timeout, on_bytes)
                for s, e in ranges]
        for fut in concurrent.futures.as_completed(futs):
            exc = fut.exception()
            if exc is not None:
                for f in futs:
                    f.cancel()
                if bar:
                    bar.finish(False)
                raise exc
    if done[0] != total:
        if bar:
            bar.finish(False)
        raise IOError(f"分片下载长度不符：{done[0]}/{total}")
    if bar:
        bar.finish(True)
    return True


def download(url, dest, label="下载", timeout=30, expected_sha256=None, progress=True,
             parallel=True):
    """流式下载到 dest（先写 dest.part，完成后原子替换）。大文件自动 Range 分片并发。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    total = 0
    try:
        if parallel:
            range_total = _range_probe(url, timeout=timeout)
            if range_total:
                try:
                    _say_info(f"{label}：检测到分片支持，并发下载（{range_total / 1048576:.1f} MB）…")
                    if _download_segmented(url, part, range_total, label,
                                           timeout=timeout, progress=progress):
                        total = range_total
                        if expected_sha256:
                            _check_sha256(part, expected_sha256)
                        os.replace(part, dest)
                        return dest
                except Exception as e:  # noqa: BLE001 - 分片失败回退单连接
                    part.unlink(missing_ok=True)
                    _say_warn(f"分片下载失败，回退单连接：{str(e)[:120]}")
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
            _check_sha256(part, expected_sha256)
        os.replace(part, dest)
        return dest
    except Exception:
        part.unlink(missing_ok=True)
        raise


def _check_sha256(path, expected_sha256):
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for blk in iter(lambda: fp.read(1024 * 1024), b""):
            h.update(blk)
    actual = h.hexdigest().lower()
    if actual != expected_sha256.lower():
        raise ValueError(f"SHA-256 校验失败：期望 {expected_sha256[:12]}… 实际 {actual[:12]}…")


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


def probe_source(url, timeout=6, bytes_limit=512 * 1024):
    """读取最多 bytes_limit 字节并测速。成功返回 dict(speed=bytes/s, bytes=got)，失败返回 None。"""
    t0 = time.monotonic()
    got = 0
    try:
        headers = {"Range": f"bytes=0-{bytes_limit - 1}"}
        with _http_open(url, timeout=timeout, headers=headers) as resp:
            code = getattr(resp, "status", 200)
            if code >= 400:
                return None
            while got < bytes_limit:
                if time.monotonic() - t0 > timeout:
                    break
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                got += len(chunk)
    except Exception:
        if got <= 0:
            return None
    dt = max(0.001, time.monotonic() - t0)
    if got <= 0:
        return None
    return {"speed": got / dt, "bytes": got, "seconds": dt}


def _normalize_sources(urls):
    items = []
    for idx, item in enumerate(urls):
        if isinstance(item, (tuple, list)):
            name, url = str(item[0]), str(item[1])
        else:
            name, url = f"源{idx + 1}", str(item)
        items.append((name, url))
    return items


def probe_sources(urls, timeout=6, bytes_limit=512 * 1024, show=True):
    """并行测速所有源，返回 [(name, url, speed_or_None)]，按速度从快到慢排序（不可达/失败排后）。"""
    items = _normalize_sources(urls)
    results = []
    if not items:
        return results
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
        futs = {pool.submit(probe_source, url, timeout, bytes_limit): (name, url)
                for name, url in items}
        for fut in concurrent.futures.as_completed(futs):
            name, url = futs[fut]
            try:
                res = fut.result()
            except Exception:
                res = None
            results.append((name, url, res["speed"] if res else None))
    results.sort(key=lambda x: (x[2] is None, -(x[2] or 0)))
    if show and len(results) > 1:
        parts = []
        for name, _, speed in results:
            if speed is None:
                parts.append(f"{name} 不可达")
            else:
                parts.append(f"{name} {human_rate(speed)}")
        if _ui is not None:
            _ui.pack("  [测速] ", parts, sep="  ·  ", prefix_color="96")
        else:
            print("  [测速] " + "  |  ".join(parts))
    return results


def download_first(urls, dest, label="下载", expected_sha256=None, timeout=60,
                   head_timeout=6, progress=True, min_size=0, probe=True):
    """先并行测速，再从最快的源开始下载；失败自动切下一个。全部失败抛出异常。"""
    last_err = None
    raw = _normalize_sources(urls)
    if probe and len(raw) > 1:
        probed = probe_sources(raw, timeout=head_timeout, show=True)
        ordered = [(n, u) for n, u, _ in probed]
    else:
        ordered = raw
    for idx, (name, url) in enumerate(ordered):
        try:
            _say_info(f"正在下载 {label}：{name}")
            download(url, dest, label=f"{label} · {name}", timeout=timeout,
                     expected_sha256=expected_sha256, progress=progress)
            if min_size and dest.exists() and dest.stat().st_size < min_size:
                raise IOError(f"文件过小（{dest.stat().st_size} 字节），疑似下载不完整")
            _say_ok(f"{label}：{dest.name}（{human_size(dest.stat().st_size)}）")
            return dest
        except Exception as e:  # noqa: BLE001 - 多源回退需要吞掉单源异常
            last_err = e
            _say_warn(f"{name} 下载失败：{str(e)[:160]}")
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
