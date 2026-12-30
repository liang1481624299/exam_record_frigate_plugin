# Portable MediaMTX bootstrap for Windows (RTSP server, no install, no admin).
# 支持 -Force 强制重新下载（供 tools_bootstrap.py 版本更新调用）。
param([switch]$Force)
$ErrorActionPreference = 'Stop'
$Exe = Join-Path $PSScriptRoot 'tools\mediamtx.exe'
if ((Test-Path -LiteralPath $Exe) -and -not $Force) { exit 0 }

function Invoke-Download {
    param([string]$Url, [string]$OutFile, [int]$TimeoutSec = 600)
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curl) {
        & curl.exe -L --fail --retry 2 --connect-timeout 10 --progress-bar -o $OutFile $Url
        if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $OutFile)) { return $true }
        Write-Host '  ▲ curl 下载失败，回退 PowerShell 下载…'
    }
    try {
        $ProgressPreference = 'Continue'
        $iwr = @{ Uri = $Url; OutFile = $OutFile; UseBasicParsing = $true; TimeoutSec = $TimeoutSec }
        $px = if ($env:HTTPS_PROXY) { $env:HTTPS_PROXY } elseif ($env:HTTP_PROXY) { $env:HTTP_PROXY } else { '' }
        if ($px) { $iwr.Proxy = $px }
        Invoke-WebRequest @iwr
        return (Test-Path -LiteralPath $OutFile)
    } catch {
        Write-Host ('  ▲ 下载失败：' + $_.Exception.Message)
        return $false
    }
}

$Version = 'v1.23.0'
$Asset = "mediamtx_$($Version)_windows_amd64.zip"
$Sources = @(
    @{ Name = '国内加速 gh-proxy.org'; Url = "https://gh-proxy.org/https://github.com/bluenviron/mediamtx/releases/download/$Version/$Asset" },
    @{ Name = '国内加速 gh-proxy.com'; Url = "https://gh-proxy.com/https://github.com/bluenviron/mediamtx/releases/download/$Version/$Asset" },
    @{ Name = '国内加速 ghproxy.net'; Url = "https://ghproxy.net/https://github.com/bluenviron/mediamtx/releases/download/$Version/$Asset" },
    @{ Name = '国内加速 ghfast.top'; Url = "https://ghfast.top/https://github.com/bluenviron/mediamtx/releases/download/$Version/$Asset" },
    @{ Name = 'GitHub 官方源'; Url = "https://github.com/bluenviron/mediamtx/releases/download/$Version/$Asset" }
)
$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('exam_mtx_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Tmp -Force | Out-Null
$Zip = Join-Path $Tmp 'mediamtx.zip'
$Ok = $false
foreach ($Source in $Sources) {
    $Url = $Source.Url
    $Name = $Source.Name
    try {
        $Reachable = $false
        try {
            $hdr = @{ Uri = $Url; Method = 'Head'; UseBasicParsing = $true; TimeoutSec = 10 }
            $px = if ($env:HTTPS_PROXY) { $env:HTTPS_PROXY } elseif ($env:HTTP_PROXY) { $env:HTTP_PROXY } else { '' }
            if ($px) { $hdr.Proxy = $px }
            Invoke-WebRequest @hdr | Out-Null
            $Reachable = $true
        } catch {
            Write-Host ("  · {0} 不可达，尝试下一个源…" -f $Name)
        }
        if (-not $Reachable) { continue }
        Write-Host ("  ◆ 正在从 {0} 下载 MediaMTX…" -f $Name)
        if (Test-Path -LiteralPath $Zip) { Remove-Item -LiteralPath $Zip -Force -ErrorAction SilentlyContinue }
        if (Invoke-Download -Url $Url -OutFile $Zip -TimeoutSec 600) {
            if ((Test-Path -LiteralPath $Zip) -and ((Get-Item -LiteralPath $Zip).Length -gt 1000000)) {
                $Ok = $true
                break
            }
        }
    } catch {
        Write-Host ("  ▲ {0} 下载失败，尝试下一个源…" -f $Name)
    }
}
if (-not $Ok) {
    Write-Host '  ✖ 无法下载 MediaMTX，请检查网络或使用离线部署包。'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$Extract = Join-Path $Tmp 'mtx'
try {
    Expand-Archive -LiteralPath $Zip -DestinationPath $Extract -Force
} catch {
    Write-Host ('  ✖ 解压失败：' + $_.Exception.Message)
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$Bin = Get-ChildItem -LiteralPath $Extract -Recurse -Filter mediamtx.exe -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $Bin) {
    Write-Host '  ✖ MediaMTX 压缩包异常（未找到 mediamtx.exe）。'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
Copy-Item -LiteralPath $Bin.FullName -Destination $Exe -Force
Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
if (Test-Path -LiteralPath $Exe) {
    Write-Host '  ✔ 便携 MediaMTX 已就绪。'
    exit 0
}
Write-Host '  ✖ MediaMTX 安装失败。'
exit 1
