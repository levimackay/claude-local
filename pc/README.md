# pc/ - Windows llama-server install scripts

These scripts set up `llama-server` (llama.cpp) on the gaming PC as the
backend for claude-local, running Qwen3.6-35B-A3B. They are managed from the
Mac over SSH. Ollama stays installed and untouched; only one of llama-server
or Ollama can hold the GPU at a time, and the launch script asks Ollama to
unload its model before starting.

Background and the reasoning behind the model and flag choices: see
`docs/superpowers/specs/2026-08-19-llama-server-qwen36-design.md` in this
repo.

## The actual machine

Confirmed over SSH: `levib@100.68.16.117`, Windows PowerShell 5.1.26100,
86 GB free on `C:`, 32 GB system RAM.

GPU is **AMD Radeon RX 9060 XT 16GB** (RDNA4), driver `32.0.31035.1003`.
This is not NVIDIA and there is no CUDA on this box. Everything in this
directory targets Vulkan (works on any GPU vendor with a Vulkan driver,
AMD included) rather than CUDA. There is no `nvidia-smi`; GPU checks use
`Win32_VideoController` (any vendor) and, in `status.ps1`, the
"GPU Adapter Memory" performance counters (also vendor-neutral).

## Prerequisites on the PC (not scripted here)

- Windows OpenSSH Server enabled and `sshd` service set to Automatic.
  Confirmed working as of this writing.
- The Mac's public key in the target account's `authorized_keys` (or
  `C:\ProgramData\ssh\administrators_authorized_keys` if using an admin
  account for SSH).
- Free disk space: confirmed 86 GB free, well over the 30 GB the install
  script requires.
- An up to date AMD Adrenalin driver, which ships the Vulkan runtime
  (`vulkan-1.dll`). `install-llama.ps1` checks for this file and fails with
  a clear message if it is missing.

None of that is handled by these scripts.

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
   downloading anything), prints the GPU name and driver version, checks
   for the Vulkan runtime, downloads the latest llama.cpp Windows Vulkan
   release and the Qwen3.6-35B-A3B GGUF (via `curl.exe -C -`, which resumes
   a partial download if the script is re-run), and prints
   `llama-server --version` at the end. Re-running skips any file that
   already exists at the expected size.

   If the Vulkan build misbehaves on this GPU/driver, re-run with
   `-CpuOnly` to install the plain CPU-only Windows build instead (slow,
   but a working fallback while a GPU-path issue gets diagnosed).

2. Register the scheduled task and firewall rule (needs an elevated /
   Administrator PowerShell session on the PC side):

   ```
   ssh <windows-host> "powershell -ExecutionPolicy Bypass -File C:\llama\register-task.ps1"
   ```

   Idempotent: unregisters and re-creates the task and firewall rule if they
   already exist. Since 2026-08-19 the task has no logon trigger: llama-server
   holds about 15GB of VRAM while idle and made games unplayable when it
   started by itself. Start it only when you want it (llama-resume.cmd, or
   the command below) and stop it with llama-pause.cmd before gaming. Pass
   `-AtLogon` to register-task.ps1 if you ever want auto-start back. To start
   it now:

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

   Prints the GPU name/driver plus GPU dedicated and shared memory use
   (from performance counters, not `nvidia-smi`), whether port 8080 is
   listening, the last 20 lines of the server log, and a live `/health`
   check against `http://100.68.16.117:8080/health` (via `curl.exe`, not
   the PowerShell `Invoke-WebRequest` alias, so the raw HTTP status and
   body are visible).

## Game mode

llama-server holds about 15 GB of VRAM while running (see "Tuning" numbers
in the main `README.md`), which is enough to matter on a 16 GB card with a
game also wanting the GPU. Three scripts, meant to be double-clicked
locally on the PC (not run over SSH):

- `llama-pause.cmd` -- before gaming. Ends the `llama-server` scheduled
  task (so it does not auto-restart) and force-kills `llama-server.exe` if
  it is still running. Safe to run even if the server is already stopped.
- `llama-resume.cmd` -- after gaming. Restarts the scheduled task, then
  polls `http://100.68.16.117:8080/health` with `curl.exe` every 3 seconds
  for up to 90 seconds and prints when the server answers `200`, or times
  out with a pointer to `status.ps1` / the server log.
- `llama-status.cmd` -- a double-click wrapper around `status.ps1` for
  checking GPU memory and server health without opening a terminal.

From the Mac, the menu bar switch in `mac/ServerToggle` does the same over
SSH through `server-ctl.ps1` (copy it to `C:\llama\`). It prints one line
of JSON for `status`, `on` and `off`, and `on` refuses while Valorant,
Siege or anything under a Steam, Epic, Xbox, Ubisoft, EA or
GOG games folder is running.

While paused, the Mac-side `claude-local` fails cleanly: `bin/claude-local`
checks `/health` before doing anything else and exits with a clear message
("cannot reach llama-server", "switch backends: LOCAL_AGENT_BACKEND=ollama
claude-local") rather than hanging or erroring deep inside Claude Code.

## Deploy checklist

`llama-pause.cmd`, `llama-resume.cmd`, and `llama-status.cmd` are staged in
this repo but not yet on the PC. Next time SSH access is allowed, copy just
these three (the full `scp -r pc/* <windows-host>:C:\llama\` above also
covers them, but this is the targeted line if the rest of `C:\llama` is
already up to date):

```
scp pc/llama-pause.cmd pc/llama-resume.cmd pc/llama-status.cmd <windows-host>:C:\llama\
```

## What to tune

`--n-cpu-moe` controls how many mixture-of-experts layers stay resident in
system RAM vs. VRAM. Lower values push more onto the GPU (faster, more VRAM
used); higher values push more onto system RAM (slower, less VRAM used). It
is overridable via the `N_CPU_MOE` environment variable, read by
`run-model.cmd` (default 20, unchanged for now -- this still needs to be
tuned against the real AMD card once the server is running).

Per the design spec: start at 20, then lower it step by step while watching
GPU memory use (via `status.ps1`) at a full 64k-context session, until it
lands around 15 GB. Once a value is found, either bake it into
`run-qwen36.cmd` as the new default or set it permanently for the scheduled
task's environment (e.g. via `[Environment]::SetEnvironmentVariable('N_CPU_MOE', '<value>', 'User')`
on the PC, then re-run `register-task.ps1` so the task picks it up).

Other overridable env vars (see `run-model.cmd`): `CTX` (context size,
default 65536), `HOST`, `PORT`, `LLAMA_BIN`, `LOG_FILE`, and `EXTRA_ARGS`
(appended verbatim to the `llama-server` command line, for one-off tuning
flags without editing the script).

To run a fallback model with the same server setup (GLM-4.7-Flash, Devstral
Small 2, per the design spec's fallback order), download its GGUF into
`C:\llama\models` by hand and call the generic launcher directly:

```
run-model.cmd "C:\llama\models\<fallback-model>.gguf" <alias>
```

## Verified asset names (as of 2026-08-19)

**llama.cpp release**: checked against
`https://api.github.com/repos/ggml-org/llama.cpp/releases/latest`, which at
the time of writing returned tag `b10502`. Relevant Windows x64 assets:

```
llama-b10502-bin-win-vulkan-x64.zip     Vulkan build (default, any GPU vendor)
llama-b10502-bin-win-cpu-x64.zip        CPU-only build (-CpuOnly fallback)
llama-b10502-bin-win-rocm-7.14-x64.zip  ROCm/HIP build (optional, see below)
```

`install-llama.ps1` matches the Vulkan asset with the regex
`^llama-b(\d+)-bin-win-vulkan-x64\.zip$` (or the CPU-only equivalent under
`-CpuOnly`). The build number itself is never hardcoded; the script always
asks the GitHub API for the latest release and applies the regex to
whatever assets are attached to it. Neither the Vulkan nor the CPU build
needs a separate runtime DLL zip the way the CUDA build does -- Vulkan
links against the driver-supplied `vulkan-1.dll` already on the system,
which the script checks for before downloading anything.

**Optional faster path: ROCm/HIP.** The release also ships
`llama-b10502-bin-win-rocm-7.14-x64.zip`. Checked the upstream build
matrix (`.github/workflows/release.yml` in ggml-org/llama.cpp) and
confirmed this build's `AMDGPU_TARGETS` list includes `gfx1200` and
`gfx1201`, which is the RDNA4 architecture this card (RX 9060 XT) uses --
so it should run on this GPU. ROCm on Windows is newer and less
battle-tested than Vulkan for llama.cpp specifically, which is why Vulkan
is the default here. If Vulkan throughput turns out to be a bottleneck
during Track D benchmarking, this is the thing to try next: download that
zip by hand, extract it over `C:\llama\bin` (or a separate directory to
A/B test), and re-run the benchmark harness. Not scripted automatically
because it has not been measured against this GPU yet.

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

The download uses `curl.exe -C -` (resume) rather than
`Invoke-WebRequest`, since a 21 GB transfer over Tailscale is much more
likely to need a retry, and `Invoke-WebRequest` cannot resume a partial
file.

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

## Not verified yet

- Whether the PC's SSH login account (`levib`) has Administrator rights for
  `register-task.ps1` (scheduled task + firewall rule creation both need
  elevation).
- Whether the Vulkan build actually runs well on this RDNA4 card and this
  specific driver version (`32.0.31035.1003`) -- the driver check confirms
  the runtime DLL is present, not that inference performance is good.
- Actual download speed and total install time for the ~21 GB model file
  over Tailscale.
- Whether Windows Defender or another AV flags/quarantines
  `llama-server.exe` after extraction (unsigned binaries from a GitHub
  Actions build sometimes trip SmartScreen on first run).
- Whether the ROCm/HIP build is worth switching to for this GPU -- the
  `gfx1200`/`gfx1201` target list matches RDNA4, but nothing has actually
  been benchmarked yet.
- PowerShell script syntax was not machine-checked (`pwsh` is not installed
  on the Mac these scripts were written on); brace/paren/bracket balance
  was checked by hand instead.
