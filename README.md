# claude-local

Claude Code as a client, with inference on the gaming PC over Tailscale.
Completely separate from the normal `claude` command.

    claude        -> Anthropic, paid subscription   (untouched)
    claude-local  -> http://100.68.16.117:11434     (gpt-oss-cc:20b)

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
no OAuth account, no plugins, no MCP servers, no global CLAUDE.md.
`~/.claude.json`, the login keychain entry, and `~/.claude/` are never read or
written by it. Nothing is exported into the login shell, so a plain `claude`
in a new terminal has no ANTHROPIC_* variables set.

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

`claude-local` now supports two inference backends, chosen with
`LOCAL_AGENT_BACKEND`:

    claude-local                              -> llama-server (default)
    LOCAL_AGENT_BACKEND=ollama claude-local   -> Ollama, same as before

`LOCAL_AGENT_URL`, `LOCAL_AGENT_MODEL`, and `LOCAL_AGENT_CTX` override the
defaults for whichever backend is active. The llama backend defaults to
`http://100.68.16.117:8080`, model `qwen3.6-coder`, ctx `65536`. The ollama
backend keeps its original defaults: `http://100.68.16.117:11434`, model
`gpt-oss-cc:20b`, ctx `98304`.

The llama backend has no self-heal step. There's no derived model to
recreate; it just talks to whatever `llama-server` has loaded.

llama-server is not deployed on the gaming PC yet. Running
`LOCAL_AGENT_BACKEND=llama claude-local` right now fails cleanly at the
health check with a "cannot reach llama-server" message. That's expected
until the server is up.

## llama-server launch (runs on the PC, not written yet)

The planned launch command for the gaming PC:

    llama-server -m C:\llama\models\Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf ^
      --alias qwen3.6-coder ^
      -ngl 99 --n-cpu-moe 20 ^
      --flash-attn on --cache-type-k q8_0 --cache-type-v q8_0 ^
      -c 65536 --jinja ^
      --host 100.68.16.117 --port 8080

`-ngl 99` puts every layer on GPU by default. `--n-cpu-moe 20` then pulls
the MoE expert tensors for the first 20 layers back off GPU onto CPU/RAM;
that number is a PC-side tuning knob, meant to be turned down until VRAM
usage lands around 15GB at 64k context, and has not been tuned yet.
`--flash-attn on` with `--cache-type-k q8_0 --cache-type-v q8_0` quantizes
the KV cache to shrink its memory footprint. `-c 65536` sets the context
window. `--jinja` turns on chat-template rendering, which tool calling
needs.

## Performance (llama backend)

To be measured. Decode tok/s, prefill tok/s, and the 9-turn task timing are
all pending until the PC-side server is deployed and benchmarked. That's a
separate track of work from this change.

## Undo (llama backend)

Nothing extra is installed on the Mac for this backend beyond the script
edit, so undoing it is either:

    LOCAL_AGENT_BACKEND=ollama claude-local

or, if the PC-side llama-server is ever removed entirely, there's nothing
left to clean up on the Mac. No derived model, no extra config dir; the
same `~/.claude-local` isolation covers both backends.

**Last updated:** 2026-08-19 10:07 MDT
