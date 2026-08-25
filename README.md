# claude-local

Claude Code as a client, with inference on the gaming PC over Tailscale.
Completely separate from the normal `claude` command.

Phone access (SSH + tmux over Tailscale, so a dropped connection doesn't
kill the session) is set up and documented in `docs/mobile.md`. Run
`claude-local-mobile-setup` for the manual steps and current state.

    claude        -> Anthropic, paid subscription   (untouched)
    claude-local  -> 127.0.0.1:8787 router -> http://100.68.16.117:8080
                                                     llama-server, Qwen3.6-35B-A3B (default)
    LOCAL_AGENT_BACKEND=ollama claude-local
                  -> http://100.68.16.117:11434     Ollama, gpt-oss-cc:20b (fallback)

Both run on the Mac filesystem and terminal, so `cd ~/Developer/spec-datum && claude-local`
works on that project exactly the way `claude` would.

## Why the first attempt failed

Ollama serves every model with `num_ctx=4096` unless told otherwise. Claude Code
sends roughly 16,000 tokens of system prompt and tool definitions on every turn.
Ollama silently truncated that to about 2,000 tokens, so the user message was
discarded before the model ever saw it. The model was answering a fragment of the
tool documentation, which produced replies like
"Absolutely - just let me know what you'd like the new feature to do".

Measured: a 14,000-token prompt came back reporting `input_tokens: 2050`.

## The fix

A derived model on the server, same weights, no extra disk:

    curl -s http://100.68.16.117:11434/api/create -d '{
      "model":"gpt-oss-cc:20b",
      "from":"gpt-oss:20b",
      "parameters":{"num_ctx":98304,"temperature":0.6}
    }'

98304 is the largest context that stays fully resident in GPU memory.
Measured, via /api/ps (`size` vs `size_vram`):

    ctx  32768  12.77 GB  fully on GPU
    ctx  65536  12.80 GB  fully on GPU
    ctx  98304  12.83 GB  fully on GPU
    ctx 131072  14.19 GB  1.6 GB spilled to CPU

`claude-local` recreates this model automatically if it ever goes missing.

## Isolation

`CLAUDE_CONFIG_DIR=~/.claude-local` gives the local agent its own profile:
no OAuth account, no Anthropic credentials, no MCP servers (`--strict-mcp-config`
blocks any at the launcher level regardless of what's installed).
`~/.claude.json`, the login keychain entry, and `~/.claude/` are never read or
written by it. Nothing is exported into the login shell, so a plain `claude`
in a new terminal has no ANTHROPIC_* variables set.

The profile does carry over a curated slice of the normal `claude` setup --
skills, slash commands, agents, global CLAUDE.md, keybindings, status line,
and a small plugin set -- so `claude-local` feels like `claude` rather than
a bare install. `bin/sync-profile` builds this from `~/.claude` and is safe
to re-run any time the source changes. Full details, the exact plugin list
and why each exclusion was made, and the outstanding verify-later items are
in `docs/local-profile.md`.

## Performance

Prefill on this GPU runs about 1,640 tok/s, generation about 60 tok/s.
Ollama caches the prompt prefix, so only the first message of a session pays
full prefill:

    first message in a session   ~11-15 s
    later messages, cache warm   ~1.5-3 s

Measured end to end: a 9-turn task (read a file, fix two bugs, run Python to
verify) completed correctly in 57 seconds.

## Notes

- `[claude-code:unrecognized_model]` on startup is cosmetic. So is the
  `total_cost_usd` figure in `--output-format json`; no billing occurs.
- `CLAUDE_CODE_MAX_CONTEXT_TOKENS` is set to `num_ctx - 10000` so auto-compact
  always fires before Ollama truncates. Without it Claude Code assumes a 200k
  window and long sessions would hit the original silent-truncation bug again.
- gpt-oss is a reasoning model and burns 50-100 tokens of thinking before every
  answer, including trivial ones. That floor cannot be removed.
- Overrides: `LOCAL_AGENT_URL`, `LOCAL_AGENT_MODEL`, `LOCAL_AGENT_CTX`.

## Undo

    rm -rf ~/.claude-local ~/.local/bin/claude-local
    curl -X DELETE http://100.68.16.117:11434/api/delete -d '{"model":"gpt-oss-cc:20b"}'

Removing these has no effect on the normal `claude` command.

## Why Ollama alone wasn't enough

`gpt-oss-cc:20b` is a dense 20B model. The stronger local coding models in
this size class are mixture-of-experts instead: a large total parameter
count with a much smaller active count per token. Qwen3.6-35B-A3B, for
example, is about 35B total but only about 3B active per token.

That shape matters for a 16GB-VRAM GPU. The efficient way to run a MoE model
that doesn't fully fit in VRAM is to keep attention and the KV cache on the
GPU and put the idle experts on CPU/system RAM, a per-expert split. Ollama
doesn't do that split. When a model doesn't fit, it offloads whole layers to
CPU instead of picking out individual expert tensors, which is a much worse
trade for a MoE model specifically. This is a known limitation, tracked as
an open issue on Ollama's GitHub tracker.

llama.cpp's `llama-server` has a flag for exactly this: `--n-cpu-moe` keeps
only the MoE expert tensors on CPU and puts everything else on GPU, so
decode can run close to full GPU speed even though the whole model doesn't
fit in VRAM.

## The backend switch

`claude-local` now supports three inference backends, chosen with
`LOCAL_AGENT_BACKEND`:

    claude-local                              -> router (default since 2026-08-19)
    LOCAL_AGENT_BACKEND=llama claude-local    -> llama-server directly, no proxy
    LOCAL_AGENT_BACKEND=ollama claude-local   -> Ollama, same as before

`LOCAL_AGENT_URL`, `LOCAL_AGENT_MODEL`, and `LOCAL_AGENT_CTX` override the
defaults for whichever backend is active. The llama backend defaults to
`http://100.68.16.117:8080`, model `qwen3.6-coder`, ctx `65536`. The ollama
backend keeps its original defaults: `http://100.68.16.117:11434`, model
`gpt-oss-cc:20b`, ctx `98304`.

The llama backend has no self-heal step. There's no derived model to
recreate; it just talks to whatever `llama-server` has loaded.

The router backend runs a small local reverse proxy that offloads Claude
Code's small/fast model calls (titles, summaries, compaction) to Ollama on
the Mac instead of the PC, falls back from llama-server to Ollama
automatically if the PC's primary backend goes down, and turns Claude
Code's `/effort` level into an actual bounded thinking budget for
llama-server, which has no way to do that with what Claude Code sends it
directly. It is the default: verified live on 2026-08-19, the two-module
agent task passes through it in 74 s, `/effort high` produces a visible
capped thinking block and `/effort low` none, and if the Mac's Ollama is not
running the small calls simply go to the big model. See `docs/router.md`.

## llama-server on the PC

The server is installed under `C:\llama` on the gaming PC (AMD Radeon RX
9060 XT 16GB, Ryzen 7 5800X3D, 32GB DDR4, Windows 11) and managed over SSH
from the Mac as `levib@100.68.16.117`. Scripts and the full runbook live in
`pc/`. It is a scheduled task started on demand (llama-resume.cmd on the PC,
or `Start-ScheduledTask llama-server` over SSH), hidden, restart on failure,
and only accepts connections from the Tailscale range. It does not start at
logon: it holds about 15GB of VRAM while idle, which is unplayable for games,
so llama-pause.cmd before gaming and llama-resume.cmd after is the routine.
Until the new register-task.ps1 is re-run on the PC, the old logon trigger is
still registered there; disabling it is the first item on the deploy list.

What runs:

    llama-server -m C:\llama\models\Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf ^
      --alias qwen3.6-coder ^
      -ngl 99 --n-cpu-moe 15 ^
      --flash-attn on --cache-type-k q8_0 --cache-type-v q8_0 ^
      -c 65536 --jinja --load-mode none -ub 1024 ^
      --chat-template-kwargs {"enable_thinking":false} ^
      --host 100.68.16.117 --port 8080 --metrics -np 1

llama.cpp build b10502, Windows Vulkan binary. ROCm was not used because
Ollama's ROCm path on this card logs rocblaslt errors for gfx1200; Vulkan
is clean. `-ngl 99` puts every layer on the GPU and `--n-cpu-moe 15` pulls
the expert tensors of the first 15 layers back to system RAM, which is the
split Ollama cannot do. `--load-mode none` turns mmap off, which matters
once experts live in RAM. Thinking is disabled through the chat template
because Qwen3.6 otherwise reasons before every tool call; set `THINKING=1`
in the PC environment to turn it back on.

Tuning done 2026-08-19:

    n-cpu-moe 20, mmap on    12.7 GB VRAM   decode 33/32 tok/s (4k/48k)   prefill 355/327 tok/s
    n-cpu-moe 15, mmap off   15.0 GB VRAM   decode 36/33 tok/s (4k/48k)   prefill 871/612 tok/s

15 is the floor; anything lower spills into shared memory.

Sweep of 2026-08-19 (bench/sweep.py, results in bench/results/): thread
pinning (-t 8, -t 16, split), smaller batches, f16 KV at moe 17/18, q4 V
cache, cache-reuse, moe 16/17 and busy-polling all landed within noise or
worse. The one win was `-ub 1024`: prefill 839 to 1085 tok/s at 4k and 598
to 750 tok/s at 48k, decode unchanged, about 16 s less time to first token
on a 48k prompt. `-ub 2048 -b 4096` was slightly worse and used more VRAM.
`-ub 1024` and `--load-mode none` are now baked into pc/run-model.cmd so
the baseline cannot lose them again.

## Performance (llama backend)

Measured 2026-08-19 with `bench/bench.py`, final config:

    decode           32 tok/s at 4k prompt, 29 tok/s at 48k prompt
    prefill          1085 tok/s at 4k, 750 tok/s at 48k
    full profile     21k prompt tokens on the first turn (97 skills, 12 plugins)
    first message    about 25 s for a fresh Claude Code session (21k prompt)
    later messages   prompt cache hits, a few seconds
    tool calls       6/6 structured on both /v1/chat/completions and /v1/messages
    single-file fix  6 turns, 47 s, scope clean, tests pass
    two-module fix   8 turns, 66 s direct, 74 s through the router, scope clean, tests pass

For comparison gpt-oss-cc:20b on Ollama does the single-file fix in about
53 s and struggles with the two-module task. The llama backend trades a
little decode speed for a much stronger model and a long first-message
prefill; after that the prompt cache makes turns cheap.

## Undo (llama backend)

Nothing extra is installed on the Mac for this backend beyond the script
edit, so undoing it is either:

    LOCAL_AGENT_BACKEND=ollama claude-local

or, if the PC-side llama-server is ever removed entirely, there's nothing
left to clean up on the Mac. No derived model, no extra config dir; the
same `~/.claude-local` isolation covers both backends.

## When it doesn't work

Run `claude-local-doctor` first. It's read-only, checks Tailscale, both PC
backends, the local profile, and the Mac-side pieces phone SSH needs, and
prints a PASS/WARN/FAIL checklist with a fix hint next to anything that
isn't right. `claude-local-doctor --json` gives the same output as JSON.

The three most common fixes, in order of likelihood:

1. The gaming PC is asleep or off Tailscale. Wake it and confirm with
   `tailscale status` that it shows online.
2. llama-server is paused for gaming. Run `llama-resume.cmd` on the PC, or
   use `LOCAL_AGENT_BACKEND=ollama claude-local` in the meantime.
3. The `~/.claude-local` profile is stale (missing skills, agents, or
   plugins compared to `~/.claude`). Run `bin/sync-profile` from this repo,
   or `./install.sh`, which calls it as its last step.

## License

Proprietary. All rights reserved.

**Last updated:** 2026-08-25 08:04 PDT

