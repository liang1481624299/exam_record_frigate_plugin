# Portable Git bootstrap for Windows (MinGit, no system install, no admin).
# 优先国内高校镜像与 GitHub 加速源，官方源仅作为最后兜底。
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

$Version = '2.56.1.2'
$Sources = @(
    @{ Name = '清华 TUNA 镜像'; Url = "https://mirrors.tuna.tsinghua.edu.cn/github-release/git-for-windows/git/LatestRelease/MinGit-$Version-64-bit.zip" },
    @{ Name = '南大 NJU 镜像'; Url = "https://mirror.nju.edu.cn/github-release/git-for-windows/git/LatestRelease/MinGit-$Version-64-bit.zip" },
    @{ Name = '北外 BFSU 镜像'; Url = "https://mirrors.bfsu.edu.cn/github-release/git-for-windows/git/LatestRelease/MinGit-$Version-64-bit.zip" },
    @{ Name = '国内加速 gh-proxy.org'; Url = "https://gh-proxy.org/https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/MinGit-$Version-64-bit.zip" },
    @{ Name = '国内加速 gh-proxy.com'; Url = "https://gh-proxy.com/https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/MinGit-$Version-64-bit.zip" },
    @{ Name = '国内加速 ghproxy.net'; Url = "https://ghproxy.net/https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/MinGit-$Version-64-bit.zip" },
    @{ Name = '国内加速 ghfast.top'; Url = "https://ghfast.top/https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/MinGit-$Version-64-bit.zip" },
    @{ Name = 'GitHub 官方源'; Url = "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/MinGit-$Version-64-bit.zip" }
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
            $hdr = @{ Uri = $Url; Method = 'Head'; UseBasicParsing = $true; TimeoutSec = 8 }
            $px = if ($env:HTTPS_PROXY) { $env:HTTPS_PROXY } elseif ($env:HTTP_PROXY) { $env:HTTP_PROXY } else { '' }
            if ($px) { $hdr.Proxy = $px }
            Invoke-WebRequest @hdr | Out-Null
            $Reachable = $true
        } catch {
            Write-Host ("  · {0} 不可达，尝试下一个源…" -f $Name)
        }
        if (-not $Reachable) { continue }
        Write-Host ("  ◆ 正在从 {0} 下载便携 Git（MinGit）…" -f $Name)
        if (Test-Path -LiteralPath $Zip) { Remove-Item -LiteralPath $Zip -Force -ErrorAction SilentlyContinue }
        if (-not (Invoke-Download -Url $Url -OutFile $Zip -TimeoutSec 300)) { continue }
        if (Test-Path -LiteralPath $Zip) {
            $Len = (Get-Item -LiteralPath $Zip).Length
            $Hash = (Get-FileHash -LiteralPath $Zip -Algorithm SHA256).Hash.ToLowerInvariant()
            Write-Host ("  ✔ MinGit 下载完成：{0:N1} MB，SHA-256 {1}…" -f ($Len / 1MB), $Hash.Substring(0, 12))
            if ($Hash -eq $ExpectedSha256) { $Ok = $true; break }
            Write-Host '  ▲ 校验失败，尝试下一个源…'
        }
    } catch {
        Write-Host ("  ▲ {0} 下载失败，尝试下一个源…" -f $Name)
    }
}
if (-not $Ok) {
    Write-Host '  ✖ 无法下载便携 Git，请检查网络或使用离线部署包。'
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit 1
}
$Extract = Join-Path $Tmp 'git'
try {
    Expand-Archive -LiteralPath $Zip -DestinationPath $Extract -Force
} catch {
    Write-Host ('  ✖ 解压失败：' + $_.Exception.Message)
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
    Write-Host '  ✖ MinGit 压缩包结构异常。'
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
    Write-Host '  ✖ 便携 Git 安装失败。'
    exit 1
}
Write-Host '  ✔ 便携 Git 已就绪。'
exit 0
