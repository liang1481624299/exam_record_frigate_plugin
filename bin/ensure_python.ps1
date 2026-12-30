# Portable Python bootstrap for Windows (no system install, no admin).
# Tries the official python.org zip first, then falls back to the npmmirror mirror.
$ErrorActionPreference = 'Stop'
$Target = Join-Path $PSScriptRoot 'tools\python'
$Exe = Join-Path $Target 'python.exe'
if (Test-Path -LiteralPath $Exe) { exit 0 }

$Sources = @(
    @{ Name = 'official python.org'; Url = 'https://www.python.org/ftp/python/3.13.5/python-3.13.5-embed-amd64.zip' },
    @{ Name = 'domestic mirror npmmirror'; Url = 'https://registry.npmmirror.com/-/binary/python/3.13.5/python-3.13.5-embed-amd64.zip' }
)
$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('exam_py_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Tmp -Force | Out-Null
$Zip = Join-Path $Tmp 'python.zip'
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
        Write-Host ("[env] Downloading portable Python from {0}..." -f $Name)
        if (Test-Path -LiteralPath $Zip) { Remove-Item -LiteralPath $Zip -Force -ErrorAction SilentlyContinue }
        Invoke-WebRequest -Uri $Url -OutFile $Zip -UseBasicParsing -TimeoutSec 180
        if ((Test-Path -LiteralPath $Zip) -and ((Get-Item -LiteralPath $Zip).Length -gt 5000000)) {
            $Ok = $true
            break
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