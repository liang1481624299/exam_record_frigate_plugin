# -*- coding: utf-8 -*-
"""
生成考场机离线部署包（在可联网、已拉取 Frigate 镜像的机器上运行）。
用法：
  python bin/make_offline_bundle.py --with-image
  python bin/make_offline_bundle.py --dry-run
产物默认输出到项目上级目录的 exam_record_offline_bundle/：
  exam_record_frigate_plugin/   项目源码 + 当前平台的 bin/tools（不含运行数据、历史导出与录制）
  frigate_image.tar              Frigate 镜像（--with-image）
  离线部署说明.txt               目标机操作步骤
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
DEFAULT_OUT = PROJECT_ROOT.parent / "exam_record_offline_bundle"
IGNORE = shutil.ignore_patterns(".git", "data", "log", "exports", "recordings", "__pycache__", "*.pyc", "*.log", "*.pid")


def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd))
    return subprocess.run(cmd, **kw)


def main():
    ap = argparse.ArgumentParser(description="生成考场机离线部署包")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="输出目录（默认项目上级目录）")
    ap.add_argument("--image", default="", help="要导出的 Frigate 镜像名（默认自动从本机镜像中选 frigate）")
    ap.add_argument("--with-image", action="store_true", help="同时 docker save Frigate 镜像（离线目标机必需）")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不复制/导出")
    args = ap.parse_args()

    out = Path(args.out)
    dest = out / "exam_record_frigate_plugin"
    img = args.image
    if not img:
        r = run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"], capture_output=True, text=True, timeout=20)
        imgs = [x.strip() for x in (r.stdout or "").splitlines() if "frigate" in x.lower()]
        if imgs:
            img = imgs[0]
    print(f"项目: {PROJECT_ROOT}")
    print(f"输出: {out}")
    print(f"镜像: {img or '未找到（将跳过镜像导出）'}")
    if args.dry_run:
        print("dry-run：不执行复制与导出。")
        return 0
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    shutil.copytree(PROJECT_ROOT, dest, ignore=IGNORE, dirs_exist_ok=True)
    (dest / "bin" / "data" / "config").mkdir(parents=True, exist_ok=True)
    print("已复制项目文件（含 bin/tools）到", dest)
    if args.with_image:
        if not img:
            print("[错误] 未找到 Frigate 镜像，无法导出；请先 docker pull 或加 --image")
            return 1
        tar = out / "frigate_image.tar"
        r = run(["docker", "save", "-o", str(tar), img])
        if r.returncode != 0:
            print("[错误] docker save 失败")
            return 1
        print("已导出镜像:", tar)
    guide = out / "离线部署说明.txt"
    guide.write_text(f"""考场机离线部署说明（{os.name} 生成）
====================================
1. 把整个 exam_record_frigate_plugin 文件夹拷到目标机 D:\\ 根目录（不要放桌面或嵌套目录）。
2. 若目标机尚未加载 Frigate 镜像，在本目录执行：
   docker load -i frigate_image.tar
3. 进入 exam_record_frigate_plugin，先做离线预检：
   bin\\tools\\python\\python.exe bin\\launcher.py doctor
   （Linux/macOS 用 python3 bin/launcher.py doctor）
4. 预检通过后双击「Windows启动控制台.cmd」（Linux 用 ./linux启动控制台.sh，macOS 双击 .command）。
5. 打开 http://127.0.0.1:8899，检查实时画面、摄像头、麦克风与导出目录。
6. 考前在 Frigate 界面画好 exam_zone（画一次会自动保留，改分辨率也不会丢）。
7. 详细说明见 bin/docs/考场部署与离线安装.md、bin/docs/信息员操作卡.md。
""", encoding="utf-8")
    print("完成，输出目录:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())