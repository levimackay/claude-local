<#
.SYNOPSIS
  Installs llama.cpp (Windows CUDA build) and the Qwen3.6-35B-A3B GGUF model
  into C:\llama. Idempotent: re-running skips anything already present at the
  expected size.

.DESCRIPTION
  Part of the claude-local llama-server backend (see
  docs/superpowers/specs/2026-08-19-llama-server-qwen36-design.md in the
  claude-local repo on the Mac). Does not touch Ollama or any existing
  Ollama models.

  Run over SSH from the Mac as:
    ssh <windows-host> "powershell -ExecutionPolicy Bypass -File C:\llama\install-llama.ps1"

  (copy this whole pc\ directory to the PC first, e.g. with scp or
  `ssh <host> mkdir C:\llama` then `scp -r pc/* <host>:C:\llama\`)

.NOTES
  Requires: PowerShell 5.1+ (ships with Windows 11), internet access,
  nvidia-smi on PATH (installed with the NVIDIA driver).
#>

[CmdletBinding()]
param(
  # Override to force a specific CUDA runtime family if 12.x assets ever
  # disappear from a release. Must match a "win-cuda-<X>-x64.zip" asset.
  [string]$CudaSeries = '12',

  [string]$InstallRoot = 'C:\llama',

  [long]$MinFreeBytes = 30GB
)

$ErrorActionPreference = 'Stop'
# Invoke-WebRequest's progress bar rendering is extremely slow over SSH /
# non-interactive sessions and on large files; disable it.
$ProgressPreference = 'SilentlyContinue'

function Write-Step($msg) {
  Write-Host ""
  Write-Host "== $msg ==" -ForegroundColor Cyan
}

function Get-FileSizeIfExists($path) {
  if (Test-Path -LiteralPath $path -PathType Leaf) {
    return (Get-Item -LiteralPath $path).Length
  }
  return $null
}

# ---------------------------------------------------------------------------
# 0. Preflight: disk space and GPU
# ---------------------------------------------------------------------------
Write-Step "Preflight checks"

$binDir = Join-Path $InstallRoot 'bin'
$modelsDir = Join-Path $InstallRoot 'models'
$logsDir = Join-Path $InstallRoot 'logs'
New-Item -ItemType Directory -Force -Path $binDir, $modelsDir, $logsDir | Out-Null

# InstallRoot may not exist yet on a fresh box, so resolve the drive from the
# string path directly rather than requiring the folder to already be there.
$driveLetter = [System.IO.Path]::GetPathRoot($InstallRoot)
$driveLetterOnly = $driveLetter.TrimEnd('\').TrimEnd(':')
$disk = Get-PSDrive -Name $driveLetterOnly
$freeBytes = $disk.Free
$freeGB = [math]::Round($freeBytes / 1GB, 1)
Write-Host "Free space on $driveLetter : $freeGB GB"
if ($freeBytes -lt $MinFreeBytes) {
  Write-Error "Only $freeGB GB free on $driveLetter, need at least $([math]::Round($MinFreeBytes/1GB,0)) GB. Aborting before any download."
  exit 1
}

$nvidiaSmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if (-not $nvidiaSmi) {
  Write-Error "nvidia-smi not found on PATH. Install/verify the NVIDIA driver before continuing."
  exit 1
}
$gpuInfo = & nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
Write-Host "GPU: $gpuInfo"

# ---------------------------------------------------------------------------
# 1. llama.cpp Windows CUDA build
# ---------------------------------------------------------------------------
Write-Step "Resolving latest llama.cpp release"

# Asset naming as of build b10502 (verified 2026-08-19 against
# https://api.github.com/repos/ggml-org/llama.cpp/releases/latest):
#   llama-b<BUILD>-bin-win-cuda-<CUDA_MAJOR>.<CUDA_MINOR>-x64.zip   (main binaries)
#   cudart-llama-bin-win-cuda-<CUDA_MAJOR>.<CUDA_MINOR>-x64.zip     (CUDA runtime DLLs)
# Recent releases ship both a 12.x and a 13.x CUDA build. We pick 12.x by
# default (broader driver compatibility); override with -CudaSeries 13 if
# the installed NVIDIA driver requires it (check with nvidia-smi's
# "CUDA Version" field in the header).
$binAssetRegex = "^llama-b(\d+)-bin-win-cuda-$([regex]::Escape($CudaSeries))\.(\d+)-x64\.zip$"
$cudartAssetRegex = "^cudart-llama-bin-win-cuda-$([regex]::Escape($CudaSeries))\.(\d+)-x64\.zip$"

$releaseUrl = 'https://api.github.com/repos/ggml-org/llama.cpp/releases/latest'
$headers = @{ 'User-Agent' = 'claude-local-install-script' }
$release = Invoke-RestMethod -Uri $releaseUrl -Headers $headers

$binAsset = $release.assets |
  Where-Object { $_.name -match $binAssetRegex } |
  Sort-Object { [int]([regex]::Match($_.name, $binAssetRegex).Groups[2].Value) } -Descending |
  Select-Object -First 1

$cudartAsset = $release.assets |
  Where-Object { $_.name -match $cudartAssetRegex } |
  Sort-Object { [int]([regex]::Match($_.name, $cudartAssetRegex).Groups[2].Value) } -Descending |
  Select-Object -First 1

if (-not $binAsset) {
  Write-Error "No asset matching '$binAssetRegex' found in release $($release.tag_name). Asset names may have changed upstream; check https://github.com/ggml-org/llama.cpp/releases manually."
  exit 1
}

Write-Host "Release: $($release.tag_name)"
Write-Host "Bin asset: $($binAsset.name) ($([math]::Round($binAsset.size/1MB,1)) MB)"
if ($cudartAsset) {
  Write-Host "Cudart asset: $($cudartAsset.name) ($([math]::Round($cudartAsset.size/1MB,1)) MB)"
} else {
  Write-Host "No separate cudart zip in this release (runtime DLLs may already be bundled in the bin zip)."
}

$downloadDir = Join-Path $env:TEMP 'llama-install'
New-Item -ItemType Directory -Force -Path $downloadDir | Out-Null

function Get-AssetIfNeeded($asset, $destZip) {
  $existing = Get-FileSizeIfExists $destZip
  if ($existing -eq $asset.size) {
    Write-Host "  already have $($asset.name) ($existing bytes), skipping download"
    return
  }
  Write-Host "  downloading $($asset.name) ..."
  Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $destZip -Headers $headers
}

$binZip = Join-Path $downloadDir $binAsset.name
Get-AssetIfNeeded -asset $binAsset -destZip $binZip

Write-Host "Extracting $($binAsset.name) to $binDir"
Expand-Archive -Path $binZip -DestinationPath $binDir -Force

if ($cudartAsset) {
  $cudartZip = Join-Path $downloadDir $cudartAsset.name
  Get-AssetIfNeeded -asset $cudartAsset -destZip $cudartZip
  Write-Host "Extracting $($cudartAsset.name) to $binDir"
  Expand-Archive -Path $cudartZip -DestinationPath $binDir -Force
}

# Some releases nest the extracted files under a subfolder (e.g. build\bin).
# Flatten so llama-server.exe ends up directly in C:\llama\bin.
$nestedServer = Get-ChildItem -Path $binDir -Recurse -Filter 'llama-server.exe' -ErrorAction SilentlyContinue |
  Select-Object -First 1
if ($nestedServer -and $nestedServer.DirectoryName -ne $binDir) {
  Write-Host "Flattening nested archive layout from $($nestedServer.DirectoryName)"
  Get-ChildItem -Path $nestedServer.DirectoryName -File | ForEach-Object {
    Move-Item -LiteralPath $_.FullName -Destination $binDir -Force
  }
}

# ---------------------------------------------------------------------------
# 2. Qwen3.6-35B-A3B GGUF model
# ---------------------------------------------------------------------------
Write-Step "Downloading Qwen3.6-35B-A3B GGUF"

# Verified 2026-08-19 against
# https://huggingface.co/api/models/unsloth/Qwen3.6-35B-A3B-GGUF/tree/main
# This is a single file, not sharded:
#   Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf   22,360,456,160 bytes (~20.8 GiB)
# If unsloth ever removes this quant, the fallback is bartowski's
# Qwen3.6-35B-A3B-GGUF repo, Q4_K_M quant -- check
# https://huggingface.co/bartowski/Qwen3.6-35B-A3B-GGUF and update the
# variables below plus pc/README.md.
$modelRepo = 'unsloth/Qwen3.6-35B-A3B-GGUF'
$modelFile = 'Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf'
$modelExpectedSize = 22360456160
$modelUrl = "https://huggingface.co/$modelRepo/resolve/main/$modelFile"

$modelPath = Join-Path $modelsDir $modelFile
$existingModelSize = Get-FileSizeIfExists $modelPath
if ($existingModelSize -eq $modelExpectedSize) {
  Write-Host "$modelFile already present at expected size ($modelExpectedSize bytes), skipping download"
} else {
  if ($existingModelSize) {
    Write-Host "$modelFile exists but size ($existingModelSize) does not match expected ($modelExpectedSize); re-downloading"
  }
  Write-Host "Downloading $modelFile from $modelRepo (~$([math]::Round($modelExpectedSize/1GB,1)) GB, this will take a while)..."
  # curl.exe ships with Windows 10+. It streams to disk, resumes partial
  # downloads (-C -) and retries, which Invoke-WebRequest does not do well
  # on a 21 GB file.
  & curl.exe -L --fail --retry 5 --retry-delay 10 -C - -o $modelPath $modelUrl
  if ($LASTEXITCODE -ne 0) {
    Write-Error "curl.exe failed downloading $modelUrl (exit $LASTEXITCODE). Re-run to resume."
    exit 1
  }
  $finalSize = (Get-Item -LiteralPath $modelPath).Length
  if ($finalSize -ne $modelExpectedSize) {
    Write-Warning "Downloaded size ($finalSize) does not match the recorded expected size ($modelExpectedSize). The file on Hugging Face may have changed -- verify before relying on it, but this is not necessarily fatal."
  }
}

# ---------------------------------------------------------------------------
# 3. Verify
# ---------------------------------------------------------------------------
Write-Step "Verifying install"

$serverExe = Join-Path $binDir 'llama-server.exe'
if (-not (Test-Path -LiteralPath $serverExe)) {
  Write-Error "llama-server.exe not found in $binDir after extraction. Check the zip layout changed upstream."
  exit 1
}

Write-Host "llama-server.exe: $serverExe"
& $serverExe --version

Write-Host ""
Write-Host "Model: $modelPath"
Write-Host "Install complete." -ForegroundColor Green
