---
name: frigate-exam-recorder
description: 音乐学院考试录像系统的跨设备部署与操作技能（Frigate 当主程序 + frigate_test_plugin 极简控制台）。当用户要在 Windows / Linux / macOS 上安装或启动考试录像系统、枚举并接入摄像头、把摄像头转成 Frigate 可用的 RTSP 流、开始/停止整场考试录制、按考序表批量导出考生录像、人工校对或排查故障时使用。适用于全部 agent 与多设备。
---

# Frigate 考试录像系统（frigate_test_plugin）

**定位**：Frigate 是主程序（检测、录像、导出）；`frigate_test_plugin` 是极简考试控制台 + 自动化脚本。考场操作只有「开始考试 / 停止考试」两个主按钮，其余交给系统和考务流程。

## 0. 先记住这几条

- **Frigate 不直接读 USB 摄像头**：宿主机 ffmpeg 采集（视频+音轨）→ 推 RTSP 到 mediamtx `127.0.0.1:18554` → Frigate 容器以 `rtsp://host.docker.internal:18554/exam` 拉流。跨平台通用。
- **不要为了图省事对 Docker 里的 Frigate 挂 `/dev/video*`**：Windows/macOS 的 Docker 看不到宿主机 USB 摄像头。
- **考试进行中不要改拍摄参数/重启采集**（后端会拒绝），避免中断唯一证据。
- **所有操作、命令、踩坑都追加到项目 `docs/操作步骤与命令记录.md`**；需求与进度在 `README.md` 第 0 节。
- **项目位置**：Windows `D:\frigate_test_plugin`（不要放 C 盘）；ArchBook/Linux `~/桌面/frigate_test_plugin`；macOS 放用户目录或应用程序旁均可，保持整个文件夹可写。
- 平台分支（`server/app.py`、`launcher.py` 已内置）：
  - Windows：DirectShow `dshow` + 视频编码默认 `auto`（NVENC / QSV / AMF 硬件优先，启动失败自动回退 `libx264`；可手动降级软件编码）+ 便携 `tools\python\pythonw.exe` + `Windows启动控制台.cmd`
  - Linux：V4L2 `/dev/videoN` + `v4l2-ctl`；音频优先 `tcp://127.0.0.1:8098` / `alsa:...` / PulseAudio；编码优先 VAAPI / NVENC / QSV（`h264_vaapi` 用 `/dev/dri/renderD128`），失败自动回退 `libx264`；入口 `linux启动控制台.sh`
  - macOS：AVFoundation `avfoundation`（`ffmpeg -list_devices` 枚举）+ 编码优先 VideoToolbox，失败回退 `libx264`；入口 `mac启动控制台.command`（**代码分支已写，尚未在真实 macOS 上实机验证，首次部署按 §2 逐项确认**）
- **每次启动控制台都从全新状态开始**：自动清空考生段、考务信息、批次与已保存录像列表；旧导出会归档到 `bin/data/previous_runs/`，不会出现在本次界面。
- **快速上下场**：考生段只合并时间重叠的重复事件，不再把相邻有间隔的事件自动并成同一段。

## 1. 系统自检（先做，再动任何东西）

每次在新设备/新系统上操作前，先确认环境（对应 PowerShell / Bash）：

```powershell
# Windows (PowerShell)
$PSVersionTable.PSVersion; python --version; docker --version; docker compose version
Test-Path D:\frigate_test_plugin\tools\ffmpeg.exe; Test-Path D:\frigate_test_plugin\tools\mediamtx.exe
docker images --format "{{.Repository}}:{{.Tag}}" | Select-String -Pattern "frigate"
```
```bash
# Linux / macOS
uname -a; python3 --version; docker --version; docker compose version
ls -l tools/ffmpeg tools/ffprobe tools/mediamtx 2>/dev/null
ls -l /dev/dri/renderD128 2>/dev/null && echo "VAAPI 可用" || echo "无 VAAPI，将回退 libx264"
docker images --format '{{.Repository}}:{{.Tag}}' | grep -i frigate
```

检查点：
1. **Python 3.10+**（Windows 可直接用项目自带 `tools\python\python.exe`，不需要系统 Python）。
2. **ffmpeg / ffprobe / mediamtx**：优先 `tools/` 下捆绑文件（Windows：`ffmpeg.exe`、`ffprobe.exe`、`mediamtx.exe`）；Linux 需要可执行 `tools/ffmpeg`、`tools/ffprobe`、`tools/mediamtx`（`chmod +x`）；macOS 同名 `ffmpeg`/`ffprobe`/`mediamtx`，缺失时 `brew install ffmpeg mediamtx` 并把路径或软链放进 `tools/`。
3. **Docker 引擎可用**（Windows 用 Docker Desktop + WSL2 后端；**不安装额外 WSL 发行版**）。镜像：`ghcr.dockerproxy.net/blakeblackshear/frigate:stable` 或 `docker.cnb.cool/frigate-cn/frigate:stable`（国内镜像）；`launcher.py` 会从本机已有镜像自动兜底，`pull_policy: never`。容器运行期离线也能工作。
4. **Linux 额外**：`v4l2-ctl`（`v4l-utils`）、`pactl`（`libpulse`）、`ffmpeg` 系统包；当前用户需有 docker 权限（或 `sudo`/ACL 放行）。
5. **端口**：8899（控制台）、8971（Frigate HTTPS）、8554/8555（Frigate）、18554（mediamtx RTSP）。
6. **磁盘**：录像不落 C 盘（Windows 导出默认 `D:\frigate_test_plugin\exports`，Frigate media 在项目 `media/`）；留足 3 天连续录像 + 导出空间。

## 2. 摄像头自动识别、枚举与接入（多摄像头可选）

### 2.1 用控制台 API（推荐，自动转成 Frigate 可用流）

启动控制台后（见 §3），调用：

```bash
curl -s http://127.0.0.1:8899/api/cameras      # 返回 cameras（含名称、节点、支持的分辨率×帧率）、microphones
```
- 每个摄像头会枚举出格式列表（分辨率/帧率/编码，如 `mjpeg 1920x1080@30`、`yuyv422 1280x720@30`）。
- 选择规则：**默认选最高分辨率 + 最高帧率**；USB2 摄像头在高分辨率下只有 MJPEG 能跑满 1080p30（`input_codec: mjpeg`），YUV 高分辨率会掉帧；考试证据优先「最高分辨率 × 能稳定达到的最高帧率」，码率默认 8–15 Mbps 可调（2–30）。
- 选定后写入设置（`width/height/fps/input_codec/bitrate_mbps/audio_device`）：
```bash
curl -s -X POST http://127.0.0.1:8899/api/apply -H 'Content-Type: application/json' \
  -d '{"video_device":"/dev/video2","width":1920,"height":1080,"fps":30,"input_codec":"mjpeg","bitrate_mbps":12,"audio_enabled":true,"audio_device":"tcp://127.0.0.1:8098"}'
```
前端也可以直接在下拉框选摄像头、滑块调分辨率/帧率/码率并点「应用拍摄设置」。`/api/apply` 会启动采集 + 重写 `config/config.yaml`（检测流 960×540@3fps；录像保持原分辨率帧率）+ `docker cp` 进容器 + 重启 Frigate。
- 插拔摄像头后前端会自动刷新（`/api/overview` 里的 cameras 列表），也可重新点「重新识别」。

### 2.2 手动枚举命令（排查用）

```powershell
# Windows: 列出 dshow 视频/音频设备
tools\ffmpeg.exe -hide_banner -list_devices true -f dshow -i dummy
# 查看某个摄像头支持的格式
tools\ffmpeg.exe -hide_banner -list_options true -f dshow -i video="DEMO1"
```
```bash
# Linux
v4l2-ctl --list-devices
v4l2-ctl -d /dev/video2 --list-formats-ext
pactl list short sources
```
```bash
# macOS
tools/ffmpeg -hide_banner -f avfoundation -list_devices true -i ""
```

### 2.3 手工构造采集流（如果不用控制台）

```bash
# 例：Linux V4L2 1080p30 MJPEG + TCP 音频桥（32k 2ch s16le）→ VAAPI → RTSP
ffmpeg -f v4l2 -input_format mjpeg -video_size 1920x1080 -framerate 30 -i /dev/video2 \
  -vaapi_device /dev/dri/renderD128 -filter_complex "[0:v]format=nv12,hwupload[v]" -map "[v]" \
  -f s16le -ar 32000 -ac 2 -i tcp://127.0.0.1:8098 -c:a aac -b:a 128k -ar 48000 -ac 2 \
  -c:v h264_vaapi -b:v 12M -maxrate 12M -bufsize 12M -g 60 -f rtsp -rtsp_transport tcp rtsp://127.0.0.1:18554/exam
```
Windows 用 `-f dshow -rtbufsize 512M -i video="<摄像头名>":audio="<麦克风名>"` + `-c:v libx264 -preset veryfast -tune zerolatency -b:v 12M ...`；macOS 用 `-f avfoundation -framerate 30 -video_size 1920x1080 -i "<视频:音频>" ...`。实际参数以 `server/app.py` 的 `build_capture_cmd()` 为准，无需重复造轮子。

### 2.4 Frigate 侧配置要点（由 `render_config()` 自动生成）

- `detect`：960×540（宽度>960 自动缩小），3 fps（降低 CPU）；录像保持源分辨率帧率。
- `record`：`continuous.days: 3`（考试模式）/ `0`（空闲）；音频随 RTSP 进录像 mp4。
- `review.alerts`：`person` + 区域 `exam_zone`，前后各 10 秒，保留 3 天；`snapshots` 保留 3 天。
- `go2rtc`/camera input：`rtsp://host.docker.internal:18554/exam`（`extra_hosts: host-gateway` 已在 docker-compose.yml）。
- 容器内配置路径 `/config/config.yaml`；改完 `docker cp config/config.yaml frigate:/config/config.yaml` + `POST https://localhost:8971/api/restart`（控制台自动做）。
- Frigate 账号默认 admin / admin12345678（首次装完在容器里改过），控制台 `data/settings.json` 里存 URL 与账号。

## 3. 启动 / 停止（跨平台同一入口 `launcher.py`）

| 系统 | 启动 | 停止 | 命令行 |
|---|---|---|---|
| Windows | 双击 `Windows启动控制台.cmd` | `Windows停止控制台.cmd` | `python launcher.py start` / `stop` |
| Linux | `./linux启动控制台.sh` | `./linux停止控制台.sh` | `python3 launcher.py start` / `stop` |
| macOS | 双击 `mac启动控制台.command` | `mac停止控制台.command` | `python3 launcher.py start` / `stop` |

- 无浏览器环境（通过 agent/SSH 启动）：`FRIGATE_NO_BROWSER=1 python3 launcher.py start`（PowerShell：`$env:FRIGATE_NO_BROWSER='1'; python launcher.py start`）。
- 其他子命令：`launcher.py status`（摘要）、`launcher.py restart`、`--capture`（启动即开始采集）。
- 启动流程：检查 Docker → 按本机已有镜像选 Frigate 镜像 → `docker compose up -d` → 起控制台 `127.0.0.1:8899` → 等就绪 → 开浏览器。
- 验收自检：
```bash
curl -s http://127.0.0.1:8899/api/overview   # phase=idle, frigate/capture/mediamtx 状态, cameras, exam
curl -s http://127.0.0.1:8899/api/exam/status
```
`/api/overview` 里 `exam.phase` 取值：`idle` / `preparing` / `recording` / `exporting`。考试开始就绪约 20–30 秒（等 Frigate 重启后 `camera_fps ≥ 1` 连续两次）。

## 4. 考试当天操作（只有两个主按钮）

1. 打开 `http://127.0.0.1:8899`。
2. 「摄像头与导出」确认摄像头、导出文件夹；需要改参数在折叠的「拍摄设置」里调好并应用（**开考前**）。
3. 考生上台前 → 点 **`▶ 开始考试`**：切考试模式（`continuous.days: 3` 整场连续保留）→ 启动采集 → 等画面就绪 → 记开始时间。界面显示「考试进行中」、实时画面、考生段列表。
4. 考试过程中无需操作：整场每一秒都录；右侧「考生段」根据 `exam_zone` 的 person 事件自动分段（间隔 ≤8 秒合并，正在台上标「进行中」）。
5. 全场结束 → 点 **`■ 停止考试`**：记录结束时间 → 等 12 秒让尾段落盘 → Frigate 导出整场（`POST /api/export/exam/start/{start}/end/{end}`）→ 自动复制到导出文件夹（`整场考试_YYYYMMDD-HHMMSS_*.mp4`）→ 恢复空闲配置（`continuous.days: 0`，事件前后 10 秒仍保留 3 天）。
6. 归档/考务导出见 §5。

注意：自动分段依赖 Frigate 的 `person` 检测；若画面里长时间无人/遮挡/只拍桌面，考生段可能为空（整场 mp4 仍然完整，可手动或按考序表整理）。现场需要确保考生进入画面区域（默认 `exam_zone` 为全画面）。

## 5. 考务、批量导出、命名与人工校对

界面「考务与批量导出」卡片（或 API）：

1. **考务信息**：填「考场」「场次」（如 `A101`、`上午`），保存 `POST /api/exam_meta`。
2. **考序表 CSV**：下载模板 `GET /api/roster/template`（列：序号,班级,学号,姓名）；上传 `POST /api/roster`（JSON：`{"filename":"...","content_b64":"<base64>"}`）。支持 GBK/GB18030/UTF-8/BOM，表头别名（序号/考序/编号、班级/class/行政班、学号/考号/student_id、姓名/考生姓名），缺序号自动补齐。
3. **手动录制素材**（兼容手机/相机手动录的）：把文件放进一个文件夹，界面填路径并点「扫描」（`POST /api/manual/scan {"dir":"..."}`）。扫描顶层 `mp4/mov/m4v/mkv/avi/ts/flv`，按文件修改时间排序，ffprobe 自动探测时长与有无音轨。导出时勾选「包含手动素材」。
4. **创建导出批次**：
   - 导出本场：`POST /api/batch/create {"mode":"session","include_manual":true}`（需考试已停止，用当前考试会话的起止时间）
   - 导出整天：`POST /api/batch/create {"mode":"day","date":"YYYY-MM-DD","include_manual":true}`（遍历当天所有考试历史 + 匹配日期的手动素材）
   - 规则：按开始时间排序，逐项按考序表顺序对号，超出考序表或没考序表 → `待定`。批次同一时间只允许一个（queued/running 时拒绝新建）。
   - 进度：`GET /api/batch` 查看 `status/items`（每个 item：source、start/end、status pending/running/done/failed、match 已对号/人工校对/待定、final_name、duration、has_audio、error）。
   - 失败重试：`POST /api/batch/retry`（只重跑 failed）；服务重启时未完成的批次自动续跑（断点续跑）。
   - Frigate 段导出前有尾段保护：最新段结束距今 <13 秒会先等待缓存落盘。
5. **命名规则**（`build_item_filename`）：
   - 对上考序表 / 人工校对：`{考场}_{YYYYMMDD}_{场次}_{序号两位}_{班级}_{学号}_{姓名}_{HHMMSS}.{ext}`
   - 对不上：`待定_{序号两位}_{YYYYMMDD}_{HHMMSS}.{ext}`
   - 手动素材保留原扩展名，Frigate 段导出为 `.mp4`
   - 重名自动加 `_<start>` 后缀避免覆盖
6. **manifest.csv**（导出目录，utf-8-sig）：
   `批次,source,原事件id,起止时间,时长(秒),文件名,对号状态,是否有音轨,序号,班级,学号,姓名,考场,日期,场次`
   （source 为 `frigate` 或 `manual`；每项完成即更新，批次结束重建排序）
7. **打包 ZIP**：`POST /api/batch/zip` → 导出目录生成 `{批次名}.zip`（全部已导出文件 + manifest.csv），`GET /api/batch` 看 `zip_status/zip_file`。
8. **人工校对页**：打开 `http://127.0.0.1:8899/review`（或控制台点「人工校对页」）。表格里直接改序号/班级/学号/姓名并「保存校对」→ `POST /api/review {"items":[{"key":...,"seq":...,"clazz":...,"student_id":...,"name":...}]}`：对号状态改为「人工校对」，重新生成文件名，**已导出的实际文件同步改名**，manifest.csv 同步更新。

## 6. 接口速查

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/overview` | 总览：frigate/capture/mediamtx 状态、settings、cameras、exam（phase/elapsed/segments/export）、snapshot |
| GET | `/api/cameras` | 摄像头/麦克风枚举（含格式档位） |
| POST | `/api/apply` | 应用拍摄参数并重启采集+Frigate（考试中拒绝改参数） |
| POST | `/api/capture/start` / `/api/capture/stop` | 手动启停采集（考试中 stop 被拒绝） |
| POST | `/api/exam/start` / `/api/exam/stop` | 开始/停止整场考试 |
| GET | `/api/exam/status` | 考试状态（phase/start_at/end_at/elapsed/segments/export） |
| GET/POST | `/api/roster`；GET `/api/roster/template` | 考序表上传/查看/模板下载 |
| POST | `/api/exam_meta` | 保存考场/场次 |
| GET | `/api/manual`；POST `/api/manual/scan` | 手动素材列表 / 扫描文件夹 |
| GET/POST | `/api/batch`、`/api/batch/create`、`/api/batch/retry`、`/api/batch/zip` | 批量导出批次管理与打包 |
| GET/POST | `/api/review` | 人工校对读取/保存 |
| GET | `/review` | 人工校对页 HTML |
| GET/POST | `/api/settings` | 设置读取/保存（只改导出路径等安全项） |

## 7. 故障排查

- **启动报 Docker 连不上**：Windows 确认 Docker Desktop 已启动且 WSL2 后端正常；Linux `systemctl start docker`；当前用户 docker 权限。
- **Frigate 容器起不来/一直 unhealthy**：`docker logs --since 2m frigate`；确认 `config/config.yaml` 无 YAML 错误、RTSP `18554` 在监听（`curl /api/overview` 里 mediamtx.listening）、`host.docker.internal` 可解析（compose 里 `host-gateway`）。
- **`/api/overview` 里 camera_fps=0**：采集没起来或摄像头被占（关掉浏览器/其他用摄像头的程序）；看 `log/capture/capture.log`、`log/mediamtx/mediamtx.log`；Windows 检查设备名大小写与中文引号；Linux 检查 `/dev/videoN` 权限（`video` 组）。
- **Linux 无音频/录音卡死**：用 USB 音频桥服务输出 raw s16le 32k 2ch 到 `tcp://127.0.0.1:8098`，`audio_device` 填该地址；或 `alsa:hw:X,0` / PulseAudio 源名。
- **导出缺失尾段**：停止考试后必须等 12s 再导出（代码已内置）；批量导出也有 13s 尾段保护，不要绕过。
- **Frigate 登录失败/跳 401**：`data/settings.json` 的 `frigate.username/password` 要与容器账号一致（默认 admin/admin12345678）；`_fr_cache` 会复用 cookie，改密码后重启控制台。
- **重启后配置丢失**：Frigate 配置只在启动时 `docker cp` 进容器，`config/config.yaml` 后端口改动必须 `POST /api/restart` 或重开控制台；`data/settings.json` 持久化拍摄参数。
- **考试中间卡住**：不要直接停采集；等停止考试后台导出完成（`phase` 回 `idle`）。真要清理，先确认 `data/exam_session.json` 状态再处理。

## 8. 开发/维护约定

- 后端纯 Python 标准库（无第三方依赖），单文件 `server/app.py`；前端单文件 `app/index.html`、`app/review.html`，Apple HIG 风格，主操作只有「开始考试/停止考试」。
- 修改后端后必须重启控制台（`launcher.py start` 会 kill 旧 server 并重新加载）。
- 支持 Windows / Linux / macOS 三平台分支；任何改动不得破坏任一平台（Windows 用 `.cmd` + 便携 python，Linux 用 `.sh` + `python3`，macOS 用 `.command`）。
- 自检命令：`python3 -m py_compile server/app.py launcher.py`；前端改动 `node --check` 内嵌脚本。
- 数据文件：`data/settings.json`、`exam_session.json`、`sessions_history.json`、`roster.json`、`manual_assets.json`、`batch.json`、`manifest_records.json`；运行日志 `data/*.log`。
- 已知边界：macOS 分支未实机验证；自动考生分段依赖 Frigate person 检测；Frigate 事件/录像保留 3 天，导出请及时进行。