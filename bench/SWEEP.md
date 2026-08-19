# bench/sweep.py

A single-variable flag sweep for the llama-server backend running on the
gaming PC (`pc/run-model.cmd`, see the README's "llama-server on the PC"
section for the full baseline flag line). Every experiment below changes
exactly one thing off the current production config and measures the
effect with `bench/bench.py`'s speed test plus a VRAM read from the PC.

This is a harness, not a result. It has not been run against the live
server yet: the gaming PC was in active use for gaming while this was
built, and this was built to be run later, by hand, when the PC is free.

## Baseline

    -ngl 99 --n-cpu-moe 15 --flash-attn on --cache-type-k q8_0 --cache-type-v q8_0
    -c 65536 --jinja --load-mode none --metrics -np 1

Measured 2026-08-19: decode 36/33 tok/s (4k/48k prompt), prefill 871/612
tok/s, 15.0GB VRAM dedicated. `n-cpu-moe 15` is the measured floor; 14
spills into shared memory.

## Experiment matrix

Run `python3 bench/sweep.py --list` for the live version of this table
(same content, generated from the same source of truth in `sweep.py` so it
can't drift out of sync with what actually runs).

| name | changes | one-line rationale |
|---|---|---|
| threads-8 | `-t 8 -tb 8` | Pin to the 5800X3D's 8 physical cores; SMT siblings share AVX2 units and can contend on compute-bound CPU-MoE kernels. |
| threads-16 | `-t 16 -tb 16` | Opposite bracket, in case CPU-MoE decode is memory-bandwidth-bound rather than compute-bound. |
| threads-split | `-t 8 -tb 16` | Fewer threads on the serial decode path, more on the parallelizable prefill/batch stage. |
| ubatch-1024 | `-ub 1024` | Larger ubatch amortizes CPU<->GPU dispatch overhead for CPU-resident MoE experts (community MoE-tuning guidance). |
| batch-small | `-b 1024 -ub 256` | Smaller compute buffers may cut per-request overhead on short, cache-warm interactive turns. |
| cache-f16-moe17 | `-ctk f16 -ctv f16`, moe=17 | Full-precision KV cache vs current q8_0; tests whether the quant step itself costs decode speed. |
| cache-f16-moe18 | same, moe=18 | Fallback headroom if 17 still spills. |
| cache-asymmetric | `-ctk q8_0 -ctv q4_0` | V-cache tolerates more aggressive quant than K in community reports; could free VRAM at the same moe setting. |
| cache-reuse-256 | `--cache-reuse 256` | Lets llama-server reuse cached KV via shifting when a prompt changes mid-conversation, not just on an exact prefix match. Directly relevant to Claude Code's tool-result-editing pattern. See caveat below; this harness only proves it doesn't regress single-shot speed. |
| moe-16 | moe=16 | One step above the floor; documents the VRAM/speed tradeoff curve. |
| moe-17 | moe=17 | Two steps above the floor, same reason. |
| poll-strict | `--poll 50 --cpu-strict 1` | Busy-poll cuts GPU<->CPU wake latency per token; strict pinning avoids OS migration jitter. Costs pinned CPU, acceptable on a dedicated box. |

## Rejected candidates

Also run `python3 bench/sweep.py --list`, which prints these with the same
text as below (single source of truth).

- **`--no-kv-offload`**: fights the entire point of `--n-cpu-moe`, which
  keeps attention/KV on GPU and only pushes MoE experts to CPU. Moving
  KV to CPU too has no plausible win here.
- **`--mlock`**: deprecated upstream in favor of `--load-mode`, which
  production already sets to `--load-mode none`. Redundant.
- **`--numa`**: single-socket Ryzen desktop, no NUMA domains.
- **`GGML_VK_DISABLE_F16`**: documented as a correctness workaround for
  broken Vulkan f16 shader paths on specific GPU/driver combos, not a
  speed knob. Likely to slow this GPU down, not speed it up.
- **`GGML_VK_PREFER_HOST_MEMORY`**: added upstream (PR #11592) to fix an
  integrated-GPU performance cliff (their test case: a Ryzen 5 3400G
  APU) by forcing buffers into host memory instead of VRAM. The 9060 XT
  is discrete with its own VRAM/bandwidth; this flag fights the reason
  `--n-cpu-moe` exists.
- **`GGML_VK_FORCE_MAX_ALLOCATION_SIZE`**: a workaround for
  Vulkan/AMDVLK allocation-size errors. Nothing measured so far shows
  that failure mode; forcing a smaller cap can only hurt or do nothing.
- **`-np 2` with a smaller per-slot context**: a second slot needs a
  second KV cache; the server already has zero VRAM headroom at the
  n-cpu-moe floor. Probable spill. Revisit only after a VRAM-freeing win
  (e.g. cache-asymmetric) is confirmed.

Sources checked while building this list: llama.cpp `tools/server/README.md`
and `common/arg.cpp` for current flag names/defaults, PR #11592 and issues
#12817/#15054/#16188 for the three `GGML_VK_*` env vars, and the DocShotgun
CPU+GPU MoE tuning gist for the batch-size and n-cpu-moe guidance
(`https://gist.github.com/DocShotgun/a02a4c0c0a57e43ff4f038b46ca66ae0`).
None of this was verified against this specific llama.cpp build (b10502)
or this specific AMD/Vulkan combination; treat flag defaults as
"documented upstream," not "confirmed on this box."

## Running it

The PC has to be free (not mid-game) and reachable over Tailscale. From the
repo root:

    python3 bench/sweep.py --list           # print the matrix, no network calls
    python3 bench/sweep.py --dry-run        # print exact restart commands, no network calls
    python3 bench/sweep.py                  # run everything
    python3 bench/sweep.py --only threads-8,ubatch-1024
    python3 bench/sweep.py --short          # skip the 48k case, 4k only

Expect roughly 3-4 minutes per experiment with the full 4k+48k speed test
(the 48k prefill alone is ~80s at baseline speed, plus restart/health-poll
overhead of up to 30-60s). The full 12-experiment matrix is therefore
40-50 minutes unattended. For a faster first pass:

- `--short` cuts each experiment to the 4k case only, useful for a smoke
  pass that catches spills and gross regressions in a few minutes per
  experiment, but it will not show anything about 48k-specific behavior
  (several of these flags, notably `ubatch-1024` and `batch-small`, are
  specifically about large-prompt behavior and need the 48k case to mean
  anything).
- `--only` targets a subset. Reasonable subsets:
  - `threads-8,threads-16,threads-split,poll-strict` (CPU scheduling, no
    VRAM risk, safe to run first)
  - `ubatch-1024,batch-small` (batch sizing)
  - `moe-16,moe-17` (fast, no flag changes, just the tradeoff curve)
  - `cache-f16-moe17,cache-f16-moe18,cache-asymmetric` (KV cache
    variants, most likely to spill, run these with attention)
  - `cache-reuse-256` alone, then do the manual two-turn test below

The script writes one JSON line per experiment to
`bench/results/sweep-<timestamp>.jsonl` immediately after that
experiment finishes, so a crash or Ctrl-C mid-sweep loses at most the
one experiment in flight. It restores the baseline config (`n-cpu-moe
15`, no extra args) in a `finally` block, so a Ctrl-C still leaves the
server in its known-good state; if that restore itself fails, the script
says so on stderr and the server needs a manual check with
`ssh <host> "powershell -File C:\llama\status.ps1"` before trusting it
again.

### The cache-reuse-256 manual test

`bench.py`'s speed test sends one independent, unrelated request per case,
so it never gives `--cache-reuse` a previous prompt to partially match
against. The sweep's automated run of `cache-reuse-256` only proves the
flag doesn't regress plain single-shot prefill/decode. To actually measure
the thing it's for:

1. Restart with `bench/restart-server.sh 15 "--cache-reuse 256"`.
2. Send a ~10k-token prompt (first turn of a real session, or
   `bench.build_prompt(10000)`), note the `timings.prompt_ms`.
3. Send a second prompt that repeats most of that same text but with a
   chunk in the middle changed (simulating an edited tool-call result),
   same session/slot. Note `timings.prompt_ms` again.
4. Compare against the same two-step sequence with `--cache-reuse` unset
   (default 0, disabled). A real win looks like the second request's
   `prompt_ms` staying low with the flag on and reverting to a near-full
   prefill (proportional to prompt length) with it off.

This isn't automated because it needs a stateful two-request sequence
against the same server slot, which is a different shape of test than
everything else in this harness. Worth adding to `bench.py` directly as a
new subcommand if `cache-reuse-256`'s single-shot result looks promising
enough to chase further.

## Reading results

Each line in `bench/results/sweep-<ts>.jsonl` is one experiment:

    {
      "ts": "...", "name": "ubatch-1024", "n_cpu_moe": 15,
      "extra_args": "-ub 1024", "env": {}, "rationale": "...",
      "restart_ok": true, "healthy": true,
      "vram_dedicated_gb": 15.1, "spill": false,
      "speed": {
        "4000": {"decode_tok_s": 36.2, "prefill_tok_s": 880.0, "ttft_ms": ..., ...},
        "48000": {"decode_tok_s": 33.5, "prefill_tok_s": 640.0, ...}
      }
    }

`spill` is `true` if `vram_dedicated_gb` couldn't be read, or read above
15.5GB (the baseline floor of 15.0GB plus half a GB of slack; anything
past that means something spilled to shared/system memory instead of
staying dedicated). `restart_ok: false` means the health poll never came
back after the restart; that experiment has no speed data and should be
treated as a hard fail, not just a slow result.

A quick way to scan a finished sweep:

    python3 -c "
    import json
    for line in open('bench/results/sweep-<ts>.jsonl'):
        r = json.loads(line)
        d4 = r.get('speed',{}).get('4000',{}).get('decode_tok_s')
        d48 = r.get('speed',{}).get('48000',{}).get('decode_tok_s')
        print(f\"{r['name']:20} spill={r.get('spill')!s:5} vram={r.get('vram_dedicated_gb')!s:6} decode4k={d4} decode48k={d48}\")
    "

Compare each row's `decode_tok_s`/`prefill_tok_s` at both prompt sizes
against the baseline numbers above (36/33 decode, 871/612 prefill). A
winner needs a real, repeatable improvement at 48k specifically -- that's
the prompt size that matters for real Claude Code sessions once context
fills up -- not just a 4k win, and it needs `spill: false`.

Note the caveat already in `bench/README.md`: token counts here are
`chars/4` estimates, not the real tokenizer, so treat "4k"/"48k" as
approximate labels, and a few tenths of a tok/s of difference between two
runs is noise, not signal -- run a candidate twice before trusting a small
delta.

## Promoting a winner

Once an experiment clears the bar (real, repeatable win at 48k, `spill:
false`), bake it into production in two places:

1. **`pc/run-model.cmd`**: the flags currently hardcoded on the
   `"%LLAMA_BIN%" ^ ... ^` command line (the `-ngl 99 --n-cpu-moe
   %N_CPU_MOE% ^`, `--flash-attn on --cache-type-k q8_0 --cache-type-v
   q8_0 ^` lines). Change `--cache-type-k`/`--cache-type-v` there directly
   for a cache-type winner; for a flag that isn't already a named
   variable (thread count, batch size, `--cache-reuse`, `--poll`,
   `--cpu-strict`), either add it as its own `if not defined ... set`
   block following the existing `N_CPU_MOE`/`CTX` pattern, or fold it
   into the default value of `EXTRA_ARGS` at the top of the file. Don't
   leave a winning flag living only in `EXTRA_ARGS` set via `setx` on the
   PC -- that's invisible to anyone reading the repo and gets lost if the
   PC's user environment is ever reset.
2. **`README.md`**: the "Tuning done 2026-08-19" table and the "what
   runs" flag line in the "llama-server on the PC" section, plus the
   "Performance (llama backend)" numbers further down if decode/prefill
   changed. Follow the existing format (old line kept, new line added,
   both timestamped) rather than overwriting the history.

If the winner changes `n-cpu-moe`, also update `pc/README.md`'s "What to
tune" section, which currently states 15 as the floor.

Do not commit any of this automatically -- promoting a winner is a
deliberate config change to the production server, not a byproduct of
running the sweep.

## Run of 2026-08-19

Twelve experiments in short mode, results in results/sweep-20260819T192933Z.jsonl.
Two caveats about that run. The sweep's notion of baseline (extra_args empty)
dropped `--load-mode none`, which at the time only lived in the EXTRA_ARGS
environment variable, so every experiment was measured against the mmap-on
config (about 31 tok/s decode, 370 tok/s prefill at 4k) and the server was
left in that state until it was restored by hand. Both flags are now baked
into pc/run-model.cmd, so an empty extra_args really is the production
baseline. Second, the VRAM parse failed on every row (status.ps1 output
over ssh starts with the PowerShell banner), so `spill` reads true for all of
them and should be ignored for that run.

Outcome: `-ub 1024` was the only change worth keeping (prefill +28 percent
at 4k, +25 percent at 48k, decode unchanged, confirmed in a clean A/B with
mmap off). It is now in the defaults. Everything else was within noise or
slower; thread pinning in particular was clearly worse.
