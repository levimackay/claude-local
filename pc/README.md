# pc/ - Windows llama-server install scripts

These scripts set up `llama-server` (llama.cpp) on the gaming PC as the
backend for claude-local, running Qwen3.6-35B-A3B. They are managed from the
Mac over SSH. Ollama stays installed and untouched; only one of llama-server
or Ollama can hold the GPU at a time, and the launch script asks Ollama to
unload its model before starting.

Background and the reasoning behind the model and flag choices: see
`docs/superpowers/specs/2026-08-19-llama-server-qwen36-design.md` in this
repo.

## Prerequisites on the PC (not scripted here)

- Windows OpenSSH Server enabled and `sshd` service set to Automatic.
- The Mac's public key in the target account's `authorized_keys` (or
  `C:\ProgramData\ssh\administrators_authorized_keys` if using an admin
  account for SSH).
- About 30 GB free disk space.
- NVIDIA driver installed (`nvidia-smi` on PATH).

None of that is handled by these scripts. If SSH is not reachable yet, that
is a prerequisite gap, not a bug in these files.

## Running the scripts, in order

Copy this directory to the PC first (from the Mac):

```
ssh <windows-host> "mkdir C:\llama" 2>$null
scp -r pc/* <windows-host>:C:\llama\
```

Then, over SSH, in order:

1. Install llama.cpp and download the model:

   ```
   ssh <windows-host> "powershell -ExecutionPolicy Bypass -File C:\llama\install-llama.ps1"
   ```

   Idempotent. Checks free disk space (fails loudly if under 30 GB before
   downloading anything), prints GPU name and VRAM, downloads the latest
   llama.cpp Windows CUDA release and the Qwen3.6-35B-A3B GGUF, and prints
   `llama-server --version` at the end. Re-running skips any file that
   already exists at the expected size.

2. Register the scheduled task and firewall rule (needs an elevated /
   Administrator PowerShell session on the PC side):

   ```
   ssh <windows-host> "powershell -ExecutionPolicy Bypass -File C:\llama\register-task.ps1"
   ```

   Idempotent: unregisters and re-creates the task and firewall rule if they
   already exist. The task starts at next logon; to start it immediately
   without logging off:

   ```
   ssh <windows-host> "powershell -Command \"Start-ScheduledTask -TaskName llama-server\""
   ```

   Or just run `run-qwen36.cmd` directly once, to test before relying on the
   scheduled task:

   ```
   ssh <windows-host> "C:\llama\run-qwen36.cmd"
   ```

   (this call blocks for as long as the server runs; use `status.ps1` from a
   second SSH session, or background it on the Windows side, to check on it)

3. Check status any time:

   ```
   ssh <windows-host> "powershell -ExecutionPolicy Bypass -File C:\llama\status.ps1"
   ```

   Prints GPU memory use, whether port 8080 is listening, the last 20 lines
   of the server log, and a live `/health` check against
   `http://100.68.16.117:8080/health`.

## What to tune

`--n-cpu-moe` controls how many mixture-of-experts layers stay resident in
system RAM vs. VRAM. Lower values push more onto the GPU (faster, more VRAM
used); higher values push more onto system RAM (slower, less VRAM used). It
is overridable via the `N_CPU_MOE` environment variable, read by
`run-model.cmd` (default 20).

Per the design spec: start at 20, then lower it step by step while watching
`nvidia-smi` (via `status.ps1`) at a full 64k-context session, until VRAM use
lands around 15 GB. Once a value is found, either bake it into
`run-qwen36.cmd` as the new default or set it permanently for the scheduled
task's environment (e.g. via `[Environment]::SetEnvironmentVariable('N_CPU_MOE', '<value>', 'User')`
on the PC, then re-run `register-task.ps1` so the task picks it up).

Other overridable env vars (see `run-model.cmd`): `CTX` (context size,
default 65536), `HOST`, `PORT`, `LLAMA_BIN`, `LOG_FILE`.

To run a fallback model with the same server setup (GLM-4.7-Flash, Devstral
Small 2, per the design spec's fallback order), download its GGUF into
`C:\llama\models` by hand and call the generic launcher directly:

```
run-model.cmd "C:\llama\models\<fallback-model>.gguf" <alias>
```

## Verified asset names (as of 2026-08-19)

**llama.cpp release**: checked against
`https://api.github.com/repos/ggml-org/llama.cpp/releases/latest`, which at
the time of writing returned tag `b10502`. Windows CUDA assets follow the
pattern:

```
llama-b<BUILD>-bin-win-cuda-<CUDA_MAJOR>.<CUDA_MINOR>-x64.zip     (main binaries)
cudart-llama-bin-win-cuda-<CUDA_MAJOR>.<CUDA_MINOR>-x64.zip       (CUDA runtime DLLs)
```

`b10502` shipped both a 12.4 and a 13.3 CUDA build for Windows x64.
`install-llama.ps1` matches assets with the regex
`^llama-b(\d+)-bin-win-cuda-12\.(\d+)-x64\.zip$` (and the equivalent for the
cudart zip), picking the highest 12.x minor version. 12.x was chosen over
13.x for broader NVIDIA driver compatibility, since the driver version on
the target PC has not been checked. Override with `-CudaSeries 13` if
`nvidia-smi`'s "CUDA Version" header field shows the PC only supports 13.x
runtimes going forward. The build number itself is never hardcoded; the
script always asks the GitHub API for the latest release and applies the
regex to whatever assets are attached to it.

**Model GGUF**: checked against
`https://huggingface.co/api/models/unsloth/Qwen3.6-35B-A3B-GGUF/tree/main`.
The repo exists and has the UD-Q4_K_XL quant as a single file (not sharded):

```
Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf   22,360,456,160 bytes (~20.8 GiB)
```

No fallback to bartowski was needed; the primary choice from the design spec
is published under the exact expected name. If unsloth ever removes this
quant, the fallback is `bartowski/Qwen3.6-35B-A3B-GGUF`, quant `Q4_K_M` --
check that repo's file tree the same way and update `install-llama.ps1`
(`$modelRepo`, `$modelFile`, `$modelExpectedSize`) and this section.

## Undoing everything

Stop and remove the scheduled task and firewall rule:

```
ssh <windows-host> "powershell -Command \"Unregister-ScheduledTask -TaskName llama-server -Confirm:\$false; Remove-NetFirewallRule -DisplayName llama-server-8080-tailscale\""
```

Stop a currently running server (if started manually or the task already
fired):

```
ssh <windows-host> "powershell -Command \"Get-Process llama-server -ErrorAction SilentlyContinue | Stop-Process -Force\""
```

Delete everything installed by these scripts (binaries, models, logs -- this
frees about 21 GB from the model plus the llama.cpp binaries):

```
ssh <windows-host> "powershell -Command \"Remove-Item -Recurse -Force C:\llama\""
```

None of this touches Ollama, its models, or anything outside `C:\llama`.

## Not verified yet (needs real SSH access to the PC)

- Whether the PC's SSH login account has Administrator rights for
  `register-task.ps1` (scheduled task + firewall rule creation both need
  elevation).
- The installed NVIDIA driver's CUDA compatibility (whether the 12.x or
  13.x llama.cpp build is the right one for this specific machine).
- Actual download speed and total install time for the ~21 GB model file.
- Whether Windows Defender or another AV flags/quarantines
  `llama-server.exe` after extraction (unsigned binaries from a GitHub
  Actions build sometimes trip SmartScreen on first run).
- PowerShell script syntax was checked with `pwsh` where available; see the
  repo root for whether that ran clean on this machine.
