# Prepare the pinned portable build interpreter in a caller-owned directory.
param(
    [string]$ArchivePath,
    [string]$ToolchainRoot = (Join-Path $env:RUNNER_TEMP "moonanchor-python")
)
$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force $ToolchainRoot | Out-Null
$python = Join-Path $ToolchainRoot "python"
if (Test-Path $python) { throw "Python toolchain directory already exists" }
if (-not $ArchivePath) {
    $ArchivePath = Join-Path $ToolchainRoot "python.tar.gz"
    $url = "https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.12.16%2B20261201-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
    Invoke-WebRequest -UseBasicParsing $url -OutFile $ArchivePath
}
$hash = (Get-FileHash -LiteralPath $ArchivePath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($hash -ne "952f83b16f7e8023bac5e1c48dba9e4c1b9a14d63341eb5433c05869093acb97") {
    throw "Python archive checksum mismatch"
}
tar -xzf $ArchivePath -C $ToolchainRoot
if ($LASTEXITCODE -ne 0) { throw "Python extraction failed" }
& "$python\python.exe" -c "import sys,struct; assert sys.version_info[:3] == (3,12,16) and struct.calcsize('P') == 8"
if ($LASTEXITCODE -ne 0) { throw "Unexpected Python runtime" }
if ($env:GITHUB_PATH) { Add-Content -Path $env:GITHUB_PATH -Value $python }
Write-Output "Prepared pinned Python at $python"
