#!/bin/zsh
# restart-server.sh - restart llama-server on the gaming PC with new tuning,
# then poll /health until it comes back (or time out).
#
# This is a versioned copy of the ad hoc restart script used while tuning
# the llama-server flags in pc/run-model.cmd. Behavior is unchanged from
# that script; this version adds --dry-run and an optional third argument
# for one-off environment variables (e.g. Vulkan backend tuning) that
# run-model.cmd does not read directly.
#
# Usage:
#   restart-server.sh N_CPU_MOE ["EXTRA_ARGS"] ["KEY1=VAL1 KEY2=VAL2 ..."]
#   restart-server.sh --dry-run N_CPU_MOE ["EXTRA_ARGS"] ["KEY1=VAL1 ..."]
#
# N_CPU_MOE and EXTRA_ARGS are set via `setx` on the PC and picked up by
# pc/run-model.cmd (see that file) the next time the llama-server scheduled
# task starts. The optional third argument is a space-separated list of
# KEY=VALUE pairs, each set via its own `setx` call, for environment
# variables run-model.cmd does not consume directly (GGML_VK_* and similar).
#
# --dry-run prints the exact ssh/powershell command this would run and the
# health-check URL it would poll, then exits 0. It makes no network calls.
#
# Examples:
#   restart-server.sh 15
#   restart-server.sh 15 "-t 8 -tb 8"
#   restart-server.sh 15 "" "GGML_VK_DISABLE_F16=1"
#   restart-server.sh --dry-run 17 "-ctk f16 -ctv f16"

set -u

DRY_RUN=0
FILTERED=()
for a in "$@"; do
  if [[ "$a" == "--dry-run" ]]; then
    DRY_RUN=1
  else
    FILTERED+=("$a")
  fi
done
set -- "${FILTERED[@]}"

if [[ $# -lt 1 ]]; then
  echo "usage: restart-server.sh [--dry-run] N_CPU_MOE [\"EXTRA_ARGS\"] [\"KEY=VAL KEY2=VAL2 ...\"]" >&2
  exit 1
fi

N="$1"
EXTRA="${2:-}"
ENV_PAIRS="${3:-}"

HOST="levib@100.68.16.117"
HEALTH_URL="http://100.68.16.117:8080/health"
SSH_NOISE='post-quantum|store now|openssh.com/pq|^\*\*'

# Build the PowerShell command: stop the task/process, setx the tuning vars,
# start the task again. Each env pair gets its own setx call.
# setx refuses an empty value and silently leaves the old one in place, so an
# empty EXTRA_ARGS is cleared through .NET instead.
if [[ -z "$EXTRA" ]]; then
  SETX_CMDS="setx N_CPU_MOE $N | Out-Null; [Environment]::SetEnvironmentVariable('EXTRA_ARGS', \$null, 'User');"
else
  SETX_CMDS="setx N_CPU_MOE $N | Out-Null; setx EXTRA_ARGS '$EXTRA' | Out-Null;"
fi
if [[ -n "$ENV_PAIRS" ]]; then
  for pair in ${(z)ENV_PAIRS}; do
    key="${pair%%=*}"
    val="${pair#*=}"
    SETX_CMDS+=" setx $key '$val' | Out-Null;"
  done
fi

PS_CMD="Stop-ScheduledTask -TaskName llama-server -ErrorAction SilentlyContinue; Get-Process llama-server -ErrorAction SilentlyContinue | Stop-Process -Force; ${SETX_CMDS} Start-Sleep 2; Start-ScheduledTask -TaskName llama-server"

if [[ $DRY_RUN -eq 1 ]]; then
  echo "[dry-run] would ssh $HOST and run:"
  echo "  powershell -NoProfile -Command \"$PS_CMD\""
  echo "[dry-run] would then poll $HEALTH_URL every 5s for up to 150s"
  echo "[dry-run] n_cpu_moe=$N extra_args='$EXTRA' env='$ENV_PAIRS'"
  exit 0
fi

ssh -o BatchMode=yes "$HOST" "powershell -NoProfile -Command \"$PS_CMD\"" 2>&1 \
  | grep -Ev "$SSH_NOISE"

for i in $(seq 1 30); do
  out=$(curl -s -m 5 "$HEALTH_URL" 2>/dev/null)
  if echo "$out" | grep -q '"ok"'; then
    echo "healthy after ~$((i*5))s (n_cpu_moe=$N extra='$EXTRA' env='$ENV_PAIRS')"
    exit 0
  fi
  sleep 5
done

echo "NOT healthy"
ssh -o BatchMode=yes "$HOST" "powershell -NoProfile -Command \"Get-Content C:\\llama\\logs\\server.log -Tail 8\"" 2>&1 \
  | grep -Ev "$SSH_NOISE"
exit 1
