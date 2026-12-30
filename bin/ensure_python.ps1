# Portable Python bootstrap for Windows (no system install, no admin).
# Tries the official python.org zip first, then falls back to the npmmirror mirror.
# 支持 -Force 强制重新下载（供 tools_bootstrap.py 版本更新调用）。
param([switch]$Force)
$ErrorActionPreference = 'Stop'
$Target = Join-Path $PSScriptRoot 'tools\python'
$Exe = Join-Path $Target 'python.exe'
if ((Test-Path -LiteralPath $Exe) -and -not $Force) { exit 0 }

function Invoke-Download {
    param([string]$Url, [string]$OutFile, [int]$TimeoutSec = 600)
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curl) {
        # curl 原生进度条直接输出到控制台；不重定向 stderr，避免 PS5.1 把进度记录当成错误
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
    @{ Name = 'official python.org'; Url = 'https://www.python.org/ftp/python/3.13.5/python-3.13.5-embed-amd64.zip' },
    @{ Name = 'domestic mirror npmmirror'; Url = 'https://registry.npmmirror.com/-/binary/python/3.13.5/python-3.13.5-embed-amd64.zip' }
)
$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('exam_py_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Tmp -Force | Out-Null
$Zip = Join-Path $Tmp 'python.zip'
$Ok = $false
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
        Write-Host ("[env] Downloading portable Python from {0}..." -f $Name)
        if (Test-Path -LiteralPath $Zip) { Remove-Item -LiteralPath $Zip -Force -ErrorAction SilentlyContinue }
        if (Invoke-Download -Url $Url -OutFile $Zip -TimeoutSec 300) {
            if ((Test-Path -LiteralPath $Zip) -and ((Get-Item -LiteralPath $Zip).Length -gt 5000000)) {
                $Ok = $true
                break
            }
        }
    } catch {
        Write-Host ("[env] Download failed from {0}, trying next source..." -f $Name)
    }
}
if (-not $Ok) {
    Write-Host '[env] Cannot download portable Python. Check network or use the offline bundle.'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$Extract = Join-Path $Tmp 'py'
try {
    Expand-Archive -LiteralPath $Zip -DestinationPath $Extract -Force
} catch {
    Write-Host ('[env] Extract failed: ' + $_.Exception.Message)
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
if (-not (Test-Path -LiteralPath (Join-Path $Extract 'python.exe'))) {
    Write-Host '[env] Invalid Python package.'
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
    Write-Host '[env] Portable Python setup failed.'
    exit 1
}
Write-Host '[env] Portable Python ready.'
exit 0
