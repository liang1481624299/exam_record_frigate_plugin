# Portable Git bootstrap for Windows (MinGit, no system install, no admin).
# Tries the official GitHub release first, then falls back to domestic mirrors.
# 支持 -Force 强制重新下载（供 tools_bootstrap.py 版本更新调用）。
param([switch]$Force)
$ErrorActionPreference = 'Stop'
$Target = Join-Path $PSScriptRoot 'tools\git'
function Test-MinGit([string]$Root) {
    return (Test-Path -LiteralPath (Join-Path $Root 'cmd\git.exe'))
}
if ((Test-MinGit $Target) -and -not $Force) { exit 0 }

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

$Version = '2.56.1.2'
$Sources = @(
    @{ Name = 'official GitHub'; Url = "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/MinGit-$Version-64-bit.zip" },
    @{ Name = 'domestic mirror TUNA'; Url = "https://mirrors.tuna.tsinghua.edu.cn/github-release/git-for-windows/git/LatestRelease/MinGit-$Version-64-bit.zip" },
    @{ Name = 'domestic mirror NJU'; Url = "https://mirror.nju.edu.cn/github-release/git-for-windows/git/LatestRelease/MinGit-$Version-64-bit.zip" },
    @{ Name = 'domestic mirror BFSU'; Url = "https://mirrors.bfsu.edu.cn/github-release/git-for-windows/git/LatestRelease/MinGit-$Version-64-bit.zip" }
)
$ExpectedSha256 = 'e9a9cad9be796c049d2bf709aadb728d85615011675b8e0c67548bda66f30d28'
$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('exam_git_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Tmp -Force | Out-Null
$Zip = Join-Path $Tmp 'mingit.zip'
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
        Write-Host ("[env] Downloading portable Git (MinGit) from {0}..." -f $Name)
        if (Test-Path -LiteralPath $Zip) { Remove-Item -LiteralPath $Zip -Force -ErrorAction SilentlyContinue }
        if (-not (Invoke-Download -Url $Url -OutFile $Zip -TimeoutSec 300)) { continue }
        if (Test-Path -LiteralPath $Zip) {
            $Len = (Get-Item -LiteralPath $Zip).Length
            $Hash = (Get-FileHash -LiteralPath $Zip -Algorithm SHA256).Hash.ToLowerInvariant()
            Write-Host ("[env] MinGit downloaded: {0:N1} MB, sha256={1}" -f ($Len / 1MB), $Hash)
            if ($Hash -eq $ExpectedSha256) { $Ok = $true; break }
            Write-Host '[env] Checksum mismatch, trying next mirror...'
        }
    } catch {
        Write-Host ("[env] Download failed from {0}, trying next source..." -f $Name)
    }
}
if (-not $Ok) {
    Write-Host '[env] Cannot download portable Git. Check network or use the offline bundle.'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$Extract = Join-Path $Tmp 'git'
try {
    Expand-Archive -LiteralPath $Zip -DestinationPath $Extract -Force
} catch {
    Write-Host ('[env] Extract failed: ' + $_.Exception.Message)
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$Src = $null
if (Test-MinGit $Extract) {
    $Src = $Extract
} else {
    foreach ($D in Get-ChildItem -LiteralPath $Extract -Directory) {
        if (Test-MinGit $D.FullName) { $Src = $D.FullName; break }
    }
}
if (-not $Src) {
    Write-Host '[env] Invalid MinGit package.'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$ToolsDir = Join-Path $PSScriptRoot 'tools'
New-Item -ItemType Directory -Path $ToolsDir -Force | Out-Null
if (Test-Path -LiteralPath $Target) {
    Remove-Item -LiteralPath $Target -Recurse -Force
}
Move-Item -LiteralPath $Src -Destination $Target
Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
if (-not (Test-MinGit $Target)) {
    Write-Host '[env] Portable Git setup failed.'
    exit 1
}
Write-Host '[env] Portable Git ready.'
exit 0
