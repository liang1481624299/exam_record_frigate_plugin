# 启动脚本第一步：在任何环境检查/安装之前，先用 Git 拉取最新源码（包括启动脚本自身）。
# 只做安全的快进更新：本地有未提交改动时跳过并交给 launcher 的备份更新流程，绝不覆盖本地改动。
param([string]$Root = "")

$ErrorActionPreference = 'Continue'
if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }
$Root = $Root.TrimEnd('\', '/')

function Say-Info([string]$m) { Write-Host ('  ◆ ' + $m) -ForegroundColor Cyan }
function Say-Ok([string]$m)   { Write-Host ('  ✔ ' + $m) -ForegroundColor Green }
function Say-Warn([string]$m) { Write-Host ('  ▲ ' + $m) -ForegroundColor Yellow }

Say-Info '第 1 步：先拉取最新源码（包括启动脚本）…'

$git = $null
$candidates = @(
    (Join-Path $Root 'bin\tools\git\cmd\git.exe'),
    (Join-Path $Root 'bin\tools\git\bin\git.exe'),
    (Join-Path $Root 'bin\tools\git\mingw64\bin\git.exe')
)
if ($env:ProgramFiles) { $candidates += (Join-Path $env:ProgramFiles 'Git\cmd\git.exe') }
if (${env:ProgramFiles(x86)}) { $candidates += (Join-Path ${env:ProgramFiles(x86)} 'Git\cmd\git.exe') }
if ($env:LOCALAPPDATA) { $candidates += (Join-Path $env:LOCALAPPDATA 'Programs\Git\cmd\git.exe') }
foreach ($c in $candidates) {
    if (Test-Path -LiteralPath $c) { $git = $c; break }
}
if (-not $git) {
    $cmd = Get-Command git.exe -ErrorAction SilentlyContinue
    if ($cmd) { $git = $cmd.Source }
}
if (-not $git) {
    $ensure = Join-Path $Root 'bin\ensure_git.ps1'
    if (Test-Path -LiteralPath $ensure) {
        Say-Info '未找到 Git，先从国内镜像补齐便携 Git…'
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $ensure
        $portable = Join-Path $Root 'bin\tools\git\cmd\git.exe'
        if (Test-Path -LiteralPath $portable) { $git = $portable }
    }
}
if (-not $git) {
    Say-Warn 'Git 尚未就绪，暂时跳过脚本级源码更新（后续环境补齐流程会再次处理）'
    exit 2
}

$gitCmdDir = Split-Path -Parent $git
$gitBase = Split-Path -Parent $gitCmdDir
$mingwBin = Join-Path $gitBase 'mingw64\bin'
if (Test-Path -LiteralPath $mingwBin) { $env:PATH = $mingwBin + ';' + $env:PATH }
$env:PATH = $gitCmdDir + ';' + $env:PATH
$gitExecPath = Join-Path $gitBase 'mingw64\libexec\git-core'
if (Test-Path -LiteralPath $gitExecPath) { $env:GIT_EXEC_PATH = $gitExecPath }
$env:GIT_TERMINAL_PROMPT = '0'
$env:GIT_ASKPASS = 'echo'
$env:GIT_SSH_COMMAND = 'ssh -o BatchMode=yes -o ConnectTimeout=10'

$inside = (& $git -C $Root rev-parse --is-inside-work-tree 2>$null)
if ($LASTEXITCODE -ne 0 -or ("$inside").Trim() -ne 'true') {
    Say-Warn '当前目录不是 Git 仓库，跳过脚本级更新（由后续首次关联流程处理）'
    exit 2
}

$dirty = @(& $git -C $Root status --porcelain 2>$null | Where-Object { $_ -and $_ -notmatch '^\?\?' })
if ($dirty.Count -gt 0) {
    Say-Warn '检测到本地未提交源码改动，为避免覆盖已跳过脚本级拉取（后续由 launcher 备份后再更新）'
    exit 2
}

$before = (& $git -C $Root rev-parse --short HEAD 2>$null)
if (-not $before) { $before = 'unknown' }
$fetchOut = & $git -C $Root -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=15 fetch origin --prune 2>&1
if ($LASTEXITCODE -eq 0) {
    $upstream = (& $git -C $Root rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>$null)
    if ($LASTEXITCODE -ne 0 -or -not $upstream) { $upstream = 'origin/main' }
} else {
    $giteeUrl = $env:GITEE_REPO_URL
    if (-not $giteeUrl) { $giteeUrl = 'https://gitee.com/liangdong_xu/exam_record_frigate_plugin.git' }
    Say-Info 'GitHub 不可达，尝试从国内备用源 Gitee 拉取源码…'
    $giteeOut = & $git -C $Root -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=15 fetch --no-tags $giteeUrl main 2>&1
    if ($LASTEXITCODE -ne 0) {
        Say-Warn '拉取远程失败（GitHub 与 Gitee 均不可达），先用当前版本继续启动'
        exit 2
    }
    Say-Ok '已从 Gitee 国内源拉取源码'
    $upstream = 'FETCH_HEAD'
}
$mergeOut = & $git -C $Root merge --ff-only $upstream 2>&1
if ($LASTEXITCODE -ne 0) {
    Say-Warn '无法快进合并（可能存在本地提交或分叉），使用当前版本继续'
    exit 2
}

$after = (& $git -C $Root rev-parse --short HEAD 2>$null)
if (-not $after) { $after = 'unknown' }
if ($before -ne $after) {
    Say-Ok "源码已更新：$before → $after（启动脚本将立即使用新版本重新执行）"
} else {
    Say-Ok "源码已是最新版本：$after"
}
exit 0
