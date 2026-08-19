#!/usr/bin/env python3
"""Single-variable flag sweep for the llama-server backend on the gaming PC.

Stdlib only. No pip installs. Imports bench.py's speed-test functions
directly rather than shelling out. See bench/SWEEP.md for the experiment
list, rationale, and how to read results.

This script talks to the live PC (ssh + HTTP). It must never be run by an
agent without the operator's explicit go-ahead for that specific run, since
the PC may be in use for something else (e.g. gaming) at any given moment.
--list and --dry-run make no network calls and are always safe.

Subcommands: none, this is a single script.
  --list        print the experiment matrix and exit, no network calls
  --dry-run     print the plan and the exact restart-server.sh command for
                each experiment that would run, no network calls
  --only NAMES  comma-separated experiment names to run (see --list)
  --short       skip the 48k-token speed case, 4k only (faster smoke pass)
"""

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
RESULTS_DIR = BENCH_DIR / "results"
RESTART_SCRIPT = BENCH_DIR / "restart-server.sh"

sys.path.insert(0, str(BENCH_DIR))
import bench  # noqa: E402  (bench.py lives next to this file)

PC_HOST = "levib@100.68.16.117"
LLAMA_URL = "http://100.68.16.117:8080"
LLAMA_MODEL = "qwen3.6-coder"

VRAM_SPILL_GB = 15.5  # measured floor is ~15.0GB at n-cpu-moe 15; anything
                       # meaningfully above that means something spilled to
                       # shared/system memory instead of staying dedicated.
STATUS_PS1 = r"C:\llama\status.ps1"
VRAM_RE = re.compile(r"GPU dedicated memory in use:\s*([\d.]+)\s*GB")

SPEED_TIMEOUT = 240.0
SPEED_MAX_TOKENS = 256

# --------------------------------------------------------------------------
# Baseline (current production config, pc/run-model.cmd / README as of
# 2026-08-19). Every experiment below changes exactly one thing off this.
# --------------------------------------------------------------------------

BASELINE = {
    "name": "baseline",
    "n_cpu_moe": 15,
    "extra_args": "",
    "env": {},
    "rationale": (
        "current production config: -ngl 99 --n-cpu-moe 15 --flash-attn on "
        "--cache-type-k q8_0 --cache-type-v q8_0 -c 65536 --jinja "
        "--load-mode none --metrics -np 1. Measured decode 36/33 tok/s "
        "(4k/48k), prefill 871/612 tok/s, 15.0GB VRAM. n-cpu-moe 15 is the "
        "measured floor; 14 spills."
    ),
}

# --------------------------------------------------------------------------
# Experiment matrix. Each entry changes exactly one variable off BASELINE.
# n_cpu_moe/extra_args/env default to the baseline's values unless
# overridden. See bench/SWEEP.md for the full rationale and sources; the
# one-liners here are trimmed to fit --list output.
# --------------------------------------------------------------------------

EXPERIMENTS = [
    {
        "name": "threads-8",
        "n_cpu_moe": 15,
        "extra_args": "-t 8 -tb 8",
        "env": {},
        "rationale": (
            "Pin to the 5800X3D's 8 physical cores for both decode and "
            "batch threads; SMT siblings share AVX2 execution units so "
            "16 threads can contend on compute-bound CPU-MoE kernels. "
            "Community perf guidance (llama.cpp #735, DocShotgun MoE "
            "tuning gist) says set threads = physical cores for "
            "compute-bound decode."
        ),
    },
    {
        "name": "threads-16",
        "n_cpu_moe": 15,
        "extra_args": "-t 16 -tb 16",
        "env": {},
        "rationale": (
            "Opposite bracket from threads-8: full logical thread count, "
            "in case CPU-MoE decode is memory-bandwidth-bound rather than "
            "compute-bound, where extra threads can help saturate the "
            "memory controller even past the physical core count. "
            "Brackets the no-flag default, whose actual resolved thread "
            "count on this box is unconfirmed."
        ),
    },
    {
        "name": "threads-split",
        "n_cpu_moe": 15,
        "extra_args": "-t 8 -tb 16",
        "env": {},
        "rationale": (
            "Fewer threads (8) on the serial per-token decode critical "
            "path to avoid oversubscription, more threads (16) for the "
            "more-parallelizable prefill/batch stage. Cheap to test since "
            "it only takes flag changes."
        ),
    },
    {
        "name": "ubatch-1024",
        "n_cpu_moe": 15,
        "extra_args": "-ub 1024",
        "env": {},
        "rationale": (
            "Larger physical batch (ubatch) amortizes per-batch CPU<->GPU "
            "dispatch overhead for the CPU-resident MoE experts. The "
            "DocShotgun CPU+GPU MoE tuning gist recommends going larger "
            "than the GPU-only defaults (2048/512) specifically for this "
            "split. Costs extra compute-buffer VRAM; watch for spill."
        ),
    },
    {
        "name": "batch-small",
        "n_cpu_moe": 15,
        "extra_args": "-b 1024 -ub 256",
        "env": {},
        "rationale": (
            "Opposite bracket: smaller compute buffers may cut fixed "
            "per-request overhead on the short interactive turns Claude "
            "Code sends once the prompt cache is warm (most turns after "
            "the first), even if raw 48k prefill tok/s drops. Also frees "
            "a little VRAM headroom."
        ),
    },
    {
        "name": "cache-f16-moe17",
        "n_cpu_moe": 17,
        "extra_args": "-ctk f16 -ctv f16",
        "env": {},
        "rationale": (
            "Requested comparison: full-precision KV cache vs the "
            "current q8_0/q8_0. f16 roughly doubles KV cache VRAM at 64k "
            "context, so n-cpu-moe has to go up to stay under budget; 17 "
            "is the first guess. Tests whether the quant step is costing "
            "measurable decode speed, independent of the VRAM question."
        ),
    },
    {
        "name": "cache-f16-moe18",
        "n_cpu_moe": 18,
        "extra_args": "-ctk f16 -ctv f16",
        "env": {},
        "rationale": (
            "Same as cache-f16-moe17 but one step more headroom, in case "
            "17 still spills. Only worth running if cache-f16-moe17 "
            "fails the VRAM check; kept as a separate named experiment so "
            "--only can target it directly instead of guessing again."
        ),
    },
    {
        "name": "cache-asymmetric",
        "n_cpu_moe": 15,
        "extra_args": "-ctk q8_0 -ctv q4_0",
        "env": {},
        "rationale": (
            "V-cache tolerates more aggressive quantization than K-cache "
            "in widely reported community testing (attention score "
            "precision is more sensitive to K than V). If true here, "
            "this frees VRAM at the same n-cpu-moe, which could let a "
            "follow-up push n-cpu-moe below 15. This harness measures "
            "speed and VRAM only; it cannot judge output quality, flag "
            "that as a caveat when reading results."
        ),
    },
    {
        "name": "cache-reuse-256",
        "n_cpu_moe": 15,
        "extra_args": "--cache-reuse 256",
        "env": {},
        "rationale": (
            "Directly relevant to Claude Code: tool-call results change "
            "mid-conversation, which breaks a pure-prefix cache match. "
            "--cache-reuse lets llama-server reuse cached KV chunks via "
            "context shifting even when the new prompt only partially "
            "matches the previous one, not just on an exact prefix. "
            "CAVEAT: bench.py's speed test sends one independent request "
            "per case, so it will not exercise this flag's real benefit; "
            "see SWEEP.md for the manual two-turn test that actually "
            "measures it. This run only confirms the flag doesn't "
            "regress single-shot prefill/decode."
        ),
    },
    {
        "name": "moe-16",
        "n_cpu_moe": 16,
        "extra_args": "",
        "env": {},
        "rationale": (
            "One step above the measured floor (15). Documents the "
            "VRAM/speed tradeoff curve above the floor for future use "
            "(e.g. if a larger context or a second slot is ever needed "
            "and some decode speed can be traded for headroom)."
        ),
    },
    {
        "name": "moe-17",
        "n_cpu_moe": 17,
        "extra_args": "",
        "env": {},
        "rationale": (
            "Two steps above the floor, same reasoning as moe-16, "
            "further out on the same curve."
        ),
    },
    {
        "name": "poll-strict",
        "n_cpu_moe": 15,
        "extra_args": "--poll 50 --cpu-strict 1",
        "env": {},
        "rationale": (
            "CPU threads do real work every decode step here (the "
            "CPU-resident MoE experts), unlike a GPU-only setup where "
            "they mostly idle. --poll makes idle threads busy-wait "
            "instead of sleeping, cutting wake latency between GPU and "
            "CPU each token; --cpu-strict pins threads to avoid OS "
            "migration jitter, which matters more on the 5800X3D's large "
            "per-CCX L3 cache. Costs pinned CPU/power, which is fine on "
            "a dedicated inference box. Default --poll level for this "
            "server binary is unconfirmed without reading a live "
            "--help, so this brackets it at a deliberately high value."
        ),
    },
]

EXPERIMENT_NAMES = [e["name"] for e in EXPERIMENTS]

# --------------------------------------------------------------------------
# Rejected candidates. Not run, kept here (and in SWEEP.md) so the reasoning
# is versioned instead of living only in a chat transcript.
# --------------------------------------------------------------------------

REJECTED = [
    ("no-kv-offload", (
        "The whole point of --n-cpu-moe is to keep attention and the KV "
        "cache on the GPU and only push MoE expert weights to CPU. "
        "--no-kv-offload would move KV/attention to CPU too, which "
        "fights the design directly. No plausible win; not a bracket "
        "worth spending 3-4 minutes on."
    )),
    ("mlock", (
        "Deprecated upstream in favor of --load-mode, which the current "
        "config already sets to --load-mode none (mmap off, direct "
        "resident load). Redundant with a flag already in production."
    )),
    ("numa", (
        "Single-socket Ryzen desktop (5800X3D), no NUMA domains to "
        "distribute or isolate across. Per the task, reject outright."
    )),
    ("GGML_VK_DISABLE_F16", (
        "Documented as a correctness workaround for broken Vulkan f16 "
        "shader paths on specific GPU/driver combos (e.g. gpt-oss-20b "
        "garbage-output reports), not a performance flag. Disabling f16 "
        "shaders is more likely to slow this GPU down than speed it up. "
        "No plausible win absent a correctness problem, which nothing "
        "measured so far indicates."
    )),
    ("GGML_VK_PREFER_HOST_MEMORY", (
        "Added in llama.cpp PR #11592 specifically to fix a performance "
        "cliff on integrated GPUs (the PR's own example is a Ryzen 5 "
        "3400G APU) by forcing buffers into host memory instead of "
        "VRAM. The RX 9060 XT is a discrete GPU with its own VRAM and "
        "bandwidth; forcing buffers into host memory here fights the "
        "entire reason --n-cpu-moe exists (use the GPU's own memory for "
        "what fits). No plausible win on this hardware."
    )),
    ("GGML_VK_FORCE_MAX_ALLOCATION_SIZE", (
        "A workaround for Vulkan/AMDVLK single-allocation-size errors "
        "and driver allocation caps (see llama.cpp #12817, #15054). "
        "Nothing measured so far shows an allocation failure; forcing "
        "a smaller max allocation size can only add fragmentation risk "
        "or do nothing. No plausible win without a problem to fix."
    )),
    ("np-2-parallel", (
        "Two slots would need two KV caches; even halving per-slot "
        "context does not fully offset the extra compute-buffer VRAM "
        "each slot adds, and the server is already at the n-cpu-moe "
        "floor (15) with zero VRAM headroom. Probable spill, per the "
        "task's own steer. Worth revisiting only after a VRAM-freeing "
        "change (e.g. cache-asymmetric) is confirmed and banked."
    )),
]


# --------------------------------------------------------------------------
# PC control: restart, health, VRAM
# --------------------------------------------------------------------------

def build_env_str(env: dict) -> str:
    return " ".join(f"{k}={v}" for k, v in env.items())


def restart_server(n_cpu_moe: int, extra_args: str, env: dict, dry_run: bool = False):
    """Run bench/restart-server.sh. Returns (ok: bool, output: str)."""
    env_str = build_env_str(env)
    cmd = ["zsh", str(RESTART_SCRIPT)]
    if dry_run:
        cmd.append("--dry-run")
    cmd += [str(n_cpu_moe), extra_args, env_str]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    except subprocess.TimeoutExpired as e:
        return False, f"restart-server.sh timed out: {e}"
    ok = p.returncode == 0
    out = (p.stdout or "") + (p.stderr or "")
    return ok, out.strip()


def get_vram_dedicated_gb():
    """SSH to the PC and read the 'GPU dedicated memory in use' line from
    status.ps1. Returns (float_gb_or_None, raw_output)."""
    cmd = [
        "ssh", "-o", "BatchMode=yes", PC_HOST,
        f"powershell -NoProfile -ExecutionPolicy Bypass -File {STATUS_PS1}",
    ]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return None, "status.ps1 ssh call timed out"
    out = p.stdout or ""
    m = VRAM_RE.search(out)
    if not m:
        return None, out[-800:]
    return float(m.group(1)), out[-800:]


# --------------------------------------------------------------------------
# Speed measurement (imports bench.py directly)
# --------------------------------------------------------------------------

def run_speed(short: bool):
    """Run bench.run_speed_case at 4k and (unless short) 48k. Returns a
    dict keyed by target token count."""
    targets = (4000,) if short else (4000, 48000)
    out = {}
    for t in targets:
        r = bench.run_speed_case(LLAMA_URL, LLAMA_MODEL, t, SPEED_MAX_TOKENS, SPEED_TIMEOUT)
        out[str(t)] = r
    return out


# --------------------------------------------------------------------------
# One experiment
# --------------------------------------------------------------------------

def run_one(exp: dict, short: bool, results_path: Path):
    name = exp["name"]
    n_cpu_moe = exp.get("n_cpu_moe", BASELINE["n_cpu_moe"])
    extra_args = exp.get("extra_args", "")
    env = exp.get("env", {})

    print(f"\n=== {name} ===  n_cpu_moe={n_cpu_moe} extra_args='{extra_args}' env={env}")

    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "name": name,
        "n_cpu_moe": n_cpu_moe,
        "extra_args": extra_args,
        "env": env,
        "rationale": exp.get("rationale", ""),
    }

    restart_ok, restart_out = restart_server(n_cpu_moe, extra_args, env)
    row["restart_ok"] = restart_ok
    row["healthy"] = restart_ok
    if not restart_ok:
        print(f"  restart/health FAILED:\n{restart_out}")
        row["fail_reason"] = "restart_or_health_failed"
        row["restart_output"] = restart_out[-1000:]
        append_result(results_path, row)
        print_table_row(row)
        return row
    print(f"  {restart_out.splitlines()[-1] if restart_out else 'restarted'}")

    vram_gb, vram_raw = get_vram_dedicated_gb()
    row["vram_dedicated_gb"] = vram_gb
    if vram_gb is None:
        print(f"  WARNING: could not parse VRAM from status.ps1 output")
        row["vram_parse_error"] = vram_raw
    else:
        print(f"  VRAM dedicated: {vram_gb} GB")

    spill = (vram_gb is None) or (vram_gb > VRAM_SPILL_GB)
    row["spill"] = spill
    if spill:
        print(f"  SPILL suspected (> {VRAM_SPILL_GB} GB or unreadable)")

    speed = run_speed(short)
    row["speed"] = speed

    append_result(results_path, row)
    print_table_row(row)
    return row


def append_result(results_path: Path, row: dict):
    with results_path.open("a") as f:
        f.write(json.dumps(row, default=str) + "\n")


def print_table_row(row: dict):
    speed = row.get("speed", {})
    c4 = speed.get("4000", {})
    c48 = speed.get("48000", {})

    def fmt(c, key):
        v = c.get(key)
        return f"{v:.1f}" if isinstance(v, (int, float)) else "n/a"

    status = "FAIL" if not row.get("restart_ok", False) else ("SPILL" if row.get("spill") else "ok")
    print(
        f"  [{status:5}] {row['name']:20} moe={row.get('n_cpu_moe'):>2}  "
        f"vram={row.get('vram_dedicated_gb', 'n/a')!s:>6}  "
        f"decode4k={fmt(c4,'decode_tok_s'):>5} decode48k={fmt(c48,'decode_tok_s'):>5}  "
        f"prefill4k={fmt(c4,'prefill_tok_s'):>6} prefill48k={fmt(c48,'prefill_tok_s'):>6}"
    )


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def cmd_list():
    print(f"baseline: n_cpu_moe={BASELINE['n_cpu_moe']} extra_args='{BASELINE['extra_args']}'")
    print(f"  {BASELINE['rationale']}\n")
    print(f"{len(EXPERIMENTS)} experiments:\n")
    for e in EXPERIMENTS:
        print(f"- {e['name']}  (n_cpu_moe={e.get('n_cpu_moe')}, extra_args='{e.get('extra_args')}', env={e.get('env')})")
        print(f"    {e['rationale']}\n")
    print(f"{len(REJECTED)} rejected candidates (not run):\n")
    for name, reason in REJECTED:
        print(f"- {name}: {reason}\n")


def cmd_dry_run(only):
    exps = filter_experiments(only)
    print(f"plan: {len(exps)} experiment(s), baseline restore at the end.\n")
    for e in exps:
        n_cpu_moe = e.get("n_cpu_moe", BASELINE["n_cpu_moe"])
        extra_args = e.get("extra_args", "")
        env = e.get("env", {})
        print(f"--- {e['name']} ---")
        ok, out = restart_server(n_cpu_moe, extra_args, env, dry_run=True)
        print(out)
        print(f"  would then run bench.run_speed_case at 4k and 48k against "
              f"{LLAMA_URL} model={LLAMA_MODEL}")
        print(f"  would then ssh {PC_HOST} and read VRAM from {STATUS_PS1}")
        print(f"  would append one JSON line to {RESULTS_DIR / 'sweep-<ts>.jsonl'}\n")
    print("--- baseline restore (always run at the end / on Ctrl-C) ---")
    ok, out = restart_server(BASELINE["n_cpu_moe"], BASELINE["extra_args"], BASELINE["env"], dry_run=True)
    print(out)


def filter_experiments(only):
    if not only:
        return EXPERIMENTS
    wanted = set(n.strip() for n in only.split(",") if n.strip())
    unknown = wanted - set(EXPERIMENT_NAMES)
    if unknown:
        print(f"unknown experiment name(s): {sorted(unknown)}", file=sys.stderr)
        print(f"valid names: {EXPERIMENT_NAMES}", file=sys.stderr)
        sys.exit(1)
    return [e for e in EXPERIMENTS if e["name"] in wanted]


def restore_baseline(reason: str):
    print(f"\nrestoring baseline ({reason}): n_cpu_moe={BASELINE['n_cpu_moe']} extra_args='{BASELINE['extra_args']}'")
    ok, out = restart_server(BASELINE["n_cpu_moe"], BASELINE["extra_args"], BASELINE["env"])
    print(out)
    if not ok:
        print("WARNING: baseline restore did not report healthy. Check the "
              "server by hand (pc/status.ps1) before trusting it.", file=sys.stderr)
    return ok


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--list", action="store_true", help="print the experiment matrix and exit")
    p.add_argument("--dry-run", action="store_true", help="print the plan and exact commands, no network calls")
    p.add_argument("--only", default=None, help="comma-separated experiment names to run")
    p.add_argument("--short", action="store_true", help="skip the 48k speed case (4k only)")
    args = p.parse_args()

    if args.list:
        cmd_list()
        return

    if args.dry_run:
        cmd_dry_run(args.only)
        return

    exps = filter_experiments(args.only)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    results_path = RESULTS_DIR / f"sweep-{ts}.jsonl"
    print(f"writing results to {results_path}")
    print(f"{len(exps)} experiment(s) to run" + (", --short (4k only)" if args.short else ""))

    interrupted = False
    try:
        for exp in exps:
            run_one(exp, args.short, results_path)
    except KeyboardInterrupt:
        interrupted = True
        print("\nCtrl-C received, stopping sweep early.")
    finally:
        restore_baseline("Ctrl-C" if interrupted else "sweep complete")

    print(f"\nresults: {results_path}")


if __name__ == "__main__":
    main()
