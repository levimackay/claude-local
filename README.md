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

**Last updated:** 2026-08-18 08:59 MDT

