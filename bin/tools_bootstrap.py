#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""便携/系统小工具的版本检查、缺失补齐与更新（仅标准库，跨平台）。

覆盖：ffmpeg / ffprobe / mediamtx / git / python。
- Windows：优先复用已验证的 bin/ensure_*.ps1（支持 -Force 更新）。
- macOS/Linux：mediamtx 从 GitHub Release 下载到 bin/tools；ffmpeg/git 优先系统安装，
  缺失时尝试 Homebrew / apt / dnf / pacman（按需提权），失败给出中文指引且不阻断 Docker 启动。

用法：
    python3 bin/tools_bootstrap.py check     只检查版本
    python3 bin/tools_bootstrap.py ensure    补齐缺失/过旧工具
    python3 bin/tools_bootstrap.py update    强制更新可便携更新的工具（mediamtx）
"""
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

BIN_DIR = Path(__file__).resolve().parent
TOOLS_DIR = BIN_DIR / "tools"
sys.path.insert(0, str(BIN_DIR))
import progress  # noqa: E402

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0

MEDIAMTX_VERSION = "v1.23.0"
# 低于该版本视为过旧，自动更新（mediamtx 为项目实际验证版本）
MIN_VERSIONS = {
    "mediamtx": "1.23.0",
    "ffmpeg": "4.4.0",
    "ffprobe": "4.4.0",
    "git": "2.30.0",
}

GITHUB_PROXY = "https://gh-proxy.com/"


def platform_key():
    m = platform.machine().lower()
    arch = "arm64" if m in ("arm64", "aarch64") else "amd64"
    if IS_WIN:
        return f"win-{arch}"
    if IS_MAC:
        return f"darwin-{arch}"
    return f"linux-{arch}"


def _exe_name(name):
    return name + (".exe" if IS_WIN else "")


def _tool_candidates(name):
    """bin/tools 优先，其次 PATH。"""
    exe = _exe_name(name)
    return [TOOLS_DIR / exe, Path("") / exe]


# 便携版工具的子目录布局（MinGit 解压后在 tools/git/cmd 下，便携 Python 在 tools/python 下）
EXTRA_REL_PATHS = {
    "git": [Path("git") / "cmd" / _exe_name("git"),
            Path("git") / "bin" / _exe_name("git")],
    "python": [Path("python") / _exe_name("python")],
}


def find_tool(name):
    for rel in EXTRA_REL_PATHS.get(name, []):
        p = TOOLS_DIR / rel
        if p.exists() and p.stat().st_size > 0:
            return p
    local = TOOLS_DIR / _exe_name(name)
    if local.exists() and local.stat().st_size > 0:
        return local
    found = shutil.which(_exe_name(name))
    return Path(found) if found else None


def _version_of(path, args, pattern):
    try:
        r = subprocess.run([str(path)] + args, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=15,
                           creationflags=CREATE_NO_WINDOW)
        text = (r.stdout or "") + "\n" + (r.stderr or "")
        m = re.search(pattern, text)
        return m.group(1) if m else ""
    except Exception:
        return ""


def detect_version(name, path):
    if name in ("ffmpeg", "ffprobe"):
        return _version_of(path, ["-version"], r"version\s+([0-9][0-9.\w-]*)")
    if name == "git":
        return _version_of(path, ["--version"], r"version\s+([0-9][0-9.\w-]*)")
    if name == "mediamtx":
        for args in (["--version"], ["-version"], ["version"]):
            v = _version_of(path, args, r"(?:v)?(\d+\.\d+\.\d+)")
            if v:
                return v
        return ""
    if name == "python":
        return platform.python_version()
    return ""


def parse_version(v):
    nums = re.findall(r"\d+", str(v or ""))
    return tuple(int(x) for x in nums[:4]) if nums else (0,)


def is_outdated(name, version):
    need = MIN_VERSIONS.get(name)
    if not need or not version:
        return False
    return parse_version(version) < parse_version(need)


def check_all():
    result = []
    for name in ("ffmpeg", "ffprobe", "mediamtx", "git"):
        path = find_tool(name)
        version = detect_version(name, path) if path else ""
        source = "bin/tools" if path and str(path).startswith(str(TOOLS_DIR)) else ("系统 PATH" if path else "")
        result.append({
            "name": name,
            "ok": bool(path),
            "version": version,
            "path": str(path) if path else "",
            "source": source,
            "latest": MEDIAMTX_VERSION if name == "mediamtx" else "",
            "need_update": bool(path and is_outdated(name, version)),
        })
    # python 始终是当前解释器
    result.append({
        "name": "python",
        "ok": True,
        "version": platform.python_version(),
        "path": sys.executable,
        "source": "当前解释器",
        "latest": "",
        "need_update": False,
    })
    return result


# ---------------------------------------------------------------- mediamtx 下载

def _mediamtx_asset():
    key = platform_key()
    files = {
        "win-amd64": f"mediamtx_{MEDIAMTX_VERSION}_windows_amd64.zip",
        "darwin-arm64": f"mediamtx_{MEDIAMTX_VERSION}_darwin_arm64.tar.gz",
        "darwin-amd64": f"mediamtx_{MEDIAMTX_VERSION}_darwin_amd64.tar.gz",
        "linux-amd64": f"mediamtx_{MEDIAMTX_VERSION}_linux_amd64.tar.gz",
        "linux-arm64": f"mediamtx_{MEDIAMTX_VERSION}_linux_arm64.tar.gz",
    }
    fname = files.get(key)
    if not fname:
        return None, None
    base = f"https://github.com/bluenviron/mediamtx/releases/download/{MEDIAMTX_VERSION}/{fname}"
    return fname, [base, GITHUB_PROXY + base]


def _is_within(base, target):
    """target 解析后是否位于 base 目录内（兼容 Python 3.8，不使用 3.9+ 的 is_relative_to）。"""
    base_abs = os.path.abspath(str(base))
    target_abs = os.path.abspath(str(target))
    try:
        return os.path.commonpath([base_abs, target_abs]) == base_abs
    except ValueError:
        # Windows 下跨盘符等情况
        return False


def _safe_extract_zip(zf, dest):
    """解压 zip 并校验每个成员路径，防止 Zip Slip 路径穿越。"""
    dest_abs = os.path.abspath(str(dest))
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        unsafe = (name.startswith("/") or (len(name) >= 2 and name[1] == ":")
                  or ".." in Path(name).parts)
        if unsafe or not _is_within(dest_abs, os.path.join(dest_abs, name)):
            raise RuntimeError("压缩包内含越界路径成员，已中止解压：" + info.filename)
    zf.extractall(dest_abs)


def _safe_extract_tar(tf, dest):
    """解压 tar；Python 3.12+ 使用 data 安全过滤器，旧版本（3.8–3.11）先校验路径再解压。"""
    dest_abs = os.path.abspath(str(dest))
    try:
        tf.extractall(dest_abs, filter="data")
    except TypeError:
        # 旧版 Python 不支持 filter 参数：手动校验全部成员后再按旧行为解压
        for member in tf.getmembers():
            name = member.name.replace("\\", "/")
            unsafe = (name.startswith("/") or (len(name) >= 2 and name[1] == ":")
                      or ".." in Path(name).parts)
            if unsafe:
                raise RuntimeError("压缩包内含越界路径成员，已中止解压：" + member.name)
        tf.extractall(dest_abs)


def install_mediamtx(force=False, log=print):
    target = TOOLS_DIR / _exe_name("mediamtx")
    if target.exists() and not force:
        return True
    fname, urls = _mediamtx_asset()
    if not fname:
        log(f"  [mediamtx] 当前平台 {platform_key()} 无预编译包，请手动安装。")
        return False
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = TOOLS_DIR / (".dl_" + fname)
    try:
        progress.download_first(
            urls, tmp, label="MediaMTX", timeout=300,
            min_size=1_000_000, progress=True)
        extract_dir = TOOLS_DIR / (".extract_mediamtx")
        extract_dir.mkdir(exist_ok=True)
        if fname.endswith(".zip"):
            with zipfile.ZipFile(tmp) as zf:
                _safe_extract_zip(zf, extract_dir)
        else:
            with tarfile.open(tmp, "r:gz") as tf:
                _safe_extract_tar(tf, extract_dir)
        found = None
        for p in extract_dir.rglob("mediamtx*"):
            if p.is_file() and (p.name == "mediamtx" or p.name == "mediamtx.exe"):
                found = p
                break
        if not found:
            log("  [mediamtx] 压缩包中未找到可执行文件。")
            return False
        shutil.copy2(found, target)
        if not IS_WIN:
            os.chmod(target, 0o755)
        shutil.rmtree(extract_dir, ignore_errors=True)
        log(f"  [mediamtx] 已安装 {target}（{MEDIAMTX_VERSION}）")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"  [mediamtx] 安装失败：{str(e)[:200]}")
        return False
    finally:
        tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------- 系统工具

def _run_live(cmd, log=print):
    log("  $ " + " ".join(cmd))
    return progress.run_live(cmd, timeout=900)


def _admin_live(cmd, log=print):
    """需要 root 的系统包安装：统一走 elevate（Linux sudo / macOS osascript / Windows UAC）。"""
    log("  $ (管理员授权) " + " ".join(cmd))
    try:
        import elevate
        return elevate.run_admin(cmd, timeout=1200)
    except Exception as e:  # noqa: BLE001
        log("  提权执行失败：" + str(e)[:160])
        return 1


def install_system_tool(name, log=print):
    """ffmpeg / git 缺失时尝试系统包管理器；返回是否安装成功。"""
    if IS_MAC:
        brew = shutil.which("brew") or ("/opt/homebrew/bin/brew" if Path("/opt/homebrew/bin/brew").exists() else None)
        if not brew:
            if name == "git":
                log("  [git] 未找到 Homebrew，已请求安装 Xcode 命令行工具（含 git），请在弹窗中点“安装”，完成后重新运行。")
                progress.run_live(["xcode-select", "--install"], timeout=20)
            else:
                log("  [ffmpeg] 未找到 Homebrew，请先安装 Homebrew 后执行：brew install ffmpeg")
            return False
        pkg = "ffmpeg" if name in ("ffmpeg", "ffprobe") else "git"
        return _run_live([brew, "install", pkg], log) == 0

    if IS_LINUX:
        pkg = "ffmpeg" if name in ("ffmpeg", "ffprobe") else "git"
        if shutil.which("apt-get"):
            return _admin_live(["apt-get", "update"], log) == 0 and \
                _admin_live(["apt-get", "install", "-y", pkg], log) == 0
        if shutil.which("dnf"):
            return _admin_live(["dnf", "install", "-y", pkg], log) == 0
        if shutil.which("pacman"):
            return _admin_live(["pacman", "-S", "--noconfirm", pkg], log) == 0
        if shutil.which("apk"):
            return _admin_live(["apk", "add", pkg], log) == 0
    log(f"  [{name}] 未找到可用的系统包管理器，请手动安装 {name}。")
    return False


def _run_ps1(script, force=False, log=print):
    ps1 = BIN_DIR / script
    if not ps1.exists():
        return False
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)]
    if force:
        cmd.append("-Force")
    log(f"  调用 {script} …")
    return progress.run_live(cmd, timeout=1200) == 0


def ensure_all(log=print, auto_install=True):
    """检查并补齐/更新工具，返回最新 check_all 结果。"""
    rows = check_all()
    if not auto_install:
        return rows
    for row in rows:
        name = row["name"]
        if name == "python":
            continue
        need = (not row["ok"]) or row.get("need_update")
        if not need:
            continue
        log(f"  [工具] {name} " + ("缺失，开始补齐…" if not row["ok"] else f"版本 {row['version']} 过旧，开始更新…"))
        if name == "mediamtx":
            if IS_WIN:
                ok = _run_ps1("ensure_mediamtx.ps1", force=row.get("need_update", False), log=log)
                if not ok:
                    ok = install_mediamtx(force=row.get("need_update", False), log=log)
            else:
                ok = install_mediamtx(force=row.get("need_update", False), log=log)
            if not ok:
                log("  [警告] mediamtx 未就绪，摄像头采集链路可能不可用（不影响 Frigate 容器启动）。")
        elif name in ("ffmpeg", "ffprobe"):
            if IS_WIN:
                ok = _run_ps1("ensure_ffmpeg.ps1", force=row.get("need_update", False), log=log)
            else:
                ok = install_system_tool("ffmpeg", log)
            if not ok:
                log("  [警告] ffmpeg/ffprobe 未就绪，摄像头采集与视频处理可能不可用。")
        elif name == "git":
            if IS_WIN:
                ok = _run_ps1("ensure_git.ps1", force=row.get("need_update", False), log=log)
            else:
                ok = install_system_tool("git", log)
            if not ok:
                log("  [警告] git 未就绪，自动更新代码将跳过（不影响当前版本启动）。")
    return check_all()


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "check"
    if cmd == "check":
        rows = check_all()
        for r in rows:
            mark = "[完成]" if r["ok"] else "[缺失]"
            ver = f" {r['version']}" if r["version"] else ""
            upd = "（可更新）" if r.get("need_update") else ""
            print(f"  {mark} {r['name']:<9}{ver:<16} {r['path'] or r['source']}{upd}")
        return 0 if all(r["ok"] for r in rows) else 1
    if cmd == "ensure":
        rows = ensure_all()
        return 0 if all(r["ok"] for r in rows) else 1
    if cmd == "update":
        install_mediamtx(force=True)
        if IS_WIN:
            _run_ps1("ensure_git.ps1", force=True)
            _run_ps1("ensure_ffmpeg.ps1", force=True)
        else:
            install_system_tool("ffmpeg")
            install_system_tool("git")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
