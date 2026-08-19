# claude-local

Claude Code driven by models running on the gaming PC, over Tailscale, at no
API cost. `README.md` explains how and why it works. This file is the working
state: where the project stands and what happens next.

## Layout

    bin/claude-local     the wrapper; symlinked to ~/.local/bin/claude-local
    config/              seed files copied into ~/.claude-local on install
    docs/                design specs
    install.sh           idempotent installer

Runtime state (`sessions/`, `history.jsonl`, `projects/`, `.claude.json`) lives
only in `~/.claude-local` and is gitignored. Do not commit it.

## The machines

    Mac     levis-macbook-air-10   100.122.181.15   hosts the agent and the repos
    PC      pc-1234567890          100.68.16.117    Windows, Ollama, serves tokens
    pi      pi-server              100.107.211.122  offline since ~2026-07-21

Default backend since 2026-08-19 is llama-server on port 8080 running Qwen3.6-35B-A3B (see README and pc/). Ollama models on the PC as of 2026-08-18: `gpt-oss-cc:20b` (the working default,
98304 ctx), `qwen-coder-cc:32b`, `gpt-oss:20b`, `qwen2.5-coder:32b`,
`qwen3.5:latest`.

## Status

Working: `claude-local` from a terminal on the Mac. Verified end to end on
2026-08-17 -- a 9-turn read-fix-verify task completed correctly in 57 s.

In progress: reaching that session from an iPhone. Design is settled and
written up in `docs/2026-08-18-mobile-claude-local-design.md`. Nothing built
yet.

## Next steps

1. `brew install tmux`, then write a phone-tuned `~/.tmux.conf` -- mouse mode,
   50k scrollback, prefix moved off `C-b`, minimal status line.
2. Write `~/.local/bin/cc`: `cc <repo>` attaches to that repo's tmux session or
   creates it running `claude-local`. Idempotent, so a dropped LTE connection
   reattaches to the same live conversation instead of killing the agent
   mid-edit. Bare `cc` lists live sessions.
3. Audit SSH on the Mac. Port 22 answers on the Tailscale address; confirm that
   is macOS Remote Login rather than Tailscale SSH, confirm it is not also
   exposed on the LAN or a forwarded port, and confirm password auth is off.
4. Levi's manual step: install Blink Shell or Termius on the phone, generate a
   keypair there, hand over the public key to add to `~/.ssh/authorized_keys`.
5. Acceptance test from the phone on cellular with wifi off: SSH in, `cc <repo>`,
   ask for a one-line edit, kill the app mid-run, reopen, confirm the session
   resumed and `git diff` on the Mac shows the edit.

## Decisions already made -- do not reopen

- **The Mac hosts, the PC only infers.** Repos stay on the Mac; nothing new gets
  installed on Windows. Rejected: running the agent on the PC, which would need
  an SSH server in WSL and would move the working copies off the Mac.
- **SSH app, not a browser terminal.** Rejected ttyd over `tailscale serve`:
  browser terminals handle the iOS keyboard badly, and Esc/Ctrl/arrows matter
  in a TUI.
- **Remote Control is not the path.** It relays through Anthropic and needs an
  authenticated session; the wrapper deliberately unsets the OAuth token. A pty
  test on 2026-08-18 launched fine but showed no pairing banner -- inconclusive,
  because the test environment leaked a `CLAUDE_CODE_CHILD_SESSION` marker.
  Worth one manual retry, not worth designing around.

## What this is honestly worth

Benchmarked 2026-08-17: `qwen-coder-cc:32b` spills 46% of its weights to CPU and
failed a two-bug fix outright. `gpt-oss-cc:20b` reported applying fixes to a file
it never modified. A 20-32B quantized model is well below what the paid `claude`
gives on the same phone. Build this as a free, offline, quota-free fallback.
It is not an upgrade.

## Gotchas

- Ollama defaults every model to `num_ctx=4096` and truncates silently. That is
  the entire reason the derived `-cc` models exist. Never point the wrapper at a
  base model.
- `[claude-code:unrecognized_model]` at startup and the `total_cost_usd` field in
  JSON output are both cosmetic. No billing occurs.
- The PC has to be awake. The wrapper checks `/api/version` first and exits with
  a clear message rather than hanging.
- The Mac has to stay awake for a phone session to survive; `always-moving`
  (`~/Developer/always-moving`) handles lid-closed.
