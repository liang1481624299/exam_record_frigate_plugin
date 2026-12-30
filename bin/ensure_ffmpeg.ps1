# Portable FFmpeg / FFprobe bootstrap for Windows (no system install, no admin).
# Tries the official gyan.dev build first, then falls back to a domestic mirror.
$ErrorActionPreference = 'Stop'
$ToolsDir = Join-Path $PSScriptRoot 'tools'
$Ffmpeg = Join-Path $ToolsDir 'ffmpeg.exe'
$Ffprobe = Join-Path $ToolsDir 'ffprobe.exe'
if ((Test-Path -LiteralPath $Ffmpeg) -and (Test-Path -LiteralPath $Ffprobe)) { exit 0 }

$Sources = @(
    @{ Name = 'official gyan.dev'; Url = 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip' },
    @{ Name = 'domestic mirror gh-proxy'; Url = 'https://gh-proxy.com/https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip' }
)
$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('exam_ffmpeg_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Tmp -Force | Out-Null
$Zip = Join-Path $Tmp 'ffmpeg.zip'
$Ok = $false
$ProgressPreference = 'SilentlyContinue'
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
        Invoke-WebRequest -Uri $Url -OutFile $Zip -UseBasicParsing -TimeoutSec 900
        if ((Test-Path -LiteralPath $Zip) -and ((Get-Item -LiteralPath $Zip).Length -gt 20000000)) {
            $Ok = $true
            break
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
$Extract = Join-Path $Tmp 'ffmpeg'
try {
    Expand-Archive -LiteralPath $Zip -DestinationPath $Extract -Force
} catch {
    Write-Host ('[env] Extract failed: ' + $_.Exception.Message)
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$SrcFfmpeg = Get-ChildItem -LiteralPath $Extract -Recurse -Filter 'ffmpeg.exe' | Select-Object -First 1
$SrcFfprobe = Get-ChildItem -LiteralPath $Extract -Recurse -Filter 'ffprobe.exe' | Select-Object -First 1
if (-not $SrcFfmpeg -or -not $SrcFfprobe) {
    Write-Host '[env] Invalid FFmpeg package.'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
New-Item -ItemType Directory -Path $ToolsDir -Force | Out-Null
Copy-Item -LiteralPath $SrcFfmpeg.FullName -Destination $Ffmpeg -Force
Copy-Item -LiteralPath $SrcFfprobe.FullName -Destination $Ffprobe -Force
Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
if (-not (Test-Path -LiteralPath $Ffmpeg) -or -not (Test-Path -LiteralPath $Ffprobe)) {
    Write-Host '[env] FFmpeg setup failed.'
    exit 1
}
Write-Host '[env] Portable FFmpeg ready.'
exit 0