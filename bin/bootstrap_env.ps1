# Windows environment bootstrap for exam_recorder.
# Step 2 (after the startup script has pulled the latest source):
#   1) Check and update WSL first (Docker Desktop depends on WSL), preferring
#      GitHub-release MSI downloads through domestic GitHub proxies.
#   2) Check Docker Desktop; only install / start it when needed.
# Uses only Windows built-in PowerShell (no Python needed).
param([switch]$Worker)

$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path (Join-Path $Root 'bin') 'data'
New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
$LogDir = Join-Path $Root 'log\startup'
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$LogFile = Join-Path $LogDir 'bootstrap.log'
$WslStatusFile = Join-Path $DataDir 'wsl_update.json'

function Log([string]$Msg) {
    $line = '[env] ' + $Msg
    $color = 'Cyan'
    if ($Msg -match '失败|错误|无法|异常|取消') { $color = 'Red' }
    elseif ($Msg -match '就绪|完成|已启动|跳过|最新') { $color = 'Green' }
    elseif ($Msg -match '等待|未检测|需要|请|安装|自检|更新') { $color = 'Yellow' }
    Write-Host ('  ◆ ' + $Msg) -ForegroundColor $color
    try { Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8 } catch {}
}

function Invoke-Download {
    param([string]$Url, [string]$OutFile, [int]$TimeoutSec = 900)
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curl) {
        # curl 原生进度条直接输出到控制台；不重定向 stderr，避免 PS5.1 把进度记录当成错误
        & curl.exe -L --fail --retry 2 --connect-timeout 10 --max-time $TimeoutSec --progress-bar -o $OutFile $Url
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
    $candidates = @()
    if ($env:ProgramFiles) { $candidates += (Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin') }
    if (${env:ProgramFiles(x86)}) { $candidates += (Join-Path ${env:ProgramFiles(x86)} 'Docker\Docker\resources\bin') }
    if ($env:LOCALAPPDATA) { $candidates += (Join-Path $env:LOCALAPPDATA 'Docker\Docker\resources\bin') }
    foreach ($p in $candidates) {
        if ($p -and (Test-Path -LiteralPath $p)) {
            $cur = $env:Path
            if ($cur -notlike "*$p*") { $env:Path = $p + ';' + $cur }
        }
    }
}

function Find-DockerDesktop {
    $candidates = @()
    if ($env:ProgramFiles) { $candidates += (Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe') }
    if (${env:ProgramFiles(x86)}) { $candidates += (Join-Path ${env:ProgramFiles(x86)} 'Docker\Docker\Docker Desktop.exe') }
    if ($env:LOCALAPPDATA) { $candidates += (Join-Path $env:LOCALAPPDATA 'Programs\Docker\Docker\Docker Desktop.exe') }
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
    $out = ((& wsl.exe --status 2>&1) | Out-String).Replace([string][char]0, '')
    if ($LASTEXITCODE -eq 0 -and $out -match 'Default Distribution|默认发行版|默认分发|Kernel version|内核版本') {
        return $true
    }
    return $false
}

function Run-Wsl([string[]]$WslArgs) {
    Log ('执行: wsl ' + ($WslArgs -join ' '))
    & wsl.exe @WslArgs 2>&1 | ForEach-Object {
        $text = ([string]$_).Replace([string][char]0, '')
        if ($text.Trim()) { Log ('  ' + $text.Trim()) }
    }
    return $LASTEXITCODE
}

function Convert-WslVersion([string]$v) {
    if (-not $v) { return $null }
    $m = [regex]::Match($v, '(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?')
    if (-not $m.Success) { return $null }
    $parts = @(0, 0, 0, 0)
    for ($i = 1; $i -le 4; $i++) {
        if ($m.Groups[$i].Success -and $m.Groups[$i].Value -ne '') {
            $n = 0
            [void][int]::TryParse($m.Groups[$i].Value, [ref]$n)
            $parts[$i - 1] = $n
        }
    }
    return (New-Object System.Version($parts[0], $parts[1], $parts[2], $parts[3]))
}

function Test-WslNewer([string]$LatestVer, [string]$CurrentVer) {
    $l = Convert-WslVersion $LatestVer
    $c = Convert-WslVersion $CurrentVer
    if (-not $l) { return $false }
    if (-not $c) { return $true }
    return ($l -gt $c)
}

function Get-WslInstalledVersion {
    $wsl = Get-Command wsl.exe -ErrorAction SilentlyContinue
    if (-not $wsl) { return $null }
    try {
        $out = (& wsl.exe --version 2>&1 | Out-String).Replace([string][char]0, '')
        if ($LASTEXITCODE -eq 0) {
            $m = [regex]::Match($out, '(?im)(?:WSL\s*(?:version|版本)\s*[:：]?\s*)(\d+(?:\.\d+){1,3})')
            if (-not $m.Success) {
                $m = [regex]::Match($out, '\b(\d+\.\d+\.\d+(?:\.\d+)?)\b')
            }
            if ($m.Success -and $m.Groups.Count -gt 1 -and $m.Groups[1].Value) {
                return $m.Groups[1].Value
            }
        }
    } catch {}
    return $null
}

function Get-WslLatestRelease {
    $cache = Join-Path $DataDir 'wsl_latest.json'
    if (Test-Path -LiteralPath $cache) {
        try {
            $c = Get-Content -LiteralPath $cache -Raw -Encoding UTF8 | ConvertFrom-Json
            $age = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - [double]$c.ts
            if ($c -and $c.version -and $age -lt 86400 -and $age -ge 0) { return $c }
        } catch {}
    }
    $api = 'https://api.github.com/repos/microsoft/WSL/releases/latest'
    $urls = @(
        ('https://gh-proxy.org/' + $api),
        ('https://gh-proxy.com/' + $api),
        ('https://ghproxy.net/' + $api),
        ('https://ghfast.top/' + $api),
        $api
    )
    foreach ($u in $urls) {
        try {
            $r = Invoke-RestMethod -Uri $u -Headers @{ 'User-Agent' = 'exam-recorder' } -TimeoutSec 12
            if ($r -and $r.tag_name) {
                $assets = @()
                foreach ($a in $r.assets) {
                    if ($a.name -and $a.browser_download_url) {
                        $assets += @{ name = [string]$a.name; url = [string]$a.browser_download_url }
                    }
                }
                $obj = [pscustomobject]@{
                    version = [string]$r.tag_name
                    assets = $assets
                    ts = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
                    source = $u
                }
                try { $obj | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $cache -Encoding UTF8 } catch {}
                return $obj
            }
        } catch {}
    }
    return $null
}

function Get-WslDownloadUrl($Latest) {
    if (-not $Latest -or -not $Latest.assets) { return $null }
    $arch = [string]$env:PROCESSOR_ARCHITECTURE
    $want = '.x64.msi'
    if ($arch -match 'ARM64') { $want = '.arm64.msi' }
    foreach ($a in $Latest.assets) {
        if ($a.name -and $a.name.ToLower().EndsWith($want)) { return $a.url }
    }
    foreach ($a in $Latest.assets) {
        if ($a.name -and $a.name.ToLower().EndsWith('.msi')) { return $a.url }
    }
    return $null
}

function Save-WslStatus {
    param([string]$Status, [string]$Message, [string]$CurrentVer, [string]$LatestVer)
    try {
        $obj = @{
            ts = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
            status = $Status
            message = $Message
            current_version = $CurrentVer
            latest_version = $LatestVer
        }
        $obj | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $WslStatusFile -Encoding UTF8
    } catch {}
}

function Install-WslFromProxyOrStore($Latest) {
    $url = Get-WslDownloadUrl $Latest
    if ($url) {
        $proxies = @(
            @{ name = 'gh-proxy.org'; prefix = 'https://gh-proxy.org/' },
            @{ name = 'gh-proxy.com'; prefix = 'https://gh-proxy.com/' },
            @{ name = 'ghproxy.net'; prefix = 'https://ghproxy.net/' },
            @{ name = 'ghfast.top'; prefix = 'https://ghfast.top/' },
            @{ name = 'GitHub 官方源'; prefix = '' }
        )
        $tmp = Join-Path $env:TEMP ('exam_wsl_' + [guid]::NewGuid().ToString('N') + '.msi')
        foreach ($src in $proxies) {
            $dl = $src.prefix + $url
            Log ("下载 WSL 安装包（" + $src.name + "）...")
            if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
            if (Invoke-Download -Url $dl -OutFile $tmp -TimeoutSec 900) {
                try {
                    $len = (Get-Item -LiteralPath $tmp).Length
                    if ($len -gt 20MB) {
                        Log ("WSL 安装包下载完成（{0:N1} MB），开始静默安装..." -f ($len / 1MB))
                        $mlog = Join-Path $LogDir 'wsl_update.log'
                        $p = Start-Process -FilePath 'msiexec.exe' -ArgumentList @('/i', ('"' + $tmp + '"'), '/quiet', '/norestart', '/l*v', ('"' + $mlog + '"')) -Wait -PassThru
                        Log ('WSL 安装器退出码: ' + $p.ExitCode)
                        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
                        if ($p.ExitCode -eq 0 -or $p.ExitCode -eq 3010) { return $p.ExitCode }
                        return 1
                    }
                    Log '下载文件不完整，换下一个镜像...'
                } catch {
                    Log ('安装异常: ' + $_.Exception.Message)
                }
            }
        }
        try { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue } catch {}
    }
    Log '镜像安装包不可用，回退 wsl --update --web-download...'
    $rc = Run-Wsl @('--update', '--web-download')
    if ($rc -ne 0) {
        Log '再尝试 wsl --update（Microsoft Store/Windows Update）...'
        $rc = Run-Wsl @('--update')
    }
    if ($rc -eq 0) { return 0 }
    return 1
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
            Log ('winget 安装失败: ' + $_.Exception.Message)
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
$bw = 58
if ($env:COLUMNS -match '^\d+$') {
    $bw = [Math]::Max(32, [Math]::Min(88, [int]$env:COLUMNS - 4))
} else {
    try { $rw = $Host.UI.RawUI.WindowSize.Width; if ($rw -gt 0) { $bw = [Math]::Max(32, [Math]::Min(88, $rw - 4)) } } catch { }
}
$bline = '━' * $bw
Write-Host ('  ' + $bline) -ForegroundColor Cyan
Write-Host '  ◆ 考试录像控制台 · Windows 环境准备' -ForegroundColor Cyan
Write-Host '    WSL 更新（优先国内镜像） → Docker 检查与启动' -ForegroundColor DarkGray
Write-Host ('  ' + $bline) -ForegroundColor Cyan
Log '环境自检开始（第 2 步：先检查并更新 WSL）...'

# ================= Step 2: WSL first =================
$wslVer = Get-WslInstalledVersion
$latest = Get-WslLatestRelease
$needWsl = $false
$latestVer = ''

if ($wslVer) {
    if ($latest -and $latest.version) {
        $latestVer = [string]$latest.version
        if (Test-WslNewer $latestVer $wslVer) {
            $needWsl = $true
            Log ("发现 WSL 新版本：当前 $wslVer，最新 $latestVer")
        } else {
            Log ("WSL 已是最新版本（$wslVer）")
            Save-WslStatus 'ok' ("WSL 已是最新版本（$wslVer）") $wslVer $latestVer
        }
    } else {
        Log ("WSL 已安装（$wslVer）；最新版本查询失败，跳过在线更新")
        Save-WslStatus 'skip' ("WSL 已安装（$wslVer），最新版本查询失败") $wslVer ''
    }
} else {
    $needWsl = $true
    if ($latest -and $latest.version) { $latestVer = [string]$latest.version }
    Log '未检测到可用的 WSL，将先安装 WSL...'
}

if ($needWsl) {
    if (-not (Test-Admin)) {
        Log '安装/更新 WSL 需要管理员权限，正在请求授权...'
        $self = $PSCommandPath
        $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $self + '"'), '-Worker')
        try {
            $p = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $argList -PassThru
            $p.WaitForExit()
            exit $p.ExitCode
        } catch {
            Log ('管理员授权被取消或失败: ' + $_.Exception.Message)
            exit 1
        }
    }

    if (-not (Test-WslInstalled)) {
        Log '未检测到可用的 WSL，开始启用 WSL...'
        $rc = Run-Wsl @('--install', '--no-distribution')
        if ($rc -ne 0) {
            Log ('wsl --install --no-distribution 返回 ' + $rc + '，尝试 --web-download...')
            $rc = Run-Wsl @('--install', '--no-distribution', '--web-download')
        }
        if (-not (Test-WslInstalled)) {
            Log 'WSL 已发起安装，但需要重启 Windows 才能生效。请重启后再次双击“Windows启动控制台.cmd”。'
            Save-WslStatus 'reboot' 'WSL 安装需要重启' $wslVer $latestVer
            exit 3010
        }
        $wslVer = Get-WslInstalledVersion
        $needWsl = $true
    }

    if ($needWsl) {
        Log ("开始更新 WSL（当前版本 " + $wslVer + " → 最新 " + $latestVer + "）...")
        if ($latest -and $latest.version -and (Test-WslNewer $latestVer $wslVer)) {
            $urc = Install-WslFromProxyOrStore $latest
            if ($urc -eq 3010) {
                Log 'WSL 更新完成，但需要重启电脑后生效。'
                Save-WslStatus 'reboot' 'WSL 更新需要重启' $wslVer $latestVer
                exit 3010
            }
            if ($urc -eq 0) {
                $wslVer = Get-WslInstalledVersion
                Log ("WSL 更新完成（当前版本 " + $wslVer + "）")
                Save-WslStatus 'ok' ("WSL 已更新到 " + $wslVer) $wslVer $latestVer
            } else {
                Log 'WSL 更新未成功（可能是网络或已是最新），继续检查 Docker。'
                Save-WslStatus 'failed' 'WSL 更新失败' $wslVer $latestVer
            }
        } else {
            Log ("WSL 已是当前最新（" + $wslVer + "），跳过更新")
            Save-WslStatus 'ok' ("WSL 已是最新版本（" + $wslVer + "）") $wslVer $latestVer
        }
    }
}

# ================= Docker check / start / install =================
if (Test-DockerReady) {
    Log 'Docker 已就绪，跳过 Docker 启动/安装步骤。'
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

# Needs admin for Docker installation. Re-run elevated once.
if (-not $Worker -and -not (Test-Admin)) {
    Log '需要管理员权限来安装/启动 Docker，正在请求授权...'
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

# Admin worker path: Docker Desktop install / start
if (-not (Test-WslInstalled)) {
    Log 'WSL 未就绪，无法继续安装/启动 Docker。'
    exit 1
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
