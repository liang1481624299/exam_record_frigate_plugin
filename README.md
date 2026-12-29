<div align="center">

# 音乐学院考试录像系统 · Exam Record Frigate Plugin

**面向音乐学院考试的无人值守录像与自动分段导出系统 —— 摄像头采集、Frigate 检测录制、四按钮控制台、按考序表自动命名导出，全平台启动。**

![Frigate](https://img.shields.io/badge/Frigate-0.18-2496ED?logo=docker&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![FFmpeg](https://img.shields.io/badge/FFmpeg-libx264%20%2F%20VAAPI%20%2F%20VideoToolbox-007808?logo=ffmpeg&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Windows%20%C2%B7%20macOS%20%C2%B7%20Linux-lightgrey)
![Runtime](https://img.shields.io/badge/Runtime-Offline-success)
![Status](https://img.shields.io/badge/Status-Active-green)

[简介](#简介) · [功能](#功能) · [架构](#技术架构) · [快速开始](#快速开始) · [目录结构](#目录结构) · [接口速查](#接口速查) · [文档索引](#文档索引) · [已知限制](#已知限制与后续)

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
| **状态监听** | 顶部状态区实时显示考试阶段（未开始 / 准备中 / 考试进行中 / 已停止保存中）与 Frigate 实际录像状态（正在录制 / 已停止） |
| **自动分段** | 考生进入 `exam_zone` 画面出现 person → 开始该考生段，离开 → 结束；间隔 ≤8 秒自动并段，当前在台标「进行中」 |
| **摄像头与音频** | 自动枚举多摄像头/麦克风可选；H.264 High + yuv420p；AAC 128 kbps 48 kHz；考试中锁定拍摄设置 |
| **整场导出** | 停止考试自动等待尾段落盘 → 调 Frigate 导出整场 → 复制到 `exports/`；导出期间自动维持 3 天连续保留并恢复空闲配置 |
| **批量导出与命名** | 上传考序表 CSV → 按考生段逐段导出，自动命名 `考场_YYYYMMDD_场次_序号_班级_学号_姓名_HHMMSS.mp4`，对不上号落 `待定_序号_日期_时间.mp4` |
| **人工校对与打包** | `exports/manifest.csv` 记录 source / 起止时间 / 时长 / 文件名 / 对号状态 / 音轨；`/review` 页面直接改信息并同步改名；一键打包 ZIP |
| **容错** | 单线程导出队列、进度与失败重试、服务重启后未完成批次续跑、等待尾段保护、考试配置与 `exam_zone` 跨重启保留 |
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
                     exports/（导出成品） · recordings/（原始录制） · data/（配置与状态）
```

## 快速开始

### 环境要求

| 依赖 | 版本 / 说明 |
| :--- | :--- |
| Docker | Windows 用 Docker Desktop（WSL2 后端）；macOS 可用 Docker Desktop 或 Kiri；Linux 用 docker |
| Frigate 镜像 | `docker.cnb.cool/frigate-cn/frigate:stable`（离线机需提前 `docker load`） |
| 工具 | `bin/tools/` 放当前平台的 `ffmpeg` / `ffprobe` / `mediamtx`；Windows 额外放便携 `python/`（被 gitignore，需按机器放置） |
| 浏览器 | 任意现代浏览器，访问 `http://127.0.0.1:8899` |

### 启动与停止

| 系统 | 启动 | 停止 | 命令行 |
| :--- | :--- | :--- | :--- |
| Windows | 双击 `启动控制台.cmd` | `停止控制台.cmd` | `bin\tools\python\python.exe bin\launcher.py start` |
| Linux | `./启动控制台.sh` | `./停止控制台.sh` | `python3 bin/launcher.py start` |
| macOS | 双击 `启动控制台.command` | `停止控制台.command` | `python3 bin/launcher.py start` |

常用命令：

```bash
python bin/launcher.py start          # 启动 Frigate 容器 + 控制台并打开浏览器
python bin/launcher.py status         # 查看 Frigate / 控制台 / 采集状态
python bin/launcher.py stop --all     # 停止采集、控制台与 Frigate 容器
python bin/launcher.py doctor         # 考场机离线预检
python bin/smoke_test.py --seconds 12 # 自动冒烟：开始考试→录制→停止→自动导出→校验
python bin/make_offline_bundle.py --with-image  # 生成离线部署包
```

### 界面操作

1. 双击启动脚本，浏览器打开 `http://127.0.0.1:8899`。
2. 顶部四个按钮：**▶ 开始考试 / ■ 停止考试**，以及考试开始后的 **● 开始录制 / ■ 停止录制**。
3. 考试中整场连续录制，右侧「考生段」自动列出每位考生上下台时间与时长。
4. 点「停止考试」后等待自动导出完成，成品出现在 `exports/` 与「已保存的录像」。
5. 需要批量对号时，在「考务与批量导出」上传考序表、扫描手动素材、导出本场或整天，并可进入人工校对页或打包 ZIP。

### 已验证平台

| 平台 | 验证结果 |
| :--- | :--- |
| Windows 11（ROG） | Docker Desktop + Frigate 0.18.4；USB2.0 FHD UVC WebCam 1920×1080@30 MJPEG + 麦克风；开始考试 → 录制 → 停止 → 自动导出 mp4（H.264 + AAC）通过 |
| ArchBook（Arch Linux + KDE） | V4L2 + VAAPI 硬编 + RTSP；整场录制与导出通过 |
| Intel MacBook Air | AVFoundation + VideoToolbox；完整链路通过 |
| Apple Silicon MacBook Air（macOS 27 + Kiri） | arm64 工具链 + Kiri Docker + 镜像导入；完整链路通过 |

## 目录结构

```
exam_record_frigate_plugin/                （Windows: D:\exam_record_frigate_plugin）
├─ 启动控制台.cmd / 停止控制台.cmd           Windows 双击入口
├─ 启动控制台.sh / 停止控制台.sh              Linux 入口
├─ 启动控制台.command / 停止控制台.command    macOS 双击入口
├─ frontend/                  自制前端（index.html / review.html，单文件）
├─ bin/                       运行必需程序与工具
│  ├─ launcher.py             跨平台启动主程序（start/stop/status/restart/doctor）
│  ├─ preflight.py            考场机离线预检（目录 / 工具 / Docker / 镜像 / 磁盘 / 设备 / exam_zone）
│  ├─ smoke_test.py           考试链路自动冒烟（录制→停止→导出→ffprobe 校验）
│  ├─ make_offline_bundle.py  离线部署包生成
│  ├─ server/app.py           控制台后端（Python 标准库）
│  ├─ docker-compose.yml      Frigate 容器（挂载 ../data/config、../recordings）
│  └─ tools/                  ffmpeg / ffprobe / mediamtx / Windows 便携 python（不进 git）
├─ data/                      运行数据
│  ├─ config/config.yaml      Frigate 配置（由后端生成并保留已画的 exam_zone）
│  ├─ config/mediamtx.yml     mediamtx 配置（RTSP :18554）
│  └─ settings.json / 日志 / pid / 考务与批次状态 / 预留 account.json
├─ exports/                   导出成品（手动片段在 exports/manual/）
├─ recordings/                原始录制（Frigate /media/frigate）
├─ docs/                      操作记录、部署、操作卡、验收清单、账号协议
├─ skills/                    多设备通用 SKILL
└─ README.md
```

## 接口速查

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| GET | `/api/overview` | 考试阶段、采集、mediamtx、Frigate、磁盘、导出状态汇总 |
| GET | `/api/cameras` | 枚举摄像头 / 麦克风 |
| POST | `/api/apply` | 保存拍摄设置并同步 Frigate 配置 |
| POST | `/api/exam/start` | 开始考试（考试模式配置 → 启动采集 → 等画面就绪） |
| POST | `/api/exam/stop` | 停止考试 → 自动导出整场 → 恢复空闲配置 |
| POST | `/api/manual_record/start` | 考试中开始手动录制片段 |
| POST | `/api/manual_record/stop` | 停止手动录制并导出到 `exports/manual/` |
| GET | `/api/manual_record/status` | 手动录制与 Frigate 当前录像状态 |
| POST | `/api/batch` / GET `/api/batch` | 创建 / 查询批量导出任务 |
| GET | `/api/account/status` | 账号功能状态（默认 `enabled:false` 预留） |
| POST | `/api/account/login` | 预留：操作员登录（未启用时返回预留错误） |

## 文档索引

| 文档 | 内容 |
| :--- | :--- |
| [docs/信息员操作卡.md](docs/信息员操作卡.md) | 一页版考场操作卡（开考前 / 考试中 / 结束后 / 故障处理） |
| [docs/考场部署与离线安装.md](docs/考场部署与离线安装.md) | 离线部署包、预检、考前检查与常见问题 |
| [docs/稳定性验收清单.md](docs/稳定性验收清单.md) | 自动冒烟、60 分钟连续录制与异常场景验收 |
| [docs/账号与考场信息下发协议.md](docs/账号与考场信息下发协议.md) | 预留账号功能的前后端接口与未来服务端协议 |
| [docs/操作步骤与命令记录.md](docs/操作步骤与命令记录.md) | 全流程安装、踩坑与修复记录 |
| [skills/frigate-exam-recorder/SKILL.md](skills/frigate-exam-recorder/SKILL.md) | 多设备通用 SKILL（自检、摄像头、启动、导出、排查） |

## 已知限制与后续

- **多摄像头同时接入未做**：当前支持多摄像头枚举后选一个，切换会重启采集；原始需求只要求可枚举选择。
- **自动识别考生 = 画面内有人分段**：基于 Frigate `person + exam_zone` 自动分段，不包含人脸/身份识别；身份对号靠考序表与人工校对页。
- **账号与考场信息下发为预留占位**：`ACCOUNT_FEATURE_ENABLED = False`，未接真实服务端；协议见 `docs/账号与考场信息下发协议.md`。
- **硬件编码差异**：Linux 优先 VAAPI，macOS 用 VideoToolbox，Windows 在 WSL2 下用 libx264 veryfast。
- **`exam_zone` 默认整幅画面**：考前需在 Frigate 界面按实际考场画框；画好后重写配置、改分辨率都会自动保留坐标，预检脚本会提示是否仍为默认值。
- **`bin/tools/` 与 Frigate 镜像不随 git 分发**：离线机通过 `bin/make_offline_bundle.py --with-image` 生成部署包，目标机 `docker load` 后即可运行。