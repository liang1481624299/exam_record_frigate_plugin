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
        Write-Host '[env] curl download failed, falling back to PowerShell...'
    }
    try {
        $ProgressPreference = 'Continue'
        Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing -TimeoutSec $TimeoutSec
        return (Test-Path -LiteralPath $OutFile)
    } catch {
        Write-Host ('[env] download failed: ' + $_.Exception.Message)
        return $false
    }
}

$Version = 'v1.23.0'
$Asset = "mediamtx_$($Version)_windows_amd64.zip"
$Sources = @(
    @{ Name = 'GitHub via gh-proxy.org'; Url = "https://gh-proxy.org/https://github.com/bluenviron/mediamtx/releases/download/$Version/$Asset" },
    @{ Name = 'GitHub via gh-proxy.com'; Url = "https://gh-proxy.com/https://github.com/bluenviron/mediamtx/releases/download/$Version/$Asset" },
    @{ Name = 'official GitHub'; Url = "https://github.com/bluenviron/mediamtx/releases/download/$Version/$Asset" }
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
            Invoke-WebRequest -Uri $Url -Method Head -UseBasicParsing -TimeoutSec 10 | Out-Null
            $Reachable = $true
        } catch {
            Write-Host ("[env] {0} unreachable, trying next source..." -f $Name)
        }
        if (-not $Reachable) { continue }
        Write-Host ("[env] Downloading MediaMTX from {0}..." -f $Name)
        if (Test-Path -LiteralPath $Zip) { Remove-Item -LiteralPath $Zip -Force -ErrorAction SilentlyContinue }
        if (Invoke-Download -Url $Url -OutFile $Zip -TimeoutSec 600) {
            if ((Test-Path -LiteralPath $Zip) -and ((Get-Item -LiteralPath $Zip).Length -gt 1000000)) {
                $Ok = $true
                break
            }
        }
    } catch {
        Write-Host ("[env] Download failed from {0}, trying next source..." -f $Name)
    }
}
if (-not $Ok) {
    Write-Host '[env] Cannot download MediaMTX. Check network or use the offline bundle.'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$Extract = Join-Path $Tmp 'mtx'
try {
    Expand-Archive -LiteralPath $Zip -DestinationPath $Extract -Force
} catch {
    Write-Host ('[env] Extract failed: ' + $_.Exception.Message)
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$Bin = Get-ChildItem -LiteralPath $Extract -Recurse -Filter mediamtx.exe -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $Bin) {
    Write-Host '[env] Invalid MediaMTX package (mediamtx.exe not found).'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
Copy-Item -LiteralPath $Bin.FullName -Destination $Exe -Force
Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
if (Test-Path -LiteralPath $Exe) {
    Write-Host '[env] Portable MediaMTX ready.'
    exit 0
}
Write-Host '[env] MediaMTX setup failed.'
exit 1
