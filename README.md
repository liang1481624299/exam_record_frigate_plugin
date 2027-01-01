<div align="center">

# 音乐学院考试录像系统 · Exam Record Frigate Plugin

**面向音乐学院考试的无人值守录像与自动分段导出系统 —— 摄像头采集、Frigate 检测录制、四按钮控制台、按考序表自动命名导出，全平台启动。**

![Frigate](https://img.shields.io/badge/Frigate-0.18-2496ED?logo=docker&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.8%2B-3776AB?logo=python&logoColor=white)
![FFmpeg](https://img.shields.io/badge/FFmpeg-libx264%20%2F%20VAAPI%20%2F%20VideoToolbox-007808?logo=ffmpeg&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Windows%20%C2%B7%20macOS%20%C2%B7%20Linux-lightgrey)
![Runtime](https://img.shields.io/badge/Runtime-Offline-success)
![Status](https://img.shields.io/badge/Status-Active-green)

[简介](#简介) · [功能](#功能) · [架构](#技术架构) · [快速开始](#快速开始) · [首次使用与跨平台运行时](#首次使用zip-解压版与各平台运行时) · [目录结构](#目录结构) · [接口速查](#接口速查) · [文档索引](#文档索引) · [已知限制](#已知限制与后续)

</div>

---

## 简介

**音乐学院考试无人值守录像系统**，用于每考场 1 台笔记本 + 1 个 USB 摄像头的独立部署场景，作为考试唯一证据。运行期不依赖外网，技术侧统一安装，信息员只需点几下按钮即可完成整场考试录制、手动补录与导出。

系统由三部分组成：

- **采集层（宿主机 ffmpeg）**：按平台枚举并采集 USB 摄像头 / 麦克风，H.264 + AAC 编码后推 RTSP 到本机 mediamtx（Docker Desktop 在 WSL2 里看不到 Windows USB 摄像头，所以采集放在宿主机）。
- **检测与录制层（Frigate 容器）**：OpenVINO CPU 人形检测，`exam_zone` 区域事件，整场连续录制 + 10 秒分段 + 导出接口。
- **控制与导出层（`bin/server/app.py` + `frontend/`）**：`127.0.0.1:8899` 控制台，四按钮考试控制、Frigate 录像状态监听、自动导出整场 mp4、考序表对号命名、批量导出、`manifest.csv`、人工校对页与 ZIP 打包。

## 功能

| 模块 | 说明 |
| :--- | :--- |
| **考试控制** | 「开始考试 / 停止考试」控制整场考试；「开始录制 / 停止录制」在考试中手动截取当前 Frigate 录像片段，停止后自动导出到 `exports/manual/` |
| **考前自检向导** | 控制台一键检查本机时间、摄像头、采集进程、mediamtx、Frigate、实时画面、麦克风电平、磁盘、导出目录与 `exam_zone`；支持试录 10 秒并直接回放确认音画；未通过自检开始考试会二次确认 |
| **状态监听与告警** | 顶部实时显示考试阶段（未开始 / 准备中 / 考试进行中 / 已停止保存中）、Frigate 实际录像状态（正在录制 / 已停止）、大号已录计时，以及磁盘不足、无音轨、录像停止等显著告警 |
| **启动全新状态与防误操作** | 每次启动控制台自动清空考生段、考务信息、批次与已保存录像列表，旧导出归档到 `bin/data/previous_runs/`；考试中防休眠/息屏、停止考试与离开页面二次确认、磁盘过低自动停止并导出 |
| **自动分段** | 考生进入 `exam_zone` 画面出现 person → 开始该考生段，离开 → 结束；仅合并时间重叠的重复事件，上下场过快不会被并成同一段，当前在台标「进行中」 |
| **摄像头与音频** | 自动枚举多摄像头/麦克风，未保存选择时优先匹配 `DEMO1` 设备；H.264 High + yuv420p；AAC 128 kbps 48 kHz；编码默认自动（硬件 NVENC/QSV/AMF/VAAPI/VideoToolbox 优先，失败回退 libx264，可手动降级软件编码）；考试中锁定拍摄设置 |
| **整场导出** | 停止考试自动等待尾段落盘 → 调 Frigate 导出整场 → 复制到 `exports/`；导出期间自动维持 3 天连续保留并恢复空闲配置 |
| **批量导出与命名** | 上传考序表 CSV → 按考生段逐段导出，自动命名 `考场_YYYYMMDD_场次_序号_班级_学号_姓名_HHMMSS.mp4`，没有考序表或对不上号时按时间顺序命名 `candidate_no1.mp4`、`candidate_no2.mp4`… |
| **人工校对与打包** | `exports/manifest.csv` 记录来源、起止时间、时长、文件名、对号状态、音轨、考试状态、大小与 SHA256；`/review` 支持视频预览、修改起止时间、合并/拆分考生段、标记缺考/补录、改信息同步改名；一键打包 ZIP |
| **完整性与考试报告** | 导出文件默认只读并计算 SHA256；基于 Frigate 录像片段检测缺段（>15 秒）与覆盖率；`/report` 生成可打印/下载的单页考试报告，并可保存到导出目录 |
| **首次关联与自动更新** | ZIP 解压版（无 `.git`）首次启动自动 `git init` 关联官方仓库、备份现有代码后拉取最新 `main` 并对齐；已是 Git 仓库则启动时先走国内可用的 GitHub 加速源（gh-proxy / ghproxy.net / ghfast.top），再回退 GitHub 直连与 Gitee；本地改动先备份 patch + `git stash`，冲突以远程为准并保留备份；仅 CRLF 噪声自动规范化；考试进行中自动跳过更新；Windows/macOS/Linux 根启动脚本会先自复制到临时目录再执行，更新不会覆盖正在运行的批处理/终端脚本 |
| **环境自补齐与实时进度** | 统一彩色终端界面、步骤进度条与下载进度条；自动发现并拉起容器运行时（Kiri / Docker Desktop / OrbStack / Colima / Rancher / Podman / 原生 Docker 均可，Windows Docker Desktop；macOS/Linux 无可用运行时时默认下载安装官方 Docker Desktop，Linux 服务器安装 Docker Engine）；所有多源下载先并行测速再按速度选择最快源，按需补齐便携 Python、MinGit、FFmpeg、mediamtx；仅系统级安装/启动时按需提权，不整体以 root 运行 |
| **容错** | 单线程导出队列、失败重试、等待尾段保护、配置与 `exam_zone` 跨重启保留；每次启动重置业务状态，历史导出归档不丢文件 |
| **自动日志上报** | 启动失败、摄像头采集异常、正常停止（每次运行结束）或运行中卡住（控制台无响应 / 考试录制中采集进程退出）时，自动收集 `bin/data` 全部日志与状态 JSON、脱敏后合并成一个 Issue 提交；token 放 `bin/data/github_report.json` 或 `.txt`，随项目文件夹分发，不进公开仓库 |
| **账号与考场下发** | **预留功能，默认不启用**：已预留 `/api/account/status|login|logout|exam-info` 与前端卡片；后续接服务端下发操作员、考场、场次与名单 |

## 技术架构

```
USB 摄像头 + 麦克风
   │  DirectShow / V4L2 / AVFoundation（宿主机 ffmpeg 采集 + 编码）
   ▼
ffmpeg ── RTSP push ──▶ mediamtx (127.0.0.1:18554)
                              │  rtsp://host.docker.internal:18554/exam
                              ▼
                     Frigate 容器 (127.0.0.1:8971)
                     ├─ OpenVINO CPU 人形检测 / exam_zone
                     ├─ 连续录制 + 10 秒分段（带音轨）
                     └─ 导出接口
                              ▲
                              │ HTTP API
                     bin/server/app.py (127.0.0.1:8899)
                     ├─ 枚举摄像头/麦克风、管采集
                     ├─ 四按钮状态机、手动录制、自动导出
                     ├─ 考序表对号、批量导出、manifest、ZIP
                     └─ frontend/index.html + review.html
                              │
                              ▼
                     bin/exports/（导出成品） · bin/recordings/（原始录制） · bin/data/（配置与状态）
```

## 快速开始

### 环境要求

| 依赖 | 版本 / 说明 |
| :--- | :--- |
| 容器运行时 | Windows：Docker Desktop（WSL2 后端）；macOS / Windows：启动器自动发现并拉起 Kiri、Docker Desktop、OrbStack、Colima、Rancher Desktop、Podman Desktop 等任意可部署 Frigate 的容器运行时；都没有时默认下载安装官方 Docker Desktop；Linux：Docker Engine（缺失时自动安装并启动，兼容 systemd 与容器环境直接拉起 dockerd；Ubuntu 默认 apt 源不可用时自动改用中科大/阿里云/清华镜像源） |
| Frigate 镜像 | 多架构镜像（含 `linux/amd64` 与 `linux/arm64`），默认依次尝试 `docker.cnb.cool/frigate-cn/frigate:stable`、`ghcr.dockerproxy.net/blakeblackshear/frigate:stable`、`ghcr.io/blakeblackshear/frigate:stable`、`blakeblackshear/frigate:stable`；离线机需提前 `docker load` |
| 小工具 | 首次启动自动补齐到 `bin/tools/`：Windows 便携 Python 3.13 + MinGit + FFmpeg，全平台便携 FFmpeg/ffprobe（优先 npmmirror 国内高速镜像，测速择优）与 mediamtx；系统已装的 ffmpeg / git / python 会优先复用；可用 `python bin/tools_bootstrap.py check` 查看版本、`ensure` 补齐、`update` 强制更新 |
| 浏览器 | 任意现代浏览器，访问 `http://127.0.0.1:8899` |

### 启动与停止

| 系统 | 启动 | 停止 | 命令行 |
| :--- | :--- | :--- | :--- |
| Windows | 双击 `Windows启动控制台.cmd` | `Windows停止控制台.cmd` | `bin\tools\python\python.exe bin\launcher.py start` |
| Linux | `./linux启动控制台.sh` | `./linux停止控制台.sh` | `python3 bin/launcher.py start` |
| macOS | 双击 `mac启动控制台.command`（x86_64 / Apple Silicon arm64 共用） | `mac停止控制台.command` | `python3 bin/launcher.py start` |

启动流程（`bin/launcher.py start`，各步骤实时打印状态与进度）：

1. **代码更新 / 首次关联**（`bin/update.py --on-start`）：Git 仓库优先从国内可用加速源（gh-proxy / ghproxy.net / ghfast.top）拉取最新 `main`，再回退 GitHub 直连与 Gitee；ZIP 解压版先备份代码，再 `git init` 关联官方仓库、拉取并对齐到最新提交。本地未提交改动会先备份 patch 并暂存，绝不覆盖；考试进行中或存在待恢复考试时跳过更新。
2. **容器运行时与镜像**（`bin/docker_runtime.py`）：按「当前环境 → 各 docker context → 已知 unix/lima socket」三级发现可用运行时（兼容 Kiri / Docker Desktop / OrbStack / Colima / Rancher / Podman），成功后仅在当前进程注入 `DOCKER_HOST` / `DOCKER_CONTEXT`，不修改用户全局配置；未运行则按平台拉起，完全没有运行时时 macOS/Windows 默认下载安装官方 Docker Desktop，Linux 自动安装 Docker Engine。随后检查本机 Frigate 镜像，缺失时按镜像源顺序拉取（显示进度），已有镜像则后台按间隔刷新。
3. **小工具补齐**（`bin/tools_bootstrap.py`）：检查 ffmpeg / ffprobe / mediamtx / git / python 版本，缺失或过旧时下载便携版或调用系统包管理器安装（需要授权时走提权通道）。
4. **启动服务**：首次运行从 `.example` 模板复制 `bin/data/config/config.yaml` 与 `mediamtx.yml`，启动 Frigate 容器、控制台（8899）与采集，并打开浏览器。启动后的后台镜像刷新不会阻塞进入考试界面。

> 内置国内备用源：`https://gitee.com/liangdong_xu/exam_record_frigate_plugin.git`。
> GitHub 不可达时，Windows / Linux / macOS 启动脚本第 1 步与 `bin/update.py` 都会自动回退到该 Gitee 仓库拉取最新源码；
> 也可以在 `bin/data/update.json` 中显式覆盖 `github_url` / `gitee_url`：
>
> ```json
> {
>   "github_url": "https://github.com/liang1481624299/exam_record_frigate_plugin.git",
>   "gitee_url": "https://gitee.com/liangdong_xu/exam_record_frigate_plugin.git",
>   "auto_update_git": true,
>   "auto_start_docker": true,
>   "auto_pull_image": true,
>   "image_pull_interval_hours": 24
> }
> ```
>
> 也可用环境变量 `GITHUB_REPO_URL` / `GITEE_REPO_URL` 覆盖；临时跳过启动更新可设置 `EXAM_SKIP_UPDATE=1`，跳过自动更新与镜像拉取可设 `EXAM_AUTO_UPDATE=0`。

常用命令：

```bash
python bin/launcher.py start          # 启动 Frigate 容器 + 控制台并打开浏览器
python bin/launcher.py status         # 查看 Frigate / 控制台 / 采集状态
python bin/launcher.py stop --all     # 停止采集、控制台与 Frigate 容器
python bin/launcher.py doctor         # 考场机离线预检（等价 python bin/preflight.py）
python bin/update.py --check          # 只检查代码 / 运行时 / 镜像 / 工具状态，不改动环境
python bin/docker_runtime.py          # 诊断容器运行时（context、socket、架构、是否就绪）
python bin/tools_bootstrap.py check    # 检查 ffmpeg / mediamtx / git / python 版本
python bin/smoke_test.py --seconds 12 # 自动冒烟：开始考试→录制→停止→自动导出→校验
python bin/make_offline_bundle.py --with-image  # 生成离线部署包
```

**自动日志上报（Issue）**

- 所有运行日志统一写入项目根目录 `log/`，并按来源分类：`log/startup/`（launcher、环境自检 bootstrap、自动更新 update、WSL 安装）、`log/python/`（控制台 server.out/err、watchdog、auto_save、frigate_watchdog）、`log/frigate/`（Frigate 容器日志）、`log/capture/`（ffmpeg 摄像头采集）、`log/mediamtx/`、`log/docker/`。升级后首次启动会把旧版散落在 `bin/data/*.log` 的日志自动迁移到对应子目录；`log/` 已加入 `.gitignore`。
- `launcher.py stop` 在正常停止后自动把整份 `log/` 目录下的所有分类日志与 `bin/data` 状态 JSON 合并脱敏后提交到一个 GitHub Issue；Frigate 容器日志由后台 `run_frigate_log.py` 持续采集。
- 运行期间 `run_watchdog.py` 后台监控控制台接口与采集进程：连续卡住超过阈值（默认 30 秒，`EXAM_WATCHDOG_HANG_SECONDS` 可调）时自动上报一次；启动失败、环境自检失败、摄像头采集未就绪也会自动上报。自动上报只通过 GitHub API 静默提交 Issue，成功或失败都不会打开浏览器；没有有效 token 时只保留本地报告并提示。
- 自动提交依赖 token：放在 `bin/data/github_report.json`（`{"token":"github_pat_..."}`）或 `bin/data/github_report.txt`（纯文本），或环境变量 `EXAM_GITHUB_TOKEN`。该文件在 `.gitignore` 内，**不要把真实 token 提交到公开仓库**；发给测试者时请打包整个项目文件夹，让该文件随包带上。
- 关闭自动上报：设置环境变量 `EXAM_AUTO_REPORT=0`。本地仍会保留报告在 `bin/data/reports/`；也可手动执行 `python bin/log_report.py --reason "问题描述"`（手动加 `--open` 才用浏览器打开预填页面）。

### 首次使用：ZIP 解压版与各平台运行时

**为什么 ZIP 下载后第一次启动会「克隆源码」？**
从 GitHub 点 `Code → Download ZIP` 得到的目录没有 `.git`，无法直接 `git pull`。启动器检测到 `bin/launcher.py` 存在但无 `.git` 时，会先把现有代码（不含 `bin/tools`、`bin/data`、录像与导出）完整备份到 `bin/data/backup/pre-git-init-<时间戳>/`，然后 `git init`、关联官方仓库、`git fetch --depth 1` 拉取最新 `main`（终端显示 git 下载进度），最后 `git reset --hard FETCH_HEAD` 对齐。`reset` 只对齐被 Git 跟踪的源码，被忽略的便携工具、配置、录像和导出都会保留。之后每次启动即按普通 Git 仓库自动更新。

**进度条与下载源**
便携 Python、MinGit、FFmpeg、mediamtx、Frigate 镜像以及 `git fetch` 都在当前终端实时输出彩色进度：交互终端为动态进度条（含已下载/总大小、速度与剩余时间），被重定向到日志时按每 10% 输出一行。多源下载会先并行测速再按速度选择最快源（不会“连上慢源就卡几小时”）：Python 优先 npmmirror / python.org 测速，MinGit 测速清华/南大/北外镜像，FFmpeg/ffprobe 直接走 npmmirror 的 ffmpeg-static 国内高速镜像（Windows / macOS x86_64 / macOS arm64 / Linux 自动识别），MediaMTX 与源码在 GitHub 加速源间测速择优；8 MB 以上且服务器支持 Range 的文件自动启用多连接分片并发下载（macOS 实测 MediaMTX 由单连接 293 秒降到约 30 秒）；Git 更新前先并行探测各源码源 `info/refs` 延迟（总等待上限 4 秒）再选最快的源拉取；Frigate 镜像默认走国内可访问的多架构镜像源。

**macOS（含 Apple Silicon M 系列）**

1. 首次运行若弹出「安装命令行开发者工具」（Xcode Command Line Tools，自带 `python3` 与 `git`），点击**安装**，完成后重新双击 `mac启动控制台.command`。同一个 `.command` 同时适配 Intel x86_64 与 Apple Silicon arm64，无需区分架构。
2. 若双击 `.command` 被 Gatekeeper 提示「无法打开，因为无法验证开发者」：在 Finder 中**右键点文件 → 打开 → 在弹窗再点「打开」**；或打开「终端」，把文件拖入窗口后回车（等价 `sh mac启动控制台.command`）。
3. 容器运行时自动发现并拉起，任意能部署 Frigate 的 Docker 兼容运行时都可以：
   - 优先探测并使用已安装的 **Kiri / Docker Desktop / OrbStack / Colima / Rancher Desktop / Podman Desktop**（含已配置的 docker context 与常见 socket 路径）。
   - 如果上述运行时都没有，默认下载并安装官方 **Docker Desktop**（按本机架构自动选择 Intel / Apple Silicon 安装包）。
4. Frigate 官方镜像为多架构 OCI 镜像，含原生 `linux/arm64`，M 系列可原生运行；个别仅提供 `amd64` 的镜像可在支持 Rosetta 的运行时上模拟运行（启动器会按探测到的架构选择，必要时回退）。
5. 若启动失败，可在「终端」进入项目目录运行 `python3 bin/docker_runtime.py`，把完整诊断输出回传排查。

**自提权（不会整体以管理员身份运行）**
只有在需要启动系统服务或安装系统级软件时才请求授权：Windows 走 UAC（`bootstrap_env.ps1`），macOS 走 `osascript` 系统授权框，Linux 走 `sudo`。启动器主进程始终以当前用户运行，避免 `HOME`、Docker socket 与录像/配置文件属主混乱。

**换行符策略（解决 ZIP 解压后 `.sh/.command` 出现 `^M`、或更新时整文件冲突）**
仓库通过 `.gitattributes` 统一：`*.sh`、`*.command`、`*.py`、`*.ps1`、`*.yml`、`*.json`、`*.md` 等使用 LF；Windows 的 `*.cmd` / `*.bat` 保留 CRLF（cmd.exe 兼容）。macOS/Linux 启动时还会对入口脚本做一次 LF 自愈。ZIP 由 GitHub 按 Git 中的换行符打包，正常解压即可直接运行；若从 Windows 拷贝导致 `.command` 带 `^M`，可执行 `sed -i '' 's/\r$//' mac启动控制台.command`（macOS）或 `sed -i 's/\r$//' linux启动控制台.sh`（Linux）。

**为什么更新不会破坏正在运行的启动脚本？**

Windows 的 `.cmd` 与 macOS/Linux 的 `.command/.sh` 在启动时会先把自身复制到系统临时目录（Windows 为 `%TEMP%\exam_launcher_*.cmd`，macOS/Linux 为 `$TMPDIR` 或 `/tmp` 下的临时脚本），再从临时副本执行。这样启动过程中 `git` 自动更新就算改写了仓库里的启动脚本，正在运行的进程也不会读到被改写的批处理/终端脚本；仓库里的新版脚本会在下次启动自动生效。

### 界面操作

1. 双击启动脚本，浏览器打开 `http://127.0.0.1:8899`。
2. **考前自检**：在「考前自检向导」点「开始自检」，查看逐项结果；点「试录 10 秒并回放」确认画面与声音正常；有失败项按建议处理后重试。
3. 顶部四个按钮：**▶ 开始考试 / ■ 停止考试**，以及考试开始后的 **● 开始录制 / ■ 停止录制**；考试中显示大号已录计时和实时告警。
4. 考生进入考区自动分段；点「停止考试」需二次确认，随后等待自动导出完成，整场成品在 `bin/exports/` 与「已保存的录像」。
5. 每次启动控制台都是全新状态：考生段、考务信息、批次与「已保存的录像」列表清空；上一次的导出文件会自动归档到 `bin/data/previous_runs/`，不在本次界面显示。
6. 需要批量对号时，在「考务与批量导出」上传考序表、扫描手动素材、导出本场或整天；进入「人工校对页」可预览视频、修改起止时间、合并/拆分分段、标记缺考/补录；在「自动更新与系统状态」或报告卡片可打开 `/report` 打印/下载/保存完整性报告。

### 验证状态（截至 2026-12-30）

| 平台 | 本次实测结果 |
| :--- | :--- |
| Windows 11（ROG ZEPHYRUS，Docker 29.10.2 / Frigate 0.18.4） | 最新提交下实测 `Windows启动控制台.cmd`：自复制保护生效，源码测速后经 GitHub 直连确认最新版本，Docker 就绪，Frigate 容器启动，控制台 8899 在 6 秒内返回 HTTP 200；`Windows停止控制台.cmd` 停止采集与控制台服务，稍后 Frigate 容器也停止，`launcher.py status` 全停。`py_compile`、`launcher status`、`update.py`、`tools_bootstrap check` 通过；`.cmd` 为 CRLF、`.sh/.command` 为 LF 且带可执行位。历史完整考试「录制 → 停止 → 自动导出 mp4（H.264 + AAC）」链路曾在本机通过 |
| macOS Intel MacBook Air（x86_64，macOS） | 全新克隆后实测 `mac启动控制台.command`：自复制保护生效；源码延迟探测选中 ghproxy.net（1.28s，gh-proxy.com 8.5s 被排后），git fetch 约 2 秒确认最新；FFmpeg/ffprobe 从 npmmirror 下载 24.1 MB 各约 4 秒；MediaMTX 启用 Range 分片并发下载 28.9 MB 用时 29.9 秒（旧版单连接 293 秒）；自动拉起 Docker Desktop，启动本机 Frigate 镜像容器，控制台 8899 返回 HTTP 200；`mac停止控制台.command` 停止控制台与 Frigate 容器，等待 15 秒后 status 全停。x86_64 与 arm64 共用同一个 `.command`；本机为 x86_64，arm64 机未实机复测 |
| Linux（Ubuntu 22.04 x86_64 云主机，容器环境） | 克隆最新源码后 `linux启动控制台.sh` 的检查更新步骤通过（识别最新版本）；`linux停止控制台.sh` 停止成功、status 全停。该云主机是无特权容器（无 systemd、`CapEff=0`、cgroup2 只读），默认 Ubuntu apt 源 503 时已验证中科大镜像可达（17 MB/s）并可安装 `docker.io`，但 `dockerd` 因 iptables `Permission denied` 无法启动，**因此本机无法完成 Frigate 容器启动**；已补充 Ubuntu apt 国内镜像自动回退，完整容器链路需在具备 `CAP_NET_ADMIN` 的普通 Linux 主机/虚拟机复测 |
| macOS Apple Silicon（M5 / macOS 27，用户机 yezi） | **尚未在 Apple Silicon 实机验证**；共享 `.command` 会按 `uname -m` 自动适配 arm64，容器运行时发现/拉起逻辑与 Intel 机一致，建议真机执行 `python3 bin/docker_runtime.py` 诊断确认 |
| Intel MacBook Air / ArchBook（Arch Linux 双系统） | Arch Linux 侧本轮未测试；旧版曾记录 AVFoundation + VideoToolbox / V4L2 + VAAPI 整场录制导出通过，列为**待复测** |

> 说明：本项目为跨平台项目，每次修改后应在 Windows、Linux、macOS 三端分别实机测试；缺少对应真机或受容器权限限制时，本文档会明确标注未验证范围，不以静态检查代替真机结论。

## 目录结构

```
exam_record_frigate_plugin/                （Windows: D:\exam_record_frigate_plugin）
├─ Windows启动控制台.cmd / Windows停止控制台.cmd           Windows 双击入口（CRLF）
├─ linux启动控制台.sh / linux停止控制台.sh              Linux 入口（LF，755）
├─ mac启动控制台.command / mac停止控制台.command    macOS 双击入口（LF，755）
├─ .gitattributes           换行符策略（脚本 LF / .cmd 保留 CRLF）与二进制标记
├─ README.md                 项目说明（GitHub 首页展示）
└─ bin/                       运行必需程序、工具与内部目录
   ├─ launcher.py             跨平台启动主程序（start/stop/status/restart/doctor）
   ├─ log_report.py           日志收集、脱敏与 GitHub Issue 自动上报
   ├─ run_watchdog.py         运行期看门狗（控制台无响应/采集停摆自动上报）
   ├─ docker_runtime.py       容器运行时发现 / 拉起 / 架构探测（Docker/Kiri/OrbStack/Colima）
   ├─ tools_bootstrap.py      ffmpeg / ffprobe / mediamtx / git / python 版本检查与便携补齐
   ├─ progress.py             下载 / 拉取实时进度条、流式校验与多源回退
   ├─ elevate.py              按需提权（Windows UAC / macOS osascript / Linux sudo）
   ├─ preflight.py            考场机离线预检（目录 / 工具 / Docker / 镜像 / 磁盘 / 设备 / exam_zone）
   ├─ update.py               首次关联源码 + 自动更新 + 镜像/工具编排（GitHub→加速→Gitee）
   ├─ smoke_test.py           考试链路自动冒烟（录制→停止→导出→ffprobe 校验）
   ├─ make_offline_bundle.py  离线部署包生成
   ├─ server/app.py           控制台后端（Python 标准库）
   ├─ docker-compose.yml      Frigate 容器（挂载 ./data/config、./recordings）
   ├─ frontend/               自制前端（index.html / review.html，单文件）
   ├─ data/                   运行数据（多数不进 git，首次从 .example 复制）
   │  ├─ config/config.yaml(.example)   Frigate 配置（实际文件不进 git，保留已画的 exam_zone）
   │  ├─ config/mediamtx.yml(.example)  mediamtx 配置（RTSP :18554）
   │  └─ settings.json / 日志 / pid / 考务与批次状态 / 预留 account.json / update.json
   ├─ exports/                导出成品（手动片段在 exports/manual/）
   ├─ recordings/             原始录制（Frigate /media/frigate）
   ├─ docs/                   操作记录、部署、操作卡、验收清单、账号协议
   ├─ skills/                 多设备通用 SKILL
   └─ tools/                  ffmpeg / ffprobe / mediamtx / Windows 便携 python 与 git（不进 git）
```

## 接口速查

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| GET | `/api/overview` | 考试阶段、采集、mediamtx、Frigate、磁盘、导出状态、告警、恢复与更新状态汇总 |
| GET | `/api/cameras` | 枚举摄像头 / 麦克风 |
| POST | `/api/apply` | 保存拍摄设置并同步 Frigate 配置 |
| POST | `/api/exam/start` | 开始考试（`{"force":true}` 可强制开始未过自检的考试） |
| POST | `/api/exam/stop` | 停止考试 → 自动导出整场 → 恢复空闲配置 |
| POST | `/api/exam/resume` / `/api/exam/finish` | 异常中断恢复：继续本场录制 / 结束并整理导出 |
| GET / POST | `/api/selfcheck` / `/api/selfcheck/run` | 读取 / 执行考前自检 |
| POST | `/api/selfcheck/test-record` | 试录 10 秒 RTSP 视频，返回 `url` 供页面回放 |
| GET | `/report` / `/api/report` | 单页可打印完整性报告 / JSON 数据（`/report?download=1` 下载 HTML） |
| POST | `/api/report/export` | 保存只读考试报告 HTML 到导出目录 |
| GET / POST | `/api/update/status` / `/api/update/run` | 读取自动更新状态 / 后台执行检查并更新 |
| GET | `/api/review/media?key=` | 人工校对页视频预览（支持 HTTP Range） |
| POST | `/api/review/merge` / `/api/review/split` | 合并相邻 Frigate 分段 / 按时间点拆分并重新导出 |
| POST | `/api/manual_record/start` | 考试中开始手动录制片段 |
| POST | `/api/manual_record/stop` | 停止手动录制并导出到 `exports/manual/` |
| GET | `/api/manual_record/status` | 手动录制与 Frigate 当前录像状态 |
| POST | `/api/batch` / GET `/api/batch` | 创建 / 查询批量导出任务 |
| GET | `/api/account/status` | 账号功能状态（默认 `enabled:false` 预留） |
| POST | `/api/account/login` | 预留：操作员登录（未启用时返回预留错误） |

## 文档索引

| 文档 | 内容 |
| :--- | :--- |
| [bin/docs/信息员操作卡.md](bin/docs/信息员操作卡.md) | 一页版考场操作卡（开考前 / 上下场 / 考试中 / 结束后 / 故障处理） |
| [bin/docs/正式考试需求与上下场操作要点.md](bin/docs/正式考试需求与上下场操作要点.md) | 正式考试需求清单、验收范围、上下场规范（含等段落定要求）与故障速查 |
| [bin/docs/考场部署与离线安装.md](bin/docs/考场部署与离线安装.md) | 离线部署包、预检、考前检查与常见问题 |
| [bin/docs/稳定性验收清单.md](bin/docs/稳定性验收清单.md) | 自动冒烟、60 分钟连续录制与异常场景验收 |
| [bin/docs/账号与考场信息下发协议.md](bin/docs/账号与考场信息下发协议.md) | 预留账号功能的前后端接口与未来服务端协议 |
| [bin/docs/操作步骤与命令记录.md](bin/docs/操作步骤与命令记录.md) | 全流程安装、踩坑与修复记录 |
| [bin/docs/自动更新与异常恢复.md](bin/docs/自动更新与异常恢复.md) | 自动更新（GitHub→加速→Gitee）、首次关联源码、环境自补齐、考前自检、断点恢复、考试报告与人工校对说明 |
| [bin/skills/frigate-exam-recorder/SKILL.md](bin/skills/frigate-exam-recorder/SKILL.md) | 多设备通用 SKILL（自检、摄像头、启动、导出、排查） |

## 已知限制与后续

- **部分平台尚未实机验证**：Intel MacBook Air（x86_64）已完成启动/停止与下载测速实测；Apple Silicon arm64 与 Arch Linux 侧仍需真机复测（共享 `.command` 会按架构自动选择）。USB 摄像头（AVFoundation）、VideoToolbox 硬编与 Gatekeeper 流程仍建议在目标机确认。
- **无特权容器不能嵌套 Docker**：Linux 普通主机/虚拟机可按脚本自动安装并启动 Docker Engine；若本身运行在无 `CAP_NET_ADMIN`、cgroup 只读、无 systemd 的容器里，`dockerd` 无法创建网络/容器，需要改用有权限的虚拟机或宿主机。
- **多摄像头同时接入未做**：当前支持多摄像头枚举后选一个，切换会重启采集；原始需求只要求可枚举选择。
- **自动识别考生 = 画面内有人分段**：基于 Frigate `person + exam_zone` 自动分段，不包含人脸/身份识别；身份对号靠考序表与人工校对页。
- **账号与考场信息下发为预留占位**：`ACCOUNT_FEATURE_ENABLED = False`，未接真实服务端；协议见 `bin/docs/账号与考场信息下发协议.md`。
- **硬件编码差异**：Linux 优先 VAAPI，macOS 用 VideoToolbox，Windows 在 WSL2 下用 libx264 veryfast。
- **`exam_zone` 默认整幅画面**：考前需在 Frigate 界面按实际考场画框；画好后重写配置、改分辨率都会自动保留坐标，预检脚本会提示是否仍为默认值。
- **`bin/tools/` 与 Frigate 镜像不随 git 分发**：首次启动联网补齐便携工具；离线机通过 `bin/make_offline_bundle.py --with-image` 生成部署包，目标机 `docker load` 后即可运行。
- **首次关联与更新依赖网络**：ZIP 解压版首次关联源码需要能访问 GitHub（或加速代理 / Gitee）；若所有源码源均不可达，会保留当前压缩包版本继续启动，不影响本机已具备的容器与录像功能。
- **本地改动的更新策略**：自动更新只暂存已跟踪文件的真实改动（未跟踪的 `bin/tools`、`bin/data`、录像、导出不受影响），改动会先导出 patch 到 `bin/data/backup/local-changes-<时间戳>.patch` 再 `git stash`；更新后恢复冲突时以远程版本为准，原改动保留在 `git stash` 与备份 patch 中，可手动找回。
