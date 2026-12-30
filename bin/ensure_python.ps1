# Portable Python bootstrap for Windows (no system install, no admin).
# Downloads the official embeddable Python zip into bin\tools\python on first run.
$ErrorActionPreference = 'Stop'
$Target = Join-Path $PSScriptRoot 'tools\python'
$Exe = Join-Path $Target 'python.exe'
if (Test-Path -LiteralPath $Exe) { exit 0 }

$Urls = @(
    'https://registry.npmmirror.com/-/binary/python/3.13.5/python-3.13.5-embed-amd64.zip',
    'https://www.python.org/ftp/python/3.13.5/python-3.13.5-embed-amd64.zip'
)
$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('exam_py_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Tmp -Force | Out-Null
$Zip = Join-Path $Tmp 'python.zip'
$Ok = $false
$ProgressPreference = 'SilentlyContinue'
foreach ($Url in $Urls) {
    try {
        Write-Host '[env] Downloading portable Python...'
        Invoke-WebRequest -Uri $Url -OutFile $Zip -UseBasicParsing -TimeoutSec 120
        if ((Test-Path -LiteralPath $Zip) -and ((Get-Item -LiteralPath $Zip).Length -gt 5000000)) {
            $Ok = $true
            break
        }
    } catch {
        Write-Host ("[env] Download failed: " + $Url)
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