# frigate_test_plugin — 音乐学院考试录像系统（Windows / Linux / macOS 通用启动 + Frigate）

> 位置：Windows 在 `D:\frigate_test_plugin`，ArchBook（Arch Linux）在 `/home/shiroko/桌面/frigate_test_plugin`
> 当前状态：**Windows 与 ArchBook（Linux）均已跑通**：摄像头 → 宿主机 ffmpeg 采集（含音频）→ RTSP(mediamtx) → Frigate 检测/录制 → 自定义控制台（网页按钮）→ 导出。
> 启动入口已统一为跨平台主程序 `launcher.py`：Windows 双击 `.cmd`，Linux 用 `.sh`，macOS 用 `.command`，三者都只是调用同一个 `launcher.py`。
> 账号：`admin` / `admin12345678`（Frigate 与自制控制台共用这一套口径的账号，控制台本身免登录，只监听 127.0.0.1）。
> 说明：多设备通用 SKILL 已写好：`skills/frigate-exam-recorder/SKILL.md`（同时装在 ArchBook 用户技能目录）。

---

## 0. 需求（产品目标与验收口径）

### 0.1 场景与分工

- 场景：音乐学院**考试无人值守录像**，作为考试唯一证据。每考场 1 台 Windows 笔记本 + 1 个 USB 摄像头，**离线环境独立运行**（指运行期无外网，不是断网部署）。
- 分工：
  - **技术侧（我）**：解决所有技术问题，把系统做稳、做简单，写清安装与操作步骤，统一安装。
  - **信息员（操作侧）**：电脑先自己拿着，现在不用配合、不用安装；研发稳定后统一叫过来装，考前培训一次即可；只需会操作（选摄像头、开始考试、停止考试、导出目录），操作尽可能简单。
- 技术路线：**Windows + WSL2 + Docker Desktop + Frigate 当主程序**，全部放 `D:\frigate_test_plugin`；不源码安装、不装 WSL 发行版 Linux、不动 Mac。
- 统一账号：`admin` / `admin12345678`。

### 0.2 功能需求

1. **极简前端（Apple HIG 风格，鼠标点几下就能用）**：
   - 主按钮只有两个：**「开始考试」「停止考试」**，外加选摄像头、导出目录这类简单设置。
   - 开始考试后**整场连续录制**直到点停止考试，中途不需要手动开关；中间内容**自动分段**。
2. **按考生自动分段**：
   - 一个考生上台（进入 `exam_zone` 画面出现人）→ 自动开始录该考生这一段；
   - 走下台 → 自动结束这一段（自动停止录这一段）并保存；
   - 各段独立保存，整场考试完整保留。
3. **摄像头**：插入即可自动识别、自动枚举并用，转成 Frigate 能用的格式；多摄像头可枚举选择。
4. **拍摄参数可调**：摄像头、分辨率、帧率（尽可能跑满相机分辨率与帧率）、录像码率（2–30 Mbps，默认 8）、录音开关 / 麦克风、导出路径。
5. **音视频**：录摄像头音轨（AAC）；H.264 编码。`exam_zone` 考前在 Frigate 里画一次框。
6. **导出与命名（后续）**：批量导出（整场 / 整天、进度、失败重试、断点续跑、ZIP）；按考序表命名 `考场_日期_场次_序号_班级_学号_姓名_时间`，对不上号落 `待定_xxx`；`manifest.csv` 含 `source`(frigate/manual)、原事件 id、起止时间、时长、文件名、对号状态、是否有音轨；兼容**手动录制**素材；人工校对页。
7. **保留策略**：事件前后各 10 秒，保留 3 天。
8. **多设备 SKILL.md**：验收后再写，适用于全部 agent 的多设备通用版（含插入摄像头自动识别、枚举多摄像头可选）。

### 0.3 当前进度

- ✅ 第一版已跑通：枚举摄像头 / 采集（含音轨）→ mediamtx → Frigate → 录制 → 导出。
- ✅ 前端已改为「开始考试 / 停止考试」两按钮 + 整场连续录制 + 按考生自动分段（2026-12-29，ArchBook 实测：开始考试→考试中锁定拍摄设置→停止考试→自动导出整场 mp4，时长与场次一致）。
  - 开始考试：切到考试模式（Frigate `continuous.days: 3` 整场连续保留）→ 启动采集 → 重启等待画面就绪 → 记开始时间（ArchBook 约 20–25 秒；MacBook Air 实机约 70 秒，超时上限已放宽到 120 秒）。
  - 考试中：整场每一秒都录；右侧「考生段」按 `exam_zone` 里出现的 person 自动列段（进入开始、离开结束，断开 ≤8 秒合并为同一段；进行中标“进行中”）。
  - 停止考试：记结束时间 → 等 12 秒让尾段 10 秒录像落盘 → Frigate 导出整场为一个 mp4 → 自动复制到导出文件夹（`整场考试_YYYYMMDD-HHMMSS_*.mp4`）→ 恢复空闲配置（连续录制不保留，人物事件前后 10 秒仍留 3 天）。
- ✅ **批量导出 / 考务 / 人工校对（第 2 步）已完成**（2026-12-29，ArchBook 实测）：
  - 「考务与批量导出」卡片：填考场/场次；上传考序表 CSV（乱码自动尝试 utf-8/gb18030/gbk，表头列名支持多种别名，提供模板下载）；选手动录制文件夹并扫描（按文件修改时间自动排序、ffprobe 探测时长与有无音轨）。
  - 「导出本场考生录像」或选日期「导出整天」：把考生段逐段从 Frigate 导出并复制到导出目录，同时可并入手动素材；单线程队列，进度/状态每条可见，支持**失败重试**；服务重启后未完成批次自动续跑；等待尾段保护（末段结束 13 秒内先缓冲）。
  - 命名：能对上考序表 → `考场_YYYYMMDD_场次_序号_班级_学号_姓名_HHMMSS.mp4`；对不上 → `待定_序号_日期_时间.mp4`（保留手动素材原扩展名）。
  - `exports/manifest.csv`（utf-8-sig）：批次 / source / 原事件id / 起止时间 / 时长 / 文件名 / 对号状态 / 是否有音轨 / 序号 / 班级 / 学号 / 姓名 / 考场 / 日期 / 场次。
  - 「打包 ZIP」：导出目录生成 `批次名.zip`（全部已导出文件 + manifest.csv）；「人工校对页」（`/review`）：表格内直接改序号/班级/学号/姓名，保存后即改名实际文件并同步 manifest。
  - 实测：Frigate 段导出 10.1s（含音轨）；手动素材 3 条按考序表 2 条已对号 + 1 条待定；人工校对后文件改名、manifest 同步；ZIP 含 3 个 mp4 + manifest；整天模式创建正常。
- ✅ **多设备通用 SKILL.md 已写**：`skills/frigate-exam-recorder/SKILL.md`（同时装到 ArchBook 用户技能目录 `/home/shiroko/Doubao/skills/frigate-exam-recorder/SKILL.md`），含系统自检、三平台摄像头枚举与接入、启动、考试、批量导出、校对、API 速查与故障排查。
- ✅ **Windows 同步 + 冒烟实测**：ROG `D:\frigate_test_plugin` 已放入完整工程（源码 + README/docs/skills + `tools/` 的 ffmpeg.exe/ffprobe.exe/mediamtx.exe/便携 python）。实测：便携 Python 直接起 `server/app.py`，`/`、`/api/overview`、`/api/cameras` 均 200，枚举到 `USB2.0 FHD UVC WebCam`（1920×1080@30 MJPEG）+ 3 个麦克风；ffmpeg dshow 实测采集 1080p30 + 麦克风 3 秒 → h264 1920×1080 ~29.6fps 11.5Mbps + aac 128k。**缺 Docker Desktop**：装好 Docker 并拉 Frigate 镜像后即可 `启动控制台.cmd` 跑完整链路。
- ✅ **macOS 实机已验证（MacBook Air / macOS 14.8.9 / Docker Desktop 4.103.0，2026-12-29）**：自带 Python 3.9 + LibreSSL 不支持 TLS 1.3 时自动改用系统 `curl` 调 Frigate 8971；内置 FaceTime 摄像头自动过滤“屏幕捕获”伪设备并只给 1280×720 / 640×480 档；AVFoundation 采集加 `-pix_fmt nv12` 并改用 VideoToolbox 硬件编码降低 CPU；mediamtx 读写超时放宽到 30 秒。实测完整两按钮链路：开始考试（约 71 秒画面就绪）→ 录 30 秒 → 停止考试 → 自动导出 `整场考试_20261229-204301_exam_...mp4`（31.02 秒、h264 1280×720 + aac 48k 立体声、28.4MB），导出后自动恢复空闲配置。
- ✅ **macOS ARM64（Apple Silicon）实机已验证（MacBook Air / macOS 27.2.1 / Kiri，2026-12-29）**：`launcher.py` 与 `server/app.py` 的 `ensure_docker_path()` 增加 `~/.kiri/bin`（Kiri 的 Docker CLI）；`tools/` 换为 arm64 的 ffmpeg 7.1 / ffprobe 6.0 / mediamtx 1.23.0；Frigate 使用 `docker.cnb.cool/frigate-cn/frigate:stable`（arm64，0.18.4），导入 Kiri 后 OpenVINO 检测、VideoToolbox 硬编、TLS 1.3 curl fallback 均正常。实测：开始考试约 18 秒就绪 → 录 26 秒 → 停止后约 25 秒导出 `整场考试_20261229-215717_exam_...mp4`（h264 1280×720、27.93 秒、18.7MB），导出后自动恢复空闲并重新在线。
- **待做**：Windows 装 Docker 后端到端实测。

---

## 1. 架构（为什么不是 Frigate 直接读 USB 摄像头）

Docker Desktop 跑在 WSL2 的 Linux 虚拟机里，**看不到 Windows 宿主机的 USB 摄像头**（usbipd 未安装，也不打算装）。
所以采集放在 Windows 宿主机，Frigate 只当“网络摄像头”来拉流：

```
USB 摄像头 + 麦克风
   │  DirectShow (dshow, Windows)
   ▼
ffmpeg.exe（宿主机，libx264 实时编码 + AAC 音频）
   │  RTSP push (tcp)
   ▼
mediamtx.exe（宿主机 RTSP 中转，127.0.0.1:18554，支持多路读取）
   │  rtsp://host.docker.internal:18554/exam
   ▼
Frigate 容器（docker, 127.0.0.1:8971）── 人形检测(OpenVINO CPU) / exam_zone 有人才留档 / 10s 分段录像（带音轨）
   ▲
   │  HTTP API（登录拿 Cookie）
自研控制台：server/app.py (Python 3.13 便携版, 127.0.0.1:8899) + app/index.html（Apple HIG 风格按钮界面）
   │
   ▼
导出文件 → D:\frigate_test_plugin\exports（路径可在界面上改）
```

## 2. 一键使用（给使用者）

**启动入口（按系统选，实际都执行同一个 `bin/launcher.py`）**

| 系统 | 启动 | 停止 | 或命令行 |
|---|---|---|---|
| Windows | 双击 `启动控制台.cmd` | `停止控制台.cmd` | `python bin\launcher.py start` / `stop` |
| Linux（ArchBook） | 运行 `./启动控制台.sh` | `./停止控制台.sh` | `python3 bin/launcher.py start` / `stop` |
| macOS | 双击 `启动控制台.command` | `停止控制台.command` | `python3 bin/launcher.py start` / `stop` |

`bin/launcher.py` 做的事：
   - 检查 Docker 可用、自动从本机已有镜像里选 Frigate 镜像（`FRIGATE_IMAGE` 可覆盖），`docker compose up -d` 起 Frigate 容器
   - 启动控制台服务（Windows 用 `bin\tools\python\pythonw.exe`，Linux/macOS 用系统 `python3`）
   - 等 `http://127.0.0.1:8899` 就绪后自动打开浏览器
   - 其他子命令：`bin/launcher.py status` 看摘要、`bin/launcher.py restart` 重启；加 `--capture` 可在启动时直接开始采集
   - 环境变量 `FRIGATE_NO_BROWSER=1` 可不自动开浏览器

1. 启动后：
2. 界面操作（对应 2026-12-29 新版前端）：
   - 顶部主按钮为 **`▶ 开始考试`**、**`■ 停止考试`**，下方手动录制按钮为 **`● 开始录制`**、**`■ 停止录制`**；顶部状态行显示 未开始 / 准备中 / 考试进行中（开始时间·已录时长·第几位考生在台上）/ 已停止保存中 / 上一场总结，以及监听的 Frigate 录像状态（正在录制 / 已停止）。
   - **考生段**：考试中自动列出每位考生（第 1 位、第 2 位…）的上下台时间与时长，当前正在台上的标「进行中」；无需任何手动操作。
   - **手动录制**：考试进行中点击「开始录制」截取当前 Frigate 录像的一段，点击「停止录制」后自动导出到 `导出目录/manual/`。
   - **摄像头与导出**：摄像头下拉（自动枚举，插拔自动刷新）+ 重新识别；导出文件夹路径保存 / 打开导出文件夹。
   - **拍摄设置**（折叠）：分辨率 / 帧率 / 码率滑块（2–30 Mbps）/ 录音开关 / 麦克风 → `应用拍摄设置`；考试进行中这些会被锁定，避免考试中重启采集。
   - **已保存的录像**：显示导出文件夹里的文件列表（整场考试导出手动片段会自动出现）。
   - 顶部状态胶囊：Frigate / 采集 / 存储（剩余空间）；实时画面每 1.2 秒从 Frigate 取 `latest.jpg` 快照。
3. 停止：运行对应系统的「停止控制台」脚本（只停采集与控制台，Frigate 容器保留；要停容器：`python bin/launcher.py stop --all`）

## 3. 目录结构

```
exam_record_frigate_plugin/                 （Windows: D:\exam_record_frigate_plugin）
├─ 启动控制台.cmd / 停止控制台.cmd          Windows 双击入口
├─ 启动控制台.sh / 停止控制台.sh             Linux 入口
├─ 启动控制台.command / 停止控制台.command   macOS 双击入口
├─ frontend/                   自制前端（index.html / review.html，单文件，Apple HIG 风格）
├─ bin/                        运行必需的程序与工具
│  ├─ launcher.py              跨平台启动主程序（start/stop/status/restart，Windows/Linux/macOS 共用）
│  ├─ server/app.py            自制后端（纯 Python 标准库：按平台枚举摄像头/音频、管采集、调 Frigate API、代理截图、导出搬运）
│  ├─ docker-compose.yml       Frigate 容器（镜像取 ${FRIGATE_IMAGE:-默认镜像}；挂载 ../data/config、../recordings）
│  └─ tools/                   ffmpeg/ffprobe/mediamtx（各平台同名文件：Windows 为 .exe，Linux 无后缀）、Windows 便携 python\
├─ data/                       运行数据
│  ├─ config/config.yaml       Frigate 配置（由后端按分辨率自动重写，改完 docker cp 进容器并重启）
│  ├─ config/mediamtx.yml      mediamtx 配置（只开 RTSP :18554）
│  └─ settings.json / 日志 / pid / 考务与批次状态 / 预留账号数据（account.json）
├─ exports/                    导出成品目录（界面可改；手动片段在 exports/manual/）
├─ recordings/                 录制原始文件（Frigate /media/frigate：recordings/ clips/ exports/）
├─ docs/操作步骤与命令记录.md   所有操作步骤、命令、踩坑与修复记录
├─ skills/                     多设备通用 SKILL.md
└─ README.md
```

**预留功能（默认不启用）**：账号与考场信息下发。`bin/server/app.py` 中 `ACCOUNT_FEATURE_ENABLED = False`，已预留 `/api/account/status`、`/api/account/login`、`/api/account/logout`、`/api/account/exam-info` 接口和前端「账号与考场信息（预留）」卡片；后续接入服务端下发操作员账号、考场信息与人员名单后把开关打开即可。

**跨平台差异（已写进 `bin/server/app.py`）**

| 项 | Windows | Linux | macOS |
|---|---|---|---|
| 摄像头上游 | DirectShow（`dshow`） | V4L2（`/dev/videoN`，用 `v4l2-ctl` 枚举格式） | AVFoundation（`avfoundation`，用 `ffmpeg -list_devices` 枚举） |
| 音频源 | dshow 同设备带音轨 | `tcp://127.0.0.1:8098`（USB 音频桥）/ `alsa:...` / PulseAudio | avfoundation 同设备 |
| 编码 | libx264 veryfast | 优先 Intel VAAPI 硬编（`/dev/dri/renderD128` + `h264_vaapi`），不可用时回退 libx264 | libx264 |
| 启动脚本 | `.cmd` | `.sh` | `.command` |

## 4. 考核/业务口径（已固化在配置里）

| 项 | 当前实现 |
|---|---|
| 分辨率/帧率 | 取摄像头枚举出的格式；默认选最高分辨率+最高帧率（内置摄像头最高 1280×720@30；枚举到 1080p 的摄像头会自动出现 1920×1080@30） |
| 编码 | H.264 High / yuv420p / `-preset veryfast -tune zerolatency`，码率 = 界面滑块（默认 8 Mbps，2–30 可调） |
| 音频 | 摄像头/麦克风音轨，AAC 128 kbps 48 kHz 立体声，随同一路 RTSP 进 Frigate 并写入录像 mp4 |
| 录制触发 | 考试进行中：`record.continuous.days: 3` 整场连续保留（无漏秒）；空闲时 `continuous.days: 0`，仅人物事件按 `review.alerts`（person + `exam_zone`）前后各 10 秒、保留 3 天 |
| 分段 | ① Frigate 原生录像仍按 10 秒一段存放；② 考试会话的「考生段」由 `/api/events?labels=person`（zone=exam_zone）起止时间合并得到（间隔 ≤8 秒并段）；③ 整场导出为一个 mp4 落导出目录，考生段列表保留 3 天 |
| 导出 | 停止考试时自动调 Frigate `POST /api/export/exam/start/{start}/end/{end}` 导出整场（先等尾段 10 秒落盘再提交，避免缺结尾）→ 导出完成后自动复制到导出路径并恢复空闲配置 |

## 5. 已验证的项目（实测）

**Windows（里头包特）**
- `GET /api/cameras`：枚举出 `Integrated Camera`（yuyv422 1280×720@30 等 9 档）、`DEMO1 `（mjpeg 1920×1080@30、1280×720@30）、2 个麦克风
- `/api/apply` 保存参数 → 采集进程启动 → Frigate 重启后 `camera_fps > 0`
- 录像片段实测：`h264 1280×720 ~7.9 Mbps` + `aac ~130 kbps`，10 秒约 9.7 MB
- 截图代理：`/api/snapshot` 返回 1280×720 JPEG
- 导出：中文文件名 `测试导出` 成功，60 秒导出约 57 MB，自动落到 `exports\`

**ArchBook（Intel MacBook Air，Arch Linux + KDE Plasma，2026-12-29）**
- 硬件：本机 /dev/video2 = DEMO1（USB2，MJPEG 1920×1080@30 在 Linux V4L2 下可用），/dev/video0 = FaceTime HD
- 采集：ffmpeg V4L2 mjpeg 1920×1080@30 + tcp://127.0.0.1:8098 音频（libusb 音频桥，raw s16le 32k 立体声）→ VAAPI `h264_vaapi` 8 Mbps + AAC 128k → RTSP
- 实测载荷：1080p30 约 8 Mbps，Frigate 缓存 10 秒片段约 9 MB；`/api/overview` camera_fps 3.0（检测流）、detection_fps 11.2
- 资源占用：采集 ffmpeg VAAPI 约 38% 单核 + Frigate 容器约 63% + 检测 ffmpeg 约 53% 单核（4 线程机器总负载约 1.5 核）
- 音视频实测：ffprobe 输出 `h264,1920,1080,30/1,7815306` + `aac,128878`
- 截图代理 `/api/snapshot` 200 返回约 43 KB JPEG；Frigate 账号 admin / admin12345678 已改好

## 6. 已知限制 / 待你确认或后续再做

1. **分辨率上限受硬件限制**：内置 Integrated Camera 仅 yuyv422 1280×720@30（USB2 下无 MJPEG 档，带宽受限），已是它跑满的状态；外接 `DEMO1` 虽然枚举到 1920×1080@30 MJPEG，但 ffmpeg dshow 打开时报 `Could not RenderStream to connect pins`（设备偶发从设备列表消失），**目前无法采集**，需要换摄像头或查它的驱动/是否被其它程序占用。换可用的 1080p 摄像头后，界面里会自动出现 1920×1080@30 选项并按其上码率。
2. **硬件编码**：Windows 的 WSL2 里没有 `/dev/dri`，采集只能用 libx264 veryfast；ArchBook（Linux）有 Intel VAAPI，采集自动走 `h264_vaapi` 硬编（CPU 从 ~1.7 核降到 ~0.4 核）。Frigate 容器内检测仍为 CPU（openvino）。
3. **支持系统**：Windows（DirectShow，冒烟实测，待 Docker 端到端）、Linux（V4L2 + VAAPI/alsa/pulse，已在 ArchBook 实测）、macOS（AVFoundation + VideoToolbox，已在 Intel MacBook Air 与 Apple Silicon MacBook Air（macOS 27 + Kiri）实机端到端验证）。
4. 已完成（第 2/3 步）：按考序表命名的**批量导出**（整场/整天、ZIP、断点续跑、`manifest.csv`、`source=frigate/manual`）、**手动录制素材兼容**与人工校对页、多设备通用 SKILL.md（`skills/frigate-exam-recorder/SKILL.md`）。
   - 仍未做：多摄像头**同时**接入（当前是“枚举多选一”，切换即重启采集）
5. `config/config.yaml` 里 `exam_zone` 目前是整幅画面，考前记得在 Frigate 界面画框。注意：控制台在“检测分辨率变化”时会重写 config.yaml，zone 会被重置为整幅，改分辨率后需重画（后续可改成保留 zone）。
6. 临时插拔摄像头：后台每 12 秒检查一次设备列表，界面每 6 秒刷新下拉选项。DEMO1 这类“接触不良”的设备会在列表里进进出出。
7. mediamtx 会在工作目录生成自签证书 `auto.crt` / `auto.key`（仅本机 RTSP 用，不影响其它功能）。