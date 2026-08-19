<#
.SYNOPSIS
  Installs llama.cpp (Windows Vulkan build) and the Qwen3.6-35B-A3B GGUF
  model into C:\llama. Idempotent: re-running skips anything already
  present at the expected size.

.DESCRIPTION
  Part of the claude-local llama-server backend (see
  docs/superpowers/specs/2026-08-19-llama-server-qwen36-design.md in the
  claude-local repo on the Mac). Does not touch Ollama or any existing
  Ollama models.

  Target GPU is AMD (Radeon RX 9060 XT, RDNA4), not NVIDIA -- there is no
  CUDA on this machine. The Vulkan build is the default and works on any
  GPU with a Vulkan driver, AMD included. See pc/README.md for the
  optional ROCm/HIP path, which is faster on this GPU but less proven.

  Run over SSH from the Mac as:
    ssh <windows-host> "powershell -ExecutionPolicy Bypass -File C:\llama\install-llama.ps1"

  (copy this whole pc\ directory to the PC first, e.g. with scp or
  `ssh <host> mkdir C:\llama` then `scp -r pc/* <host>:C:\llama\`)

.NOTES
  Requires: PowerShell 5.1+ (ships with Windows 11), internet access.
  Written for PowerShell 5.1 compatibility: no ternary operator, no ??
  null-coalescing operator, no -Parallel.
#>

[CmdletBinding()]
param(
  # Use the plain CPU-only Windows build instead of Vulkan. Fallback for
  # when the Vulkan runtime is missing or misbehaves on this GPU/driver.
  [switch]$CpuOnly,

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
# 0. Preflight: disk space, GPU, Vulkan runtime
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

# No nvidia-smi on this machine -- the GPU is AMD. Use WMI/CIM instead, which
# works for any vendor. This is informational only; we never fail the
# install based on what it reports.
Write-Host "GPU(s) detected:"
Get-CimInstance Win32_VideoController | Select-Object Name, DriverVersion | Format-Table -AutoSize | Out-String | Write-Host

if (-not $CpuOnly) {
  $vulkanDll = 'C:\Windows\System32\vulkan-1.dll'
  if (-not (Test-Path -LiteralPath $vulkanDll)) {
    Write-Error "Vulkan runtime not found ($vulkanDll missing). The Vulkan build of llama-server will not run without it. Update the AMD Adrenalin driver (it ships the Vulkan runtime), or re-run this script with -CpuOnly to install the CPU-only build instead."
    exit 1
  }
  Write-Host "Vulkan runtime found: $vulkanDll"
}

# ---------------------------------------------------------------------------
# 1. llama.cpp Windows build (Vulkan by default, CPU-only with -CpuOnly)
# ---------------------------------------------------------------------------
Write-Step "Resolving latest llama.cpp release"

# Asset naming as of build b10502 (verified 2026-08-19 against
# https://api.github.com/repos/ggml-org/llama.cpp/releases/latest):
#   llama-b<BUILD>-bin-win-vulkan-x64.zip   (Vulkan build, works on any GPU
#                                             vendor with a Vulkan driver)
#   llama-b<BUILD>-bin-win-cpu-x64.zip      (CPU-only build, -CpuOnly)
# No cudart-equivalent download is needed for either: the Vulkan build
# links against the system Vulkan loader (vulkan-1.dll, checked above,
# shipped by the GPU driver) rather than a redistributable runtime zip.
if ($CpuOnly) {
  $binAssetRegex = '^llama-b(\d+)-bin-win-cpu-x64\.zip$'
} else {
  $binAssetRegex = '^llama-b(\d+)-bin-win-vulkan-x64\.zip$'
}

$releaseUrl = 'https://api.github.com/repos/ggml-org/llama.cpp/releases/latest'
$headers = @{ 'User-Agent' = 'claude-local-install-script' }
$release = Invoke-RestMethod -Uri $releaseUrl -Headers $headers

$binAsset = $release.assets |
  Where-Object { $_.name -match $binAssetRegex } |
  Select-Object -First 1

if (-not $binAsset) {
  Write-Error "No asset matching '$binAssetRegex' found in release $($release.tag_name). Asset names may have changed upstream; check https://github.com/ggml-org/llama.cpp/releases manually."
  exit 1
}

Write-Host "Release: $($release.tag_name)"
Write-Host "Bin asset: $($binAsset.name) ($([math]::Round($binAsset.size/1MB,1)) MB)"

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
