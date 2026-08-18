# Coding from the phone against local models

Date: 2026-08-18

## Goal

Drive a Claude Code session from an iPhone, with inference served by the
gaming PC's Ollama over Tailscale, at zero API cost and with no Anthropic
account involved.

## Topology

    iPhone (Tailscale) -> Mac 100.122.181.15:22 -> tmux -> claude-local
                                                              |
                                                              v
                                                  PC 100.68.16.117:11434
                                                  gpt-oss-cc:20b (98304 ctx)

The Mac hosts the agent and the working copies. The PC only serves tokens.
No repos move, nothing new is installed on Windows.

## Why not Remote Control

Remote Control relays through Anthropic infrastructure and needs an
authenticated Claude session. `claude-local` deliberately unsets
`ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN` and points
`ANTHROPIC_BASE_URL` at Ollama, so there is no account to register with.
A pty test launched cleanly on gpt-oss-cc:20b but showed no pairing banner;
the test env was contaminated by an inherited `CLAUDE_CODE_CHILD_SESSION`
marker, so this is suggestive, not proven. Retest by hand if curious.

## Components

### 1. tmux (new)

Not currently installed. Install via Homebrew. It is the load-bearing piece:
without it a dropped LTE connection kills the agent mid-edit. With it,
reconnecting reattaches to the same live conversation.

`~/.tmux.conf` tuned for a phone:
- mouse mode on (scroll and pane select by touch)
- 50k scrollback (agent output is long, phone screens are short)
- prefix moved off `C-b` to avoid collisions with iOS terminal apps
- minimal status line; the phone screen is ~40 columns

### 2. `~/.local/bin/cc` (new)

    cc <repo-name-or-path> [claude-local args...]

Resolves the target directory, then attaches to the tmux session named for
that repo, creating it running `claude-local` if absent. Idempotent: safe to
run from the phone repeatedly. `cc` with no argument lists live sessions.

Model override passes through: `LOCAL_AGENT_MODEL=qwen-coder-cc:32b cc forge`

### 3. SSH access (verify + extend)

Remote Login is already answering on the Tailscale address. Work:
- confirm it is macOS `sshd` and not Tailscale SSH
- confirm exposure is limited to the tailnet, not the LAN or a forwarded port
- generate a keypair on the phone, add the public key to
  `~/.ssh/authorized_keys`
- confirm password auth is off

### 4. Phone client

Blink Shell (paid, has mosh, best iOS terminal) or Termius (free tier).
Requires manual steps by Levi: install app, generate key, paste public key.

### 5. Staying awake

`always-moving` already keeps the Mac awake lid-closed. `claude-local`
already fails loudly when Ollama is unreachable, so a sleeping PC produces a
clear error rather than a hang. No new work; verified during acceptance.

## Acceptance test

From the phone, on cellular with wifi off:
1. SSH to the Mac, run `cc <repo>`
2. Ask the agent to read a file and make a one-line edit
3. Kill the app mid-run, reopen, `cc <repo>` -> same session, work continued
4. `git diff` on the Mac shows the edit

## Known limitation

Measured 2026-08-17: `qwen-coder-cc:32b` spills 46% to CPU and failed a
two-bug fix benchmark; `gpt-oss-cc:20b` claimed edits it never applied. This
is a free offline fallback, not an upgrade over the paid `claude` on the
phone. Do not expect Opus-grade work from it.

## Out of scope

- ttyd / browser terminal (declined; SSH app chosen)
- running Claude Code on the PC itself (WSL SSH not enabled)
- mosh (add later if LTE roaming proves painful)
