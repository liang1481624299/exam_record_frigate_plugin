# Portable FFmpeg bootstrap for Windows (ffmpeg.exe + ffprobe.exe, no install, no admin).
# 支持 -Force 强制重新下载（供 tools_bootstrap.py 版本更新调用）。
param([switch]$Force)
$ErrorActionPreference = 'Stop'
$FfmpegExe = Join-Path $PSScriptRoot 'tools\ffmpeg.exe'
$FfprobeExe = Join-Path $PSScriptRoot 'tools\ffprobe.exe'
if ((Test-Path -LiteralPath $FfmpegExe) -and (Test-Path -LiteralPath $FfprobeExe) -and -not $Force) { exit 0 }

function Invoke-Download {
    param([string]$Url, [string]$OutFile, [int]$TimeoutSec = 900)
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

$Sources = @(
    @{ Name = 'official gyan.dev'; Url = 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip' },
    @{ Name = 'GitHub BtbN via gh-proxy'; Url = 'https://gh-proxy.com/https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip' }
)
$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('exam_ffmpeg_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Tmp -Force | Out-Null
$Zip = Join-Path $Tmp 'ffmpeg.zip'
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
        Write-Host ("[env] Downloading FFmpeg from {0} (approx. 100-200 MB)..." -f $Name)
        if (Test-Path -LiteralPath $Zip) { Remove-Item -LiteralPath $Zip -Force -ErrorAction SilentlyContinue }
        if (Invoke-Download -Url $Url -OutFile $Zip -TimeoutSec 1200) {
            if ((Test-Path -LiteralPath $Zip) -and ((Get-Item -LiteralPath $Zip).Length -gt 20000000)) {
                $Ok = $true
                break
            }
        }
    } catch {
        Write-Host ("[env] Download failed from {0}, trying next source..." -f $Name)
    }
}
if (-not $Ok) {
    Write-Host '[env] Cannot download FFmpeg. Check network or use the offline bundle.'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$Extract = Join-Path $Tmp 'ff'
try {
    Expand-Archive -LiteralPath $Zip -DestinationPath $Extract -Force
} catch {
    Write-Host ('[env] Extract failed: ' + $_.Exception.Message)
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$Ffmpeg = Get-ChildItem -LiteralPath $Extract -Recurse -Filter ffmpeg.exe -ErrorAction SilentlyContinue | Select-Object -First 1
$Ffprobe = Get-ChildItem -LiteralPath $Extract -Recurse -Filter ffprobe.exe -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $Ffmpeg -or -not $Ffprobe) {
    Write-Host '[env] Invalid FFmpeg package (ffmpeg.exe/ffprobe.exe not found).'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
Copy-Item -LiteralPath $Ffmpeg.FullName -Destination $FfmpegExe -Force
Copy-Item -LiteralPath $Ffprobe.FullName -Destination $FfprobeExe -Force
Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
if ((Test-Path -LiteralPath $FfmpegExe) -and (Test-Path -LiteralPath $FfprobeExe)) {
    Write-Host '[env] Portable FFmpeg ready.'
    exit 0
}
Write-Host '[env] FFmpeg setup failed.'
exit 1
