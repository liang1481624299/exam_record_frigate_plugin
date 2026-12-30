# Portable Python bootstrap for Windows (no system install, no admin).
# 国内 npmmirror 优先，python.org 官方源仅作为慢速兜底；
# 支持 -Force 强制重新下载。
param([switch]$Force)
$ErrorActionPreference = 'Stop'
$Target = Join-Path $PSScriptRoot 'tools\python'
$Exe = Join-Path $Target 'python.exe'
if ((Test-Path -LiteralPath $Exe) -and -not $Force) { exit 0 }

function Get-BannerWidth {
    $w = 58
    if ($env:COLUMNS -match '^\d+$') {
        $w = [Math]::Max(32, [Math]::Min(88, [int]$env:COLUMNS - 4))
    } else {
        try {
            $raw = $Host.UI.RawUI.WindowSize.Width
            if ($raw -gt 0) { $w = [Math]::Max(32, [Math]::Min(88, $raw - 4)) }
        } catch { }
    }
    return $w
}
function Write-Banner {
    $line = '━' * (Get-BannerWidth)
    Write-Host ''
    Write-Host ('  ' + $line) -ForegroundColor Cyan
    Write-Host '  ◆ 考试录像控制台 · 便携 Python 准备' -ForegroundColor Cyan
    Write-Host ('  ' + $line) -ForegroundColor Cyan
}
function Write-Step([string]$Msg) { Write-Host ('  ◆ ' + $Msg) -ForegroundColor Cyan }
function Write-Ok([string]$Msg) { Write-Host ('  ✔ ' + $Msg) -ForegroundColor Green }
function Write-Warn2([string]$Msg) { Write-Host ('  ▲ ' + $Msg) -ForegroundColor Yellow }
function Write-Err2([string]$Msg) { Write-Host ('  ✖ ' + $Msg) -ForegroundColor Red }

function Invoke-Download {
    param([string]$Url, [string]$OutFile, [int]$TimeoutSec = 600)
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curl) {
        # curl 原生进度条直接输出到控制台；不重定向 stderr，避免 PS5.1 把进度记录当成错误
        & curl.exe -L --fail --retry 2 --connect-timeout 10 --progress-bar -o $OutFile $Url
        if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $OutFile)) { return $true }
        Write-Warn2 'curl 下载失败，回退 PowerShell 下载...'
    }
    try {
        $ProgressPreference = 'Continue'
        $iwr = @{ Uri = $Url; OutFile = $OutFile; UseBasicParsing = $true; TimeoutSec = $TimeoutSec }
        $px = if ($env:HTTPS_PROXY) { $env:HTTPS_PROXY } elseif ($env:HTTP_PROXY) { $env:HTTP_PROXY } else { '' }
        if ($px) { $iwr.Proxy = $px }
        Invoke-WebRequest @iwr
        return (Test-Path -LiteralPath $OutFile)
    } catch {
        Write-Warn2 ('下载失败：' + $_.Exception.Message)
        return $false
    }
}

function Measure-UrlSpeed([string]$Url) {
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if (-not $curl) { return 0.0 }
    try {
        $out = & curl.exe -L -s --max-time 6 --range 0-524287 -o NUL -w '%{speed_download}' $Url 2>$null
        $val = 0.0
        if ([double]::TryParse(([string]$out).Trim(), [ref]$val)) { return $val }
    } catch {}
    return 0.0
}

Write-Banner
# 国内源优先，官方源只作为失败兜底；不再对慢速官方源做测速竞速
$Sources = @(
    @{ Name = 'npmmirror 国内镜像'; Url = 'https://registry.npmmirror.com/-/binary/python/3.13.5/python-3.13.5-embed-amd64.zip' },
    @{ Name = 'python.org 官方源（兜底）'; Url = 'https://www.python.org/ftp/python/3.13.5/python-3.13.5-embed-amd64.zip' }
)

$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('exam_py_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Tmp -Force | Out-Null
$Zip = Join-Path $Tmp 'python.zip'
$Ok = $false
foreach ($Source in $Sources) {
    $Url = $Source.Url
    $Name = $Source.Name
    try {
        Write-Step ("正在从 {0} 下载便携 Python（约 11 MB）..." -f $Name)
        if (Test-Path -LiteralPath $Zip) { Remove-Item -LiteralPath $Zip -Force -ErrorAction SilentlyContinue }
        if (Invoke-Download -Url $Url -OutFile $Zip -TimeoutSec 300) {
            if ((Test-Path -LiteralPath $Zip) -and ((Get-Item -LiteralPath $Zip).Length -gt 5000000)) {
                $Ok = $true
                break
            }
        }
    } catch {
        Write-Warn2 ("{0} 下载失败，尝试下一个源..." -f $Name)
    }
}
if (-not $Ok) {
    Write-Err2 '无法下载便携 Python，请检查网络或使用离线部署包。'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$Extract = Join-Path $Tmp 'py'
try {
    Write-Step '正在解压便携 Python...'
    Expand-Archive -LiteralPath $Zip -DestinationPath $Extract -Force
} catch {
    Write-Err2 ('解压失败：' + $_.Exception.Message)
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
if (-not (Test-Path -LiteralPath (Join-Path $Extract 'python.exe'))) {
    Write-Err2 '便携 Python 压缩包结构异常。'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$ToolsDir = Join-Path $PSScriptRoot 'tools'
New-Item -ItemType Directory -Path $ToolsDir -Force | Out-Null
if (Test-Path -LiteralPath $Target) {
    Remove-Item -LiteralPath $Target -Recurse -Force
}
Move-Item -LiteralPath $Extract -Destination $Target
Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
if (-not (Test-Path -LiteralPath $Exe)) {
    Write-Err2 '便携 Python 安装失败。'
    exit 1
}
Write-Ok '便携 Python 已就绪。'
exit 0
