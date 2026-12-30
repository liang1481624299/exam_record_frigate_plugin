# Portable MediaMTX bootstrap for Windows (no system install, no admin).
# Tries the official GitHub release first, then falls back to a domestic mirror.
$ErrorActionPreference = 'Stop'
$ToolsDir = Join-Path $PSScriptRoot 'tools'
$Target = Join-Path $ToolsDir 'mediamtx.exe'
if ((Test-Path -LiteralPath $Target) -and ((Get-Item -LiteralPath $Target).Length -gt 1000000)) { exit 0 }

$Version = 'v1.23.0'
$File = "mediamtx_${Version}_windows_amd64.zip"
$Sources = @(
    @{ Name = 'official GitHub'; Url = "https://github.com/bluenviron/mediamtx/releases/download/$Version/$File" },
    @{ Name = 'domestic mirror gh-proxy'; Url = "https://gh-proxy.com/https://github.com/bluenviron/mediamtx/releases/download/$Version/$File" }
)
$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('exam_mediamtx_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Tmp -Force | Out-Null
$Zip = Join-Path $Tmp 'mediamtx.zip'
$Ok = $false
$ProgressPreference = 'SilentlyContinue'
foreach ($Source in $Sources) {
    $Url = $Source.Url
    $Name = $Source.Name
    try {
        $Reachable = $false
        try {
            Invoke-WebRequest -Uri $Url -Method Head -UseBasicParsing -TimeoutSec 8 | Out-Null
            $Reachable = $true
        } catch {
            Write-Host ("[env] {0} unreachable, trying next source..." -f $Name)
        }
        if (-not $Reachable) { continue }
        Write-Host ("[env] Downloading MediaMTX from {0}..." -f $Name)
        if (Test-Path -LiteralPath $Zip) { Remove-Item -LiteralPath $Zip -Force -ErrorAction SilentlyContinue }
        Invoke-WebRequest -Uri $Url -OutFile $Zip -UseBasicParsing -TimeoutSec 300
        if ((Test-Path -LiteralPath $Zip) -and ((Get-Item -LiteralPath $Zip).Length -gt 5000000)) {
            $Ok = $true
            break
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
$Extract = Join-Path $Tmp 'mediamtx'
try {
    Expand-Archive -LiteralPath $Zip -DestinationPath $Extract -Force
} catch {
    Write-Host ('[env] Extract failed: ' + $_.Exception.Message)
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$Src = Get-ChildItem -LiteralPath $Extract -Recurse -Filter 'mediamtx.exe' | Select-Object -First 1
if (-not $Src) {
    Write-Host '[env] Invalid MediaMTX package.'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
New-Item -ItemType Directory -Path $ToolsDir -Force | Out-Null
Copy-Item -LiteralPath $Src.FullName -Destination $Target -Force
Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
if (-not (Test-Path -LiteralPath $Target)) {
    Write-Host '[env] MediaMTX setup failed.'
    exit 1
}
Write-Host '[env] Portable MediaMTX ready.'
exit 0