# Windows environment bootstrap for exam_recorder.
# Checks Docker first; if not ready, ensures WSL, updates WSL, installs Docker Desktop,
# then starts Docker Desktop. Uses only Windows built-in PowerShell (no Python needed).
param([switch]$Worker)

$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $Root 'data'
New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
$LogFile = Join-Path $DataDir 'bootstrap.log'

function Log([string]$Msg) {
    $line = '[env] ' + $Msg
    $color = 'Cyan'
    if ($Msg -match '失败|错误|无法|异常|取消') { $color = 'Red' }
    elseif ($Msg -match '就绪|完成|已启动|跳过') { $color = 'Green' }
    elseif ($Msg -match '等待|未检测|需要|请|安装|自检') { $color = 'Yellow' }
    Write-Host ('  ◆ ' + $Msg) -ForegroundColor $color
    try { Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8 } catch {}
}

function Invoke-Download {
    param([string]$Url, [string]$OutFile, [int]$TimeoutSec = 900)
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curl) {
        # curl 原生进度条直接输出到控制台；不重定向 stderr，避免 PS5.1 把进度记录当成错误
        & curl.exe -L --fail --retry 2 --connect-timeout 10 --progress-bar -o $OutFile $Url
        if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $OutFile)) { return $true }
        Log 'curl 下载失败，回退 PowerShell 下载...'
    }
    try {
        $ProgressPreference = 'Continue'
        $iwr = @{ Uri = $Url; OutFile = $OutFile; UseBasicParsing = $true; TimeoutSec = $TimeoutSec }
        $px = if ($env:HTTPS_PROXY) { $env:HTTPS_PROXY } elseif ($env:HTTP_PROXY) { $env:HTTP_PROXY } else { '' }
        if ($px) { $iwr.Proxy = $px }
        Invoke-WebRequest @iwr
        return (Test-Path -LiteralPath $OutFile)
    } catch {
        Log ('下载失败: ' + $_.Exception.Message)
        return $false
    }
}

function Test-Admin {
    try {
        $id = [Security.Principal.WindowsIdentity]::GetCurrent()
        $pr = New-Object Security.Principal.WindowsPrincipal($id)
        return $pr.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch { return $false }
}

function Add-DockerPath {
    $candidates = @(
        (Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin'),
        (Join-Path ${env:ProgramFiles(x86)} 'Docker\Docker\resources\bin'),
        (Join-Path $env:LOCALAPPDATA 'Docker\Docker\resources\bin')
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path -LiteralPath $p)) {
            $cur = $env:Path
            if ($cur -notlike "*$p*") { $env:Path = $p + ';' + $cur }
        }
    }
}

function Find-DockerDesktop {
    $candidates = @(
        (Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Docker\Docker\Docker Desktop.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Docker\Docker\Docker Desktop.exe')
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path -LiteralPath $p)) { return $p }
    }
    return $null
}

function Test-DockerReady {
    Add-DockerPath
    $docker = Get-Command docker.exe -ErrorAction SilentlyContinue
    if (-not $docker) { return $false }
    $null = & $docker.Source info --format '{{.ServerVersion}}' 2>&1
    return ($LASTEXITCODE -eq 0)
}

function Wait-DockerReady([int]$TimeoutSec) {
    $start = Get-Date
    $nextLog = 0
    while (((Get-Date) - $start).TotalSeconds -lt $TimeoutSec) {
        if (Test-DockerReady) { return $true }
        $elapsed = [int]((Get-Date) - $start).TotalSeconds
        if ($elapsed -ge $nextLog) {
            Log ("等待 Docker 服务就绪中... ({0}s)" -f $elapsed)
            $nextLog += 15
        }
        Start-Sleep -Seconds 3
    }
    return (Test-DockerReady)
}

function Start-DockerDesktop([string]$Exe) {
    try { Start-Service -Name 'com.docker.service' -ErrorAction SilentlyContinue } catch {}
    Log '启动 Docker Desktop...'
    try {
        Start-Process -FilePath $Exe | Out-Null
        return $true
    } catch {
        Log ('启动 Docker Desktop 失败: ' + $_.Exception.Message)
        return $false
    }
}

function Test-WslInstalled {
    $wsl = Get-Command wsl.exe -ErrorAction SilentlyContinue
    if (-not $wsl) { return $false }
    $null = & wsl.exe --version 2>&1
    if ($LASTEXITCODE -eq 0) { return $true }
    $out = ((& wsl.exe --status 2>&1) | Out-String)
    if ($LASTEXITCODE -eq 0 -and $out -match 'Default Distribution|默认发行版|默认分发|Kernel version|内核版本') {
        return $true
    }
    return $false
}

function Run-Wsl([string[]]$WslArgs) {
    Log ('执行: wsl ' + ($WslArgs -join ' '))
    & wsl.exe @WslArgs 2>&1 | ForEach-Object {
        $text = [string]$_
        if ($text.Trim()) { Log ('  ' + $text.Trim()) }
    }
    return $LASTEXITCODE
}

function Install-DockerDesktop {
    $wg = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($wg) {
        Log '通过 winget 安装 Docker Desktop（可能需要几分钟）...'
        try {
            & $wg.Source install --id Docker.DockerDesktop -e --accept-package-agreements --accept-source-agreements --silent --disable-interactivity 2>&1 | ForEach-Object {
                $text = [string]$_
                if ($text.Trim()) { Log ('  ' + $text.Trim()) }
            }
            Log ("winget 退出码: " + $LASTEXITCODE)
        } catch {
            Log ('winget 安装异常: ' + $_.Exception.Message)
        }
        $found = Find-DockerDesktop
        if ($found) { return $found }
    }
    $url = 'https://desktop.docker.com/win/main/amd64/Docker%20Desktop%20Installer.exe'
    $file = Join-Path $env:TEMP 'DockerDesktopInstaller.exe'
    Log '下载 Docker Desktop 官方安装包（约 600MB，首次安装较慢）...'
    try {
        if (-not (Invoke-Download -Url $url -OutFile $file -TimeoutSec 900)) { throw 'download failed' }
        $mb = [math]::Round((Get-Item -LiteralPath $file).Length / 1MB)
        Log ("下载完成（${mb} MB），开始静默安装...")
        $p = Start-Process -FilePath $file -ArgumentList @('install', '--quiet', '--accept-license') -Wait -PassThru
        Log ('安装器退出码: ' + $p.ExitCode)
    } catch {
        Log ('Docker Desktop 安装失败: ' + $_.Exception.Message)
    }
    return (Find-DockerDesktop)
}

Add-DockerPath
Write-Host ''
$bw = 58; if ($env:COLUMNS -match '^\d+$') { $bw = [Math]::Max(32, [Math]::Min(88, [int]$env:COLUMNS - 4)) } else { try { $rw = $Host.UI.RawUI.WindowSize.Width; if ($rw -gt 0) { $bw = [Math]::Max(32, [Math]::Min(88, $rw - 4)) } } catch { } }; $bline = '━' * $bw; Write-Host ('  ' + $bline) -ForegroundColor Cyan
Write-Host '  ◆ 考试录像控制台 · Windows 环境准备' -ForegroundColor Cyan
Write-Host '    Docker / WSL 自动检测与安装' -ForegroundColor DarkGray
$bw = 58; if ($env:COLUMNS -match '^\d+$') { $bw = [Math]::Max(32, [Math]::Min(88, [int]$env:COLUMNS - 4)) } else { try { $rw = $Host.UI.RawUI.WindowSize.Width; if ($rw -gt 0) { $bw = [Math]::Max(32, [Math]::Min(88, $rw - 4)) } } catch { } }; $bline = '━' * $bw; Write-Host ('  ' + $bline) -ForegroundColor Cyan
Log '环境自检开始（Docker / WSL）...'

# Fast path: Docker already usable (most launches).
if (Test-DockerReady) {
    Log 'Docker 已就绪，跳过 WSL/Docker 安装步骤。'
    exit 0
}

# Docker installed but not running: start it without admin.
$desktop = Find-DockerDesktop
if ($desktop) {
    Log '检测到 Docker Desktop，但服务未就绪，尝试启动...'
    if (Start-DockerDesktop $desktop) {
        if (Wait-DockerReady 120) {
            Log 'Docker 已启动并就绪。'
            exit 0
        }
    }
}

# Needs admin for WSL/Docker installation. Re-run elevated once.
if (-not $Worker -and -not (Test-Admin)) {
    Log '需要管理员权限来启用/更新 WSL 并安装 Docker，正在请求授权...'
    $self = $PSCommandPath
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $self + '"'), '-Worker')
    try {
        $p = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $argList -PassThru
        $p.WaitForExit()
        $code = $p.ExitCode
    } catch {
        Log ('管理员授权被取消或失败: ' + $_.Exception.Message)
        exit 1
    }
    if (Test-Path -LiteralPath $LogFile) {
        Write-Host '--- 环境自检日志（末尾）---'
        Get-Content -LiteralPath $LogFile -Tail 30 -Encoding UTF8 | ForEach-Object { Write-Host $_ }
    }
    exit $code
}

# Admin worker path: WSL -> update WSL -> Docker Desktop -> start and wait.
if (-not (Test-WslInstalled)) {
    Log '未检测到可用的 WSL，开始启用 WSL...'
    $rc = Run-Wsl @('--install', '--no-distribution')
    if ($rc -ne 0) {
        Log ('wsl --install --no-distribution 返回 ' + $rc + '，尝试 --web-download...')
        $rc = Run-Wsl @('--install', '--no-distribution', '--web-download')
    }
    if (-not (Test-WslInstalled)) {
        Log 'WSL 已发起安装，但需要重启 Windows 才能生效。请重启后再次双击“Windows启动控制台.cmd”，脚本会继续自动更新 WSL 并安装 Docker。'
        exit 3010
    }
}

Log '更新 WSL...'
$rc = Run-Wsl @('--update')
if ($rc -ne 0) {
    Log ('wsl --update 返回 ' + $rc + '，尝试 --web-download...')
    $rc = Run-Wsl @('--update', '--web-download')
}
if ($rc -ne 0) {
    Log 'WSL 更新未成功（可能是网络或已是最新），继续尝试安装/启动 Docker。'
}

$desktop = Find-DockerDesktop
if (-not $desktop) {
    Log '未检测到 Docker Desktop，开始自动安装...'
    $desktop = Install-DockerDesktop
}
if (-not $desktop) {
    Log 'Docker Desktop 安装失败。请检查网络后重试，或使用离线部署包。'
    exit 1
}
Add-DockerPath
Log 'Docker Desktop 已安装，准备启动...'
if (-not (Start-DockerDesktop $desktop)) { exit 1 }
if (-not (Wait-DockerReady 300)) {
    Log 'Docker 服务未能在 5 分钟内就绪。若刚安装完成，请重启电脑后再次双击“Windows启动控制台.cmd”。'
    exit 3010
}
Log 'Docker 已就绪，环境自检完成。'
exit 0