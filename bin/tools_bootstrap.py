#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""便携/系统小工具的版本检查、缺失补齐与更新（仅标准库，跨平台）。

覆盖：ffmpeg / ffprobe / mediamtx / git / python。
- Windows：便携 Python + 便携 MinGit（清华/南大/北外镜像测速择优）+ 便携 FFmpeg/MediaMTX。
- macOS/Linux：优先系统已有工具；ffmpeg/ffprobe 缺失时直接从 npmmirror 高速镜像
  下载 ffmpeg-static 单文件（x86_64 / arm64 自动识别，Mac 两种架构共用同一个 .command）。
- 所有多源下载都先并行测速，按实测速度从快到慢尝试，避免“连上了但只有几 KB/s”。

用法：
    python3 bin/tools_bootstrap.py check     只检查版本
    python3 bin/tools_bootstrap.py ensure    补齐缺失/过旧工具
    python3 bin/tools_bootstrap.py update    强制更新可便携更新的工具
"""
import gzip
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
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

GITHUB_PROXIES = [
    "https://gh-proxy.org/",
    "https://gh-proxy.com/",
    "https://ghproxy.net/",
    "https://ghfast.top/",
]
MINGIT_VERSION = "2.56.1.2"
MINGIT_SHA256 = "e9a9cad9be796c049d2bf709aadb728d85615011675b8e0c67548bda66f30d28"
# ffmpeg-static 6.1.1：单文件 gzip 二进制，npmmirror 主站与 CDN 双地址
FFMPEG_STATIC_BASE = [
    ("npmmirror 镜像", "https://registry.npmmirror.com/-/binary/ffmpeg-static/b6.1.1"),
    ("npmmirror CDN", "https://cdn.npmmirror.com/binaries/ffmpeg-static/b6.1.1"),
]


def _hardware_arch():
    """真实 CPU 架构。macOS 上即使 Python 跑在 Rosetta 转译下，也用 sysctl 取硬件架构，
    避免在 Apple Silicon 上误下 x86_64 二进制（未装 Rosetta 时无法执行）。"""
    if IS_MAC:
        try:
            r = subprocess.run(["sysctl", "-n", "hw.optional.arm64"],
                               capture_output=True, text=True, timeout=6)
            if (r.stdout or "").strip() == "1":
                return "arm64"
        except Exception:
            pass
    m = platform.machine().lower()
    return "arm64" if m in ("arm64", "aarch64") else "amd64"


def platform_key():
    arch = _hardware_arch()
    if IS_WIN:
        return f"win-{arch}"
    if IS_MAC:
        return f"darwin-{arch}"
    return f"linux-{arch}"


def ffmpeg_platform_key():
    """ffmpeg-static 的资源命名使用 x64 / arm64（与 mediamtx 的 amd64 命名不同）。"""
    arch = _hardware_arch()
    if IS_WIN:
        # 暂不区分 Windows ARM64：x64 版本可原生/经系统兼容层运行
        return "win32-x64"
    if IS_MAC:
        return "darwin-arm64" if arch == "arm64" else "darwin-x64"
    return "linux-arm64" if arch == "arm64" else "linux-x64"


def _exe_name(name):
    return name + (".exe" if IS_WIN else "")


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
        return _version_of(path, ["-version"], r"version\s+n?([0-9][0-9.\w-]*)")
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
        ok = bool(path and version)
        source = "bin/tools" if path and str(path).startswith(str(TOOLS_DIR)) else ("系统 PATH" if path else "")
        result.append({
            "name": name,
            "ok": ok,
            "version": version,
            "path": str(path) if path else "",
            "source": source,
            "latest": MEDIAMTX_VERSION if name == "mediamtx" else "",
            "need_update": bool(ok and is_outdated(name, version)),
        })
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


# ---------------------------------------------------------------- FFmpeg（国内高速 gzip 源）

def _gunzip_to(src_gz, dest):
    dest = Path(dest)
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        with gzip.open(src_gz, "rb") as gz, open(tmp, "wb") as out:
            shutil.copyfileobj(gz, out, length=1024 * 1024)
        if tmp.stat().st_size < 1024 * 50:
            raise IOError("解压后的 FFmpeg 可执行文件异常偏小")
        os.replace(tmp, dest)
        if not IS_WIN:
            os.chmod(dest, 0o755)
    finally:
        tmp.unlink(missing_ok=True)


def install_ffmpeg(force=False, log=print):
    """从 npmmirror 高速源安装便携 ffmpeg / ffprobe 到 bin/tools。"""
    ff = TOOLS_DIR / _exe_name("ffmpeg")
    fp = TOOLS_DIR / _exe_name("ffprobe")
    if not force and ff.exists() and fp.exists() \
            and parse_version(detect_version("ffmpeg", ff)) >= parse_version(MIN_VERSIONS["ffmpeg"]) \
            and parse_version(detect_version("ffprobe", fp)) >= parse_version(MIN_VERSIONS["ffprobe"]):
        return True
    key = ffmpeg_platform_key()
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        for tool in ("ffmpeg", "ffprobe"):
            target = TOOLS_DIR / _exe_name(tool)
            if target.exists() and not force:
                v = detect_version(tool, target)
                if v and not is_outdated(tool, v):
                    continue
            fname = f"{tool}-{key}.gz"
            urls = [(f"{name}", f"{base}/{fname}") for name, base in FFMPEG_STATIC_BASE]
            gz_path = TOOLS_DIR / (".dl_" + fname)
            try:
                progress.download_first(
                    urls, gz_path, label=f"FFmpeg {tool}", timeout=120,
                    head_timeout=6, min_size=1_000_000, progress=True)
                _gunzip_to(gz_path, target)
            finally:
                gz_path.unlink(missing_ok=True)
            if not detect_version(tool, target):
                raise RuntimeError(f"{tool} 无法运行（可能架构不匹配）")
            log(f"  [工具] {tool} 就绪：{detect_version(tool, target)}（国内镜像 ffmpeg-static）")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"  [警告] FFmpeg 便携版下载失败：{str(e)[:200]}")
        if IS_MAC or IS_LINUX:
            log("  [工具] 尝试系统包管理器兜底安装 ffmpeg…")
            return install_system_tool("ffmpeg", log)
        return False


# ---------------------------------------------------------------- MinGit（Windows 便携 Git）

def _mingit_urls():
    base_name = f"MinGit-{MINGIT_VERSION}-64-bit.zip"
    official = f"https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/{base_name}"
    return [
        ("清华 TUNA 镜像", f"https://mirrors.tuna.tsinghua.edu.cn/github-release/git-for-windows/git/LatestRelease/{base_name}"),
        ("南大 NJU 镜像", f"https://mirror.nju.edu.cn/github-release/git-for-windows/git/LatestRelease/{base_name}"),
        ("北外 BFSU 镜像", f"https://mirrors.bfsu.edu.cn/github-release/git-for-windows/git/LatestRelease/{base_name}"),
    ] + [(f"加速 {p.split('//')[1].split('/')[0]}", p + official) for p in GITHUB_PROXIES] + [
        ("GitHub 官方源（慢速兜底）", official),
    ]


def install_git_windows(force=False, log=print):
    target = TOOLS_DIR / "git"
    if target.joinpath("cmd", "git.exe").exists() and not force:
        return True
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    tmp_zip = TOOLS_DIR / ".dl_mingit.zip"
    extract_dir = TOOLS_DIR / ".extract_git"
    try:
        progress.download_first(
            _mingit_urls(), tmp_zip, label="便携 Git (MinGit)",
            expected_sha256=MINGIT_SHA256, timeout=180, head_timeout=6,
            min_size=20_000_000, progress=True)
        shutil.rmtree(extract_dir, ignore_errors=True)
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(tmp_zip) as zf:
            _safe_extract_zip(zf, extract_dir)
        src = None
        if (extract_dir / "cmd" / "git.exe").exists():
            src = extract_dir
        else:
            for d in extract_dir.iterdir():
                if d.is_dir() and (d / "cmd" / "git.exe").exists():
                    src = d
                    break
        if not src:
            raise RuntimeError("MinGit 压缩包结构异常，未找到 cmd/git.exe")
        old = TOOLS_DIR / ".git.old"
        if target.exists():
            shutil.rmtree(old, ignore_errors=True)
            target.rename(old)
        shutil.move(str(src), str(target))
        shutil.rmtree(old, ignore_errors=True)
        log(f"  [工具] 便携 Git 就绪：{TOOLS_DIR / 'git' / 'cmd' / 'git.exe'}")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"  [警告] 便携 Git 安装失败：{str(e)[:200]}")
        return False
    finally:
        tmp_zip.unlink(missing_ok=True)
        shutil.rmtree(extract_dir, ignore_errors=True)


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
        return None, [], None
    base = f"https://github.com/bluenviron/mediamtx/releases/download/{MEDIAMTX_VERSION}/{fname}"
    # 优先国内可用的 GitHub 加速源，官方直连仅作为最后兜底
    domestic = [(f"国内加速 {p.split('//')[1].split('/')[0]}", p + base) for p in GITHUB_PROXIES]
    official = ("GitHub 官方源（慢速兜底）", base)
    return fname, domestic, official


def _is_within(base, target):
    """target 解析后是否位于 base 目录内（兼容 Python 3.8，不使用 3.9+ 的 is_relative_to）。"""
    base_abs = os.path.abspath(str(base))
    target_abs = os.path.abspath(str(target))
    try:
        return os.path.commonpath([base_abs, target_abs]) == base_abs
    except ValueError:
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
        for member in tf.getmembers():
            name = member.name.replace("\\", "/")
            unsafe = (name.startswith("/") or (len(name) >= 2 and name[1] == ":")
                      or ".." in Path(name).parts)
            if unsafe:
                raise RuntimeError("压缩包内含越界路径成员，已中止解压：" + member.name)
        tf.extractall(dest_abs)


def install_mediamtx(force=False, log=print):
    target = TOOLS_DIR / _exe_name("mediamtx")
    if target.exists() and not force and detect_version("mediamtx", target):
        return True
    fname, domestic, official = _mediamtx_asset()
    if not fname:
        log(f"  [mediamtx] 当前平台 {platform_key()} 无预编译包，请手动安装。")
        return False
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = TOOLS_DIR / (".dl_" + fname)
    try:
        try:
            progress.download_first(
                domestic, tmp, label="MediaMTX（国内加速）", timeout=300, head_timeout=6,
                min_size=1_000_000, progress=True)
        except Exception as e:  # noqa: BLE001
            log(f"  [mediamtx] 国内加速源下载失败，尝试 GitHub 官方源：{str(e)[:160]}")
            progress.download_first(
                [official], tmp, label="MediaMTX（官方兜底）", timeout=300,
                head_timeout=6, min_size=1_000_000, progress=True, probe=False)
        extract_dir = TOOLS_DIR / ".extract_mediamtx"
        shutil.rmtree(extract_dir, ignore_errors=True)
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
        log(f"  [工具] mediamtx 就绪：{target}（{MEDIAMTX_VERSION}）")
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


def _ubuntu_codename():
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("VERSION_CODENAME="):
                return line.split("=", 1)[1].strip().strip('"')
            if line.startswith("UBUNTU_CODENAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except Exception:
        pass
    return ""


def _ubuntu_mirror_prefix(base, codename):
    src = Path("/tmp/exam_apt_mirror.list")
    empty = Path("/tmp/exam_apt_sourceparts")
    empty.mkdir(parents=True, exist_ok=True)
    src.write_text(
        f"deb {base} {codename} main restricted universe multiverse\n"
        f"deb {base} {codename}-updates main restricted universe multiverse\n"
        f"deb {base} {codename}-security main restricted universe multiverse\n",
        encoding="utf-8")
    return ["apt-get",
            "-o", f"Dir::Etc::sourcelist={src}",
            "-o", f"Dir::Etc::sourceparts={empty}"]


def apt_install_with_fallback(packages, log=print):
    """apt 安装：先用默认源，失败时依次切换中科大/阿里云/清华镜像重试。"""
    if isinstance(packages, str):
        packages = [packages]
    if not shutil.which("apt-get"):
        return False
    def try_install(prefix):
        return _admin_live(prefix + ["install", "-y"] + list(packages), log) == 0

    _admin_live(["apt-get", "update"], log)
    if try_install(["apt-get"]):
        return True
    codename = _ubuntu_codename()
    if not codename:
        return False
    for base in ("https://mirrors.ustc.edu.cn/ubuntu/",
                 "https://mirrors.aliyun.com/ubuntu/",
                 "https://mirrors.tuna.tsinghua.edu.cn/ubuntu/"):
        try:
            with urllib.request.urlopen(base + f"dists/{codename}/InRelease", timeout=4) as resp:
                if getattr(resp, "status", 200) >= 400:
                    continue
        except Exception:
            continue
        log(f"默认 apt 源不可用，改用国内镜像安装：{base}")
        prefix = _ubuntu_mirror_prefix(base, codename)
        _admin_live(prefix + ["update"], log)
        if try_install(prefix):
            return True
    return False


def install_system_tool(name, log=print):
    """ffmpeg / git 缺失时尝试系统包管理器；返回是否安装成功。"""
    if IS_MAC:
        brew = shutil.which("brew") or ("/opt/homebrew/bin/brew" if Path("/opt/homebrew/bin/brew").exists() else None)
        if not brew:
            if name == "git":
                log("  [git] 未找到 Homebrew，已请求安装 Xcode 命令行工具（含 git），请在弹窗中点“安装”，完成后重新运行。")
                progress.run_live(["xcode-select", "--install"], timeout=20)
            else:
                log("  [ffmpeg] 未找到 Homebrew 且便携源不可用，请检查网络后重试。")
            return False
        pkg = "ffmpeg" if name in ("ffmpeg", "ffprobe") else "git"
        return _run_live([brew, "install", pkg], log) == 0

    if IS_LINUX:
        pkg = "ffmpeg" if name in ("ffmpeg", "ffprobe") else "git"
        if shutil.which("apt-get"):
            return apt_install_with_fallback(pkg, log)
        if shutil.which("dnf"):
            return _admin_live(["dnf", "install", "-y", pkg], log) == 0
        if shutil.which("pacman"):
            return _admin_live(["pacman", "-S", "--noconfirm", pkg], log) == 0
        if shutil.which("apk"):
            return _admin_live(["apk", "add", pkg], log) == 0
    log(f"  [{name}] 未找到可用的系统包管理器，请手动安装 {name}。")
    return False


def ensure_all(log=print, auto_install=True, names=None):
    """检查并补齐/更新工具，返回最新 check_all 结果。names 可限定只处理某几项。"""
    rows = check_all()
    if not auto_install:
        return rows
    wanted = set(names) if names else None
    handled_ffmpeg = False
    for row in rows:
        name = row["name"]
        if name == "python":
            continue
        if wanted is not None and name not in wanted:
            continue
        need = (not row["ok"]) or row.get("need_update")
        if not need:
            continue
        if name in ("ffmpeg", "ffprobe"):
            if handled_ffmpeg:
                continue
            handled_ffmpeg = True
            # 只要任一缺失/过旧，就一起确保 ffmpeg + ffprobe
            log("  [工具] 补齐便携 FFmpeg/ffprobe（优先 npmmirror 国内镜像，自动测速）…")
            ok = install_ffmpeg(force=bool(row.get("need_update")), log=log)
            if not ok:
                log("  [错误] ffmpeg/ffprobe 未就绪，启动将被阻止。")
            continue
        if name == "mediamtx":
            log("  [工具] 补齐 MediaMTX（国内加速源优先，自动测速）…")
            ok = install_mediamtx(force=bool(row.get("need_update")), log=log)
            if not ok:
                log("  [错误] mediamtx 未就绪，启动将被阻止。")
            continue
        if name == "git":
            if IS_WIN:
                log("  [工具] 补齐便携 Git（国内高校镜像测速优先）…")
                ok = install_git_windows(force=bool(row.get("need_update")), log=log)
            else:
                log("  [工具] 补齐系统 Git…")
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
        install_ffmpeg(force=True)
        if IS_WIN:
            install_git_windows(force=True)
        else:
            install_system_tool("git")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
