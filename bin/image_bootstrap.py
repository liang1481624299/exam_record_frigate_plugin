#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Frigate 镜像并行加速拉取（Windows / Linux / macOS 通用，仅标准库）。

为什么需要它：
    `docker pull` 在国内镜像源上通常是单连接慢慢拉，2GB 左右的 Frigate 镜像
    可能只有 0.4 MB/s，首次启动经常超过 20 分钟超时，考场机第一次打开会直接
    失败。本模块直接按 Docker Registry v2 协议读取 manifest，把各层 blob 切成
    Range 分片并发下载到临时目录，校验 sha256 后组装成 docker load 可识别的
    OCI 归档再一次性载入，通常几分钟内完成。

对外只有一个入口：
    pull_image_accelerated(image, platform="linux/amd64", log=print) -> bool
    成功返回 True；源不支持 Range、鉴权失败或任何异常时抛异常，由调用方回退
    `docker pull`。
"""
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import progress  # noqa: E402

ACCEPT_MANIFEST = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])
UA = "exam-record-launcher/2.0 (cross-platform; +https://github.com/liang1481624299/exam_record_frigate_plugin)"
CHUNK_SIZE = 8 * 1024 * 1024
MAX_WORKERS = int(os.environ.get("EXAM_IMAGE_WORKERS") or 24)
READ_TIMEOUT = 45
MAX_TOTAL_SECONDS = int(os.environ.get("EXAM_IMAGE_TIMEOUT") or 1200)


def parse_image_ref(ref):
    """拆分 registry / repository / tag，返回 (registry, repo, tag, repo_tag)。"""
    ref = ref.strip()
    if "://" in ref:
        ref = ref.split("://", 1)[1]
    if "@" in ref:
        ref = ref.split("@", 1)[0]
    last_slash = ref.rfind("/")
    last_colon = ref.rfind(":")
    if last_colon > last_slash:
        name, tag = ref[:last_colon], ref[last_colon + 1:]
    else:
        name, tag = ref, "latest"
    parts = name.split("/")
    if len(parts) == 1:
        registry, repo = "registry-1.docker.io", "library/" + parts[0]
        repo_tag = f"{parts[0]}:{tag}"
    elif "." in parts[0] or ":" in parts[0] or parts[0] == "localhost":
        registry, repo = parts[0], "/".join(parts[1:])
        repo_tag = f"{registry}/{repo}:{tag}"
    else:
        registry, repo = "registry-1.docker.io", name
        repo_tag = f"{name}:{tag}"
    if registry == "docker.io":
        registry = "registry-1.docker.io"
    return registry, repo, tag, repo_tag


class Registry:
    """最小 Docker Registry v2 客户端：匿名 Bearer token + manifest/blob 读取。"""

    def __init__(self, registry, repo, log=print):
        self.registry = registry
        self.repo = repo
        self.base = f"https://{registry}"
        self.log = log
        self.token = None
        self._challenge = None
        self._lock = threading.Lock()

    def _open(self, url, headers=None, timeout=30, method="GET"):
        hdr = {"User-Agent": UA, "Accept": "*/*"}
        if headers:
            hdr.update(headers)
        if self.token:
            hdr["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(url, headers=hdr, method=method)
        ctx = ssl.create_default_context()
        return urllib.request.urlopen(req, timeout=timeout, context=ctx)

    def _get_token(self, challenge=None, force=False):
        with self._lock:
            if self.token and not force:
                return self.token
            ch = challenge or self._challenge
            if not ch:
                return None
            params = dict(re.findall(r'(\w+)="([^"]*)"', ch))
            realm = params.pop("realm", "")
            if not realm:
                return None
            q = urllib.parse.urlencode(params)
            url = realm + ("&" if "?" in realm else "?") + q
            with urllib.request.urlopen(urllib.request.Request(
                    url, headers={"User-Agent": UA}), timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            tok = data.get("token") or data.get("access_token")
            if not tok:
                raise RuntimeError("镜像仓库未返回访问令牌")
            self.token = tok
            self._challenge = ch
            return tok

    def open_with_auth(self, path_or_url, headers=None, timeout=30, method="GET"):
        url = path_or_url if path_or_url.startswith("http") else self.base + path_or_url
        try:
            return self._open(url, headers=headers, timeout=timeout, method=method)
        except urllib.error.HTTPError as e:
            if e.code != 401:
                raise
            ch = e.headers.get("WWW-Authenticate", "")
            if ch.lower().startswith("bearer"):
                self._challenge = ch
                self._get_token(ch, force=True)
            e.close()
            return self._open(url, headers=headers, timeout=timeout, method=method)

    def get_bytes(self, path, headers=None, timeout=60):
        with self.open_with_auth(path, headers=headers, timeout=timeout) as resp:
            return resp.read()

    def refresh_token(self):
        if self._challenge:
            self._get_token(self._challenge, force=True)


def _sha256_bytes(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for blk in iter(lambda: fp.read(1024 * 1024), b""):
            h.update(blk)
    return "sha256:" + h.hexdigest()


def _select_platform(index_doc, platform):
    want_os, _, want_arch = (platform or "linux/amd64").partition("/")
    want_arch = want_arch.split("/", 1)[0]
    for m in index_doc.get("manifests") or []:
        p = m.get("platform") or {}
        if p.get("os") == want_os and p.get("architecture") == want_arch:
            return m
    raise RuntimeError(f"镜像清单中没有 {platform} 架构")


def _probe_range(reg, blob_path):
    """确认仓库支持 Range 分片，返回 blob 总大小（字节）。"""
    try:
        with reg.open_with_auth(blob_path, headers={"Range": "bytes=0-0"}, timeout=30) as resp:
            if getattr(resp, "status", 200) != 206:
                return 0
            cr = resp.headers.get("Content-Range") or ""
            if "/" not in cr:
                return 0
            total = int(cr.rsplit("/", 1)[1])
            return total if total > 0 else 0
    except Exception:
        return 0


def _fetch_chunk(reg, blob_path, local_path, start, end, on_bytes):
    """下载单个 Range 分片；连接中断时从已写入位置重试。"""
    pos = start
    last_err = None
    for attempt in range(6):
        try:
            with reg.open_with_auth(blob_path, headers={"Range": f"bytes={pos}-{end}"},
                                     timeout=READ_TIMEOUT) as resp:
                status = getattr(resp, "status", 200)
                if status != 206:
                    raise IOError(f"源站未按 Range 返回分片（HTTP {status}）")
                with open(local_path, "r+b") as fp:
                    fp.seek(pos)
                    while pos <= end:
                        want = min(64 * 1024, end - pos + 1)
                        chunk = resp.read(want)
                        if not chunk:
                            break
                        fp.write(chunk)
                        pos += len(chunk)
                        on_bytes(len(chunk))
            if pos <= end:
                raise IOError("分片连接提前结束")
            return
        except Exception as e:  # noqa: BLE001
            last_err = e
            code = getattr(e, "code", None)
            if code == 401:
                reg.refresh_token()
            if attempt < 5:
                time.sleep(0.8 * (attempt + 1))
    raise IOError(f"分片下载失败：{last_err}")


def _download_blobs(reg, blobs, blobs_dir, log):
    """并发下载所有 blob（config + layers），带进度和 sha256 校验。"""
    blobs_dir.mkdir(parents=True, exist_ok=True)
    unique = {}
    for item in blobs:
        unique[item["digest"]] = item
    total = sum(int(i.get("size") or 0) for i in unique.values())
    bar = progress.ProgressBar(total, "Frigate 镜像")
    done = [0]
    lock = threading.Lock()

    def on_bytes(n):
        with lock:
            done[0] += min(n, max(0, total - done[0]))
            bar.update(done[0])

    tasks = []
    paths = {}
    for digest, item in unique.items():
        if not digest.startswith("sha256:") or len(digest) != 71:
            raise RuntimeError("不支持的镜像层摘要：" + digest)
        size = int(item.get("size") or 0)
        if size <= 0:
            continue
        local = blobs_dir / digest.split(":", 1)[1]
        paths[digest] = local
        with open(local, "wb") as fp:
            fp.truncate(size)
        # 小文件（< CHUNK_SIZE）整块下载；大文件切成分片并发
        if size <= CHUNK_SIZE:
            tasks.append((digest, 0, size - 1))
        else:
            start = 0
            while start < size:
                end = min(size - 1, start + CHUNK_SIZE - 1)
                tasks.append((digest, start, end))
                start = end + 1

    # 小文件（config 等）先同步拿，避免为几十字节占线程
    small = [t for t in tasks if t[2] - t[1] + 1 <= 256 * 1024]
    big = [t for t in tasks if t not in small]

    def run_one(task):
        digest, start, end = task
        blob_path = f"/v2/{reg.repo}/blobs/{digest}"
        _fetch_chunk(reg, blob_path, str(paths[digest]), start, end, on_bytes)

    # 预检 Range 支持（只需对第一个大 blob 探测）
    if big:
        big_digest = big[0][0]
        blob_path = f"/v2/{reg.repo}/blobs/{big_digest}"
        if _probe_range(reg, blob_path) <= 0:
            raise RuntimeError("镜像源不支持 Range 分片并发，回退 docker pull")
    for t in small:
        run_one(t)
    if big:
        started = time.time()
        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(big))) as pool:
            futs = [pool.submit(run_one, t) for t in big]
            for fut in as_completed(futs):
                fut.result()
                if time.time() - started > MAX_TOTAL_SECONDS:
                    for f in futs:
                        f.cancel()
                    raise RuntimeError("镜像下载超时")
    bar.finish(True)
    # 逐层校验 sha256
    log("[更新] 正在校验镜像层完整性（sha256）…")
    for digest, local in paths.items():
        actual = _sha256_file(local)
        if actual != digest:
            raise RuntimeError(f"镜像层校验失败：{digest[:19]}… 实际 {actual[:19]}…")
    return paths


def _safe_extract_path(name):
    name = name.replace("\\", "/")
    if name.startswith("/") or ".." in Path(name).parts:
        raise RuntimeError("归档路径非法：" + name)
    return name


def assemble_oci_archive(tmp_dir, manifest_bytes, manifest_digest, manifest_doc,
                         config_digest, blob_paths, image_ref, repo_tag, platform):
    """组装 docker load 可识别的 OCI 布局 + docker-archive manifest.json。"""
    oci = tmp_dir / "oci"
    blobs_dir = oci / "blobs" / "sha256"
    blobs_dir.mkdir(parents=True, exist_ok=True)
    # manifest / config / layers 全部放进 blobs/sha256
    manifest_hex = manifest_digest.split(":", 1)[1]
    (blobs_dir / manifest_hex).write_bytes(manifest_bytes)
    for digest, src in blob_paths.items():
        dst = blobs_dir / digest.split(":", 1)[1]
        if Path(src) != dst:
            shutil.copyfile(src, dst)
    # OCI 镜像布局标记
    (oci / "oci-layout").write_text(json.dumps({"imageLayoutVersion": "1.0.0"}), encoding="utf-8")
    want_os, _, want_arch = (platform or "linux/amd64").partition("/")
    index = {
        "schemaVersion": 2,
        "manifests": [{
            "mediaType": manifest_doc.get("mediaType") or "application/vnd.oci.image.manifest.v1+json",
            "digest": manifest_digest,
            "size": len(manifest_bytes),
            "platform": {"architecture": want_arch.split("/", 1)[0], "os": want_os},
            "annotations": {
                "org.opencontainers.image.ref.name": repo_tag.split(":")[-1],
                "io.containerd.image.name": image_ref,
            },
        }],
    }
    (oci / "index.json").write_text(json.dumps(index), encoding="utf-8")
    # 兼容经典 docker save 格式，确保 docker load 能识别仓库名与标签
    layers = [b["digest"].split(":", 1)[1] for b in (manifest_doc.get("layers") or [])]
    docker_manifest = [{
        "Config": "blobs/sha256/" + config_digest.split(":", 1)[1],
        "RepoTags": [repo_tag],
        "Layers": ["blobs/sha256/" + h for h in layers],
    }]
    (oci / "manifest.json").write_text(json.dumps(docker_manifest), encoding="utf-8")

    tar_path = tmp_dir / "frigate_image.tar"
    with tarfile.open(tar_path, "w") as tf:
        for name in ("oci-layout", "index.json", "manifest.json"):
            tf.add(str(oci / name), arcname=name, recursive=False)
        for name in sorted(p.name for p in blobs_dir.iterdir()):
            tf.add(str(blobs_dir / name), arcname="blobs/sha256/" + name, recursive=False)
    return tar_path


def _docker_available():
    try:
        r = subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"],
                           capture_output=True, text=True, timeout=20)
        return r.returncode == 0
    except Exception:
        return False


def pull_image_accelerated(image, platform="linux/amd64", log=print):
    """并行下载 Frigate 镜像并 docker load；失败抛异常，由调用方回退 docker pull。"""
    registry, repo, tag, repo_tag = parse_image_ref(image)
    want_os, _, want_arch = (platform or "linux/amd64").partition("/")
    want_arch = want_arch.split("/", 1)[0]
    log(f"[更新] 正在并行加速拉取 Frigate 镜像：{image}（{platform}）")
    reg = Registry(registry, repo, log=log)

    # 1) manifest list -> 选中平台镜像 manifest
    index_raw = reg.get_bytes(f"/v2/{repo}/manifests/{tag}",
                              headers={"Accept": ACCEPT_MANIFEST}, timeout=60)
    index_doc = json.loads(index_raw.decode("utf-8", "replace"))
    if index_doc.get("manifests"):
        chosen = _select_platform(index_doc, platform)
        m_digest = chosen.get("digest")
        man_raw = reg.get_bytes(f"/v2/{repo}/manifests/{m_digest}",
                                headers={"Accept": ACCEPT_MANIFEST}, timeout=60)
        if _sha256_bytes(man_raw) != m_digest:
            raise RuntimeError("镜像 manifest 校验失败")
        manifest_digest = m_digest
    else:
        man_raw = index_raw
        manifest_digest = _sha256_bytes(man_raw)
    manifest_doc = json.loads(man_raw.decode("utf-8", "replace"))
    layers = manifest_doc.get("layers") or []
    config_desc = manifest_doc.get("config") or {}
    if not layers or not config_desc.get("digest"):
        raise RuntimeError("镜像 manifest 缺少层或配置信息")

    # 2) 查 config 验证目标架构
    cfg_raw = reg.get_bytes(f"/v2/{repo}/blobs/{config_desc['digest']}", timeout=60)
    if _sha256_bytes(cfg_raw) != config_desc["digest"]:
        raise RuntimeError("镜像 config 校验失败")
    cfg = json.loads(cfg_raw.decode("utf-8", "replace"))
    if cfg.get("architecture") and cfg.get("architecture") != want_arch:
        raise RuntimeError(f"镜像架构不符：期望 {want_arch}，实际 {cfg.get('architecture')}")

    blobs = [{"digest": config_desc["digest"], "size": int(config_desc.get("size") or len(cfg_raw))}]
    total = 0
    for layer in layers:
        digest = layer.get("digest")
        if not digest:
            raise RuntimeError("镜像层缺少 digest")
        size = int(layer.get("size") or 0)
        blobs.append({"digest": digest, "size": size})
        total += size
    log(f"[更新] Frigate 镜像共 {len(layers)} 层，压缩体积约 {total / 1048576:.1f} MB，"
        f"使用 {MAX_WORKERS} 路并发下载（支持断点重试）")

    tmp_dir = Path(tempfile.mkdtemp(prefix="exam_frigate_image_"))
    try:
        blobs_dir = tmp_dir / "oci" / "blobs" / "sha256"
        blob_paths = _download_blobs(reg, blobs, blobs_dir, log)
        # 把 config 的原始字节以 config_desc 的摘要保存（_download_blobs 已按摘要下载）
        tar_path = assemble_oci_archive(tmp_dir, man_raw, manifest_digest, manifest_doc,
                                        config_desc["digest"], blob_paths, image, repo_tag, platform)
        log(f"[更新] 镜像归档已就绪（{tar_path.stat().st_size / 1048576:.1f} MB），正在载入 Docker…")
        rc = progress.run_live(["docker", "load", "-i", str(tar_path)], timeout=600)
        if rc != 0:
            raise RuntimeError(f"docker load 失败（退出码 {rc}）")
        if not _docker_available():
            raise RuntimeError("docker load 后 Docker 不可用")
        log(f"[更新] 镜像载入完成：{repo_tag}")
        return True
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
