# Phone access to claude-local

Two ways to drive claude-local from an iPhone. Option B works today and is
what's installed. Option A (Remote Control) does not work with claude-local
and the reason is documented, not guessed at.

## Option A: `claude remote-control` -- does not work here, and why

Claude Code 2.1.235 ships `claude remote-control`, which connects
claude.ai/code or the Claude mobile app to a session running on this Mac.
It sounded like the natural fit, so it got checked properly instead of
assumed.

What it needs, straight from `claude remote-control --help` and the
official docs (code.claude.com/docs/en/remote-control):

- A claude.ai account with an active Pro, Max, Team, or Enterprise
  subscription, signed in via `/login`. API keys are not accepted.
- As of Claude Code v2.1.196, Remote Control is disabled outright when
  `ANTHROPIC_BASE_URL` points anywhere other than `api.anthropic.com`.
  The docs name this explicitly: "Remote Control is also disabled when
  `ANTHROPIC_BASE_URL` points at a host other than `api.anthropic.com`,
  such as an LLM gateway or proxy. Unset the variable to use Remote
  Control." There's a dedicated error for it: "Remote Control is only
  available when using Claude via api.anthropic.com."

`claude-local` always sets `ANTHROPIC_BASE_URL` to the llama-server or
Ollama endpoint on the gaming PC. That's the entire point of the wrapper.
So the two are mutually exclusive by design on Anthropic's side, not by
anything in this repo. Logging the `~/.claude-local` profile into
claude.ai would not help: the base URL check runs regardless of whether
you're authenticated, and it isn't a soft warning, it's a hard disable.

This also answers the follow-on questions that prompted the check:

- Would model calls still go to the local server if you logged in purely
  for the relay? No -- Remote Control simply refuses to start while
  `ANTHROPIC_BASE_URL` is set to a non-Anthropic host. There's no
  partial mode where pairing goes through Anthropic but inference stays
  local.
- Would it count against the subscription? Moot, since it can't start.
  If it ever did run, it would only be able to run by talking to
  `api.anthropic.com` for the model calls, which means it wouldn't be
  hitting the local backend at all anymore -- it would just be regular
  `claude` with a Remote Control session on top.

No experiment is needed to settle this; the version gate is documented
and unconditional. The one thing worth re-checking if a future Claude
Code release changes this: search the changelog for "remote control" and
"ANTHROPIC_BASE_URL" before assuming the gate is still there. If it's
ever lifted, the 2-minute check would be: `CLAUDE_CONFIG_DIR=~/.claude-local
claude /login` once, then `LOCAL_AGENT_BACKEND=llama claude-local
remote-control --name local-pc`, send a message from the phone asking
"what model are you and what is your base URL", and check
`ssh levib@100.68.16.117 powershell -File C:\llama\pc\status.ps1` on the
PC to see whether a request actually landed on the local server or not.

## Option B: SSH + tmux over Tailscale -- installed, works today

### What it looks like

    iPhone (Tailscale, any network) --ssh--> Mac --tmux--> claude-local
                                                                |
                                                                v
                                                    gaming PC, llama-server

The Mac hosts the agent, the repos, and the terminal session. The PC only
serves tokens. tmux is the piece that makes a dropped phone connection
survive: the session keeps running on the Mac whether or not anything is
attached to it, so reopening the SSH app lands back in the same live
conversation instead of a fresh, empty one.

### What got built

    bin/claude-local-session        attaches to (or creates) the tmux
                                     session named "local" running
                                     claude-local
    bin/claude-local-mobile-setup   prints the manual setup steps below;
                                     changes nothing itself
    config/tmux.conf                phone-tuned tmux settings, loaded only
                                     for this session's tmux server

`claude-local-session [directory]` remembers the last directory it was
pointed at in `~/.claude-local/last-dir`, so running it with no argument
reopens the same project. Passing a directory only takes effect when
creating a new session -- reattaching to a live session never silently
moves it elsewhere.

`config/tmux.conf` sets: mouse on (touch scroll and pane select work),
50,000 lines of scrollback, `escape-time 0` (no lag on Esc, which Claude
Code's TUI uses constantly), a single pane with no window-list bar, and a
status line that shows just the session name and working directory --
that's the one thing worth knowing at a glance on a 390px screen. It's
loaded with `tmux -f`, scoped to this one session's server, so it doesn't
touch or require a `~/.tmux.conf` of your own (this Mac doesn't have one).

Both scripts are symlinked into `~/.local/bin` by `install.sh`, same
pattern as `claude-local` itself.

### install.sh fix

`install.sh` used `cp -n` to seed config files without overwriting ones
you'd already edited. On macOS/BSD, `cp -n` exits non-zero when the
destination already exists (GNU cp exits 0 in that case). Combined with
`set -e`, that made the installer fail on every re-run after the first,
which is the opposite of "safe to re-run" in its own header comment.
Fixed by testing for existence directly instead of relying on `cp`'s exit
code. Verified: ran `install.sh` twice in a row, both exits were 0.

### What was tested locally

Started a detached tmux session running the real `claude-local` against
the llama backend, confirmed the trust prompt and the Claude Code TUI
came up inside it (`tmux capture-pane`), sent it a message
(`tmux send-keys`), and confirmed the session and the running agent were
still there across multiple separate reconnects to the same tmux server
-- the same durability property a dropped phone connection depends on.
Killed the test session afterward; nothing was left running.

Not tested: an actual iPhone SSH client over a real cellular connection,
which needs the manual steps below to exist first.

### What you have to flip by hand

Nothing here was turned on for you -- these are account/system-level
switches, and `claude-local-mobile-setup` prints the same list with
live-checked current state:

1. **Turn on SSH access to the Mac.** Pick one:
   - macOS Remote Login (System Settings > General > Sharing > Remote
     Login). **Already on** on this Mac -- confirmed by checking
     `launchctl print system/com.openssh.sshd` (a socket-activated
     LaunchDaemon, listening) and that `127.0.0.1:22` answers. This
     wasn't changed as part of this work; it was already enabled.
   - Tailscale SSH (`sudo tailscale set --ssh`), the design doc's
     recommendation: no password, ACL-gated, no port exposed beyond the
     tailnet. Not currently on, and not turned on here -- it's a `sudo`
     command, and it's your call whether to layer it on top of Remote
     Login or replace it.
   - Either is sufficient by itself.

2. **Add the phone's public key.** `~/.ssh/authorized_keys` does not
   exist yet on this Mac (checked; zero keys installed). Generate a
   keypair in the phone's SSH app, then add its public key as the
   contents of that file:

       chmod 600 ~/.ssh/authorized_keys

   Until this exists, SSH will fall back to password auth, which is not
   confirmed disabled in `/etc/ssh/sshd_config` (`PasswordAuthentication`
   is commented out there, i.e. left at OpenSSH's default). Add the key
   and prefer key-based login; don't rely on the password.

3. **Install an SSH client on the iPhone.** Termius (free tier is
   enough) or Blink Shell (paid, has mosh). Add a host using this Mac's
   Tailscale name:

       levis-macbook-air-10.tail7bb11c.ts.net

4. **The command to run from the phone:**

       ssh levimackay@levis-macbook-air-10.tail7bb11c.ts.net -t claude-local-session

   `-t` forces a pty, which tmux needs. This attaches to the existing
   "local" session if one is running, or creates it in the last
   directory used. To open a different project:

       ssh levimackay@levis-macbook-air-10.tail7bb11c.ts.net -t claude-local-session ~/Developer/some-repo

   Optionally set this as the forced command for a dedicated SSH key in
   `authorized_keys` (`command="claude-local-session" ssh-ed25519 ...`)
   if you want a key that can only ever land in that session and nowhere
   else on the Mac.

5. **Keep the Mac awake.** `~/Developer/always-moving` is already
   installed and handles staying awake lid-closed. Nothing to change.

### What the phone screen looks like

A single pane, top status line reading `local  /Users/levimackay/...`
and a clock. Below that, the normal Claude Code TUI: the prompt box,
streaming output, the accept-edits/effort footer. Mouse mode means you
can drag-select to scroll instead of hunting for arrow keys. No tab bar,
no split panes -- there's nothing else to navigate to.

### Detach and reattach

There's no explicit "detach" step to remember. Closing the SSH app,
losing signal, or locking the phone all just drop the SSH connection;
the tmux session and the claude-local process underneath it keep
running on the Mac. Reopening the app and running the same
`ssh ... -t claude-local-session` command reattaches to that exact
session -- same scrollback, same in-flight conversation, same working
directory. If you deliberately want to leave it running and go do
something else on the Mac's own terminal, `tmux attach -t local` there
does the same thing locally.

### Acceptance test still to do on a real phone

1. On cellular, wifi off: install an SSH client, add the key, run the
   one-liner above.
2. Ask claude-local for a small edit.
3. Force-quit the SSH app mid-response, reopen it, run the same command
   again.
4. Confirm the conversation and the edit are both still there, and
   `git diff` on the Mac shows the change.

## Credential and access gaps

- No Anthropic credentials are touched by any of this; `~/.claude-local`
  still has no OAuth login, matching the isolation this whole project is
  built on.
- SSH key material: the phone needs to generate its own keypair and hand
  over only the public half. Nothing here waited on or fabricated a key.
- Turning on Remote Login (already done, not by this work) or Tailscale
  SSH (not done) both require access this agent doesn't have on
  principle -- they're System Settings toggles and a `sudo` command,
  both left for you.
