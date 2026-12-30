# Portable FFmpeg/ffprobe bootstrap for Windows（仅兼容入口；主流程由 Python 统一处理）。
# 优先 npmmirror 国内高速镜像（单文件 gzip），失败再走 CDN，避免 gyan.dev 慢速/解压结构问题。
param([switch]$Force)
$ErrorActionPreference = 'Stop'
$ToolsDir = Join-Path $PSScriptRoot 'tools'
New-Item -ItemType Directory -Path $ToolsDir -Force | Out-Null

function Write-Step([string]$Msg) { Write-Host ('  ◆ ' + $Msg) -ForegroundColor Cyan }
function Write-Ok([string]$Msg) { Write-Host ('  ✔ ' + $Msg) -ForegroundColor Green }
function Write-Warn2([string]$Msg) { Write-Host ('  ▲ ' + $Msg) -ForegroundColor Yellow }
function Write-Err2([string]$Msg) { Write-Host ('  ✖ ' + $Msg) -ForegroundColor Red }

function Expand-GzipFile([string]$GzPath, [string]$OutPath) {
    $in = [System.IO.File]::OpenRead($GzPath)
    try {
        $gz = New-Object System.IO.Compression.GZipStream($in, [System.IO.Compression.CompressionMode]::Decompress)
        $out = [System.IO.File]::Create($OutPath)
        try { $gz.CopyTo($out) } finally { $out.Dispose(); $gz.Dispose() }
    } finally { $in.Dispose() }
}

function Get-File([string]$Name) {
    $target = Join-Path $ToolsDir $Name
    if ((Test-Path -LiteralPath $target) -and -not $Force) { return $true }
    $fname = "$Name-win32-x64.gz"
    $sources = @(
        @{ Name = 'npmmirror 国内镜像'; Url = "https://registry.npmmirror.com/-/binary/ffmpeg-static/b6.1.1/$fname" },
        @{ Name = 'npmmirror CDN'; Url = "https://cdn.npmmirror.com/binaries/ffmpeg-static/b6.1.1/$fname" }
    )
    $tmp = Join-Path $ToolsDir ('.dl_' + $fname)
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    foreach ($s in $sources) {
        try {
            Write-Step ("正在从 {0} 下载 {1}..." -f $s.Name, $Name)
            if ($curl) {
                & curl.exe -L --fail --retry 2 --connect-timeout 10 --progress-bar -o $tmp $s.Url
                if ($LASTEXITCODE -ne 0) { throw 'curl 下载失败' }
            } else {
                $ProgressPreference = 'Continue'
                $iwr = @{ Uri = $s.Url; OutFile = $tmp; UseBasicParsing = $true; TimeoutSec = 300 }
                $px = if ($env:HTTPS_PROXY) { $env:HTTPS_PROXY } elseif ($env:HTTP_PROXY) { $env:HTTP_PROXY } else { '' }
                if ($px) { $iwr.Proxy = $px }
                Invoke-WebRequest @iwr
            }
            Expand-GzipFile $tmp $target
            Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
            if ((Test-Path -LiteralPath $target) -and ((Get-Item -LiteralPath $target).Length -gt 50000)) {
                Write-Ok ("{0} 已就绪" -f $Name)
                return $true
            }
        } catch {
            Write-Warn2 ("{0} 失败：{1}" -f $s.Name, $_.Exception.Message)
            Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
        }
    }
    return $false
}

$ok1 = Get-File 'ffmpeg.exe'
$ok2 = Get-File 'ffprobe.exe'
if (-not ($ok1 -and $ok2)) {
    Write-Err2 'FFmpeg/ffprobe 未就绪，请检查网络后重试。'
    exit 1
}
exit 0
