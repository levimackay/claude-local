# The local profile

What `bin/sync-profile` puts into `~/.claude-local` so that `claude-local`
feels like the normal `claude` command -- same skills, slash commands,
agents, global CLAUDE.md, keybindings, status line, and a curated plugin
set -- minus Anthropic credentials and minus the heavy plugins.

## What gets synced, and how

Run `bin/sync-profile` any time `~/.claude` changes. It is read-only on
`~/.claude` and never touches `~/.claude.json` or the keychain. Safe to
re-run; a second run with nothing changed is a no-op (exit 0, no file
writes, no plugin installs).

- **CLAUDE.md** -- copied from `~/.claude/CLAUDE.md`, with a short "Local
  model notes" section appended (64k context, keep answers short, prefer
  grep/targeted reads over whole-file reads, no Remote Control or other
  cloud-dependent features). Re-running strips and re-appends that section
  rather than duplicating it, so the user's own content is never touched
  and never grows a second copy of the notes.
- **agents/** -- all of them, `rsync --delete`.
- **commands/** -- all of them, `rsync --delete`.
- **skills/** -- all of them, `rsync --delete`, no split between "core"
  and "optional" any more. See "Why all skills" below.
- **settings.json** -- generated deterministically by a `python3` step
  embedded in `sync-profile`, not hand-edited. It starts from whatever is
  already in the local file (so unmanaged keys like `enabledPlugins`,
  which the `claude plugin` commands own, survive), then sets:
  - `includeCoAuthoredBy: false`
  - `permissions.defaultMode: acceptEdits`
  - `permissions.allow`: the union of `~/.claude/settings.json`,
    `~/.claude/settings.local.json`, and whatever was already local,
    de-duplicated, with any entry that references `claude-mem` filtered
    out
  - `effortLevel: low`
  - `theme`: copied from the source
  - `statusLine`: copied from the source if present; if its command
    points at a script under `~/.claude/scripts/`, the script is copied
    into `~/.claude-local/scripts/` and the command path is rewritten to
    match
  - `keybindings`: copied from the source if present
  - Never copied: `hooks`, `env`, `model`, or any `enabledPlugins` entry
    naming `claude-mem`.
  - As of this sync there is no `statusLine` or `keybindings.json` in
    `~/.claude` to carry over -- the logic is there and exercised by unit
    behavior, just currently a no-op.
- **plugins** -- installed and reconciled with `claude plugin
  marketplace add` / `claude plugin install` / `claude plugin uninstall`,
  driven by `CLAUDE_CONFIG_DIR=~/.claude-local`. The script diffs the
  curated list below against `claude plugin list` output and only acts on
  the delta, so re-running with nothing changed does not touch the
  network.

## The curated plugin set, and why

Installed:

- `superpowers` (from superpowers-marketplace)
- `commit-commands` @claude-plugins-official
- `code-review` @claude-plugins-official
- `feature-dev` @claude-plugins-official
- `pr-review-toolkit` @claude-plugins-official
- `code-simplifier` @claude-plugins-official
- `ralph-loop` @claude-plugins-official
- `hookify` @claude-plugins-official
- `claude-md-management` @claude-plugins-official
- `session-report` @claude-plugins-official
- `skill-creator` @claude-plugins-official
- `frontend-design` @claude-plugins-official

Explicitly excluded, and why:

- `vercel` -- needs a Vercel account/token this profile has no reason to hold
- `supabase` -- needs a Supabase project/token, same reason
- `chrome-devtools-mcp` -- an MCP server; blocked anyway by --strict-mcp-config (below)
- `claude-mem` -- talks to an external memory service; the whole point of this profile is no network dependency beyond the local model
- `impeccable` -- heavy, client-design-specific workflow, not a coding fallback
- `web-studio` -- same, heavy and client-site-specific
- `web-studio-backend` -- same
- `tenbillion` -- same, and it's a local directory-sourced marketplace tied to one machine's project layout
- `headroom` -- disabled in the source profile too (enabledPlugins: false)
- `swift-lsp` -- project-specific tooling, not general-purpose
- `claude-code-setup` -- a setup/onboarding plugin, not needed once a profile exists
- `security-guidance` -- fine in itself, but not part of the curated minimal set; add by hand if a session needs it

Plugins are the actual prompt-size driver (skills are not -- see below), so
this list is kept short on purpose. Add to it by hand with
`CLAUDE_CONFIG_DIR=~/.claude-local claude plugin install <name>@<marketplace>`
for a one-off session; `sync-profile` will uninstall it again on the next
run unless it's added to `WANTED_PLUGINS` in the script.

## Why all skills, no split

An earlier version of this script split skills into `skills/` (a hand-picked
"core" set) and `skills-optional/` (everything else, including ~70 pure
visual-style skills like `bento`, `brutalism`, `cafe`), on the assumption
that a big skills catalog would eat into the 64k context budget.

Measurement disproved that in `-p` mode: 5 skills and 72 skills both
measured at essentially identical total prompt cost, ~23.4k tokens. Skill
*descriptions* in the catalog are cheap; the model only pays for the full
body of a skill once it's actually invoked. There was no token reason to
withhold any of them, so the split is gone and everything syncs into
`skills/`.

That measurement was taken in headless `-p` mode. It has not yet been
re-verified in a normal interactive session, which is the "verify later"
item below.

## MCP servers are blocked at the launcher, not the profile

`bin/claude-local` runs Claude Code with:

    --mcp-config ~/.claude-local/empty-mcp.json --strict-mcp-config

Per `claude --help`, `--strict-mcp-config` makes Claude Code "only use MCP
servers from --mcp-config, ignoring all other MCP configurations." Combined
with `empty-mcp.json` containing `{"mcpServers": {}}`, this means even a
plugin that ships its own MCP server (chrome-devtools-mcp, supabase, the
claude-mem search server) cannot load one in a claude-local session,
independent of whether the plugin itself is installed. The plugin-exclusion
list above is belt-and-suspenders on top of this, not the only thing
stopping those servers from loading.

## How to re-run

    cd ~/Developer/claude-local
    ./bin/sync-profile

Or let `install.sh` do it -- `install.sh` calls `sync-profile` as its last
step, so a fresh `./install.sh` also brings `~/.claude-local` up to date.

Env override during a sync: none currently defined. (The old
`SYNC_INCLUDE_DESIGN_SKILLS` override no longer applies now that all skills
sync by default.)

## Verify later, when the gaming PC is free

Nothing above touches the model. These do, and need the PC awake and free
of an active gaming session:

1. Measure first-prompt token cost for real:

       cd /tmp && claude-local -p "say hi" --output-format json

   Read `usage.input_tokens` plus `usage.cache_read_input_tokens` from the
   JSON output. Target: <= 28k total. (23.4k was measured for the skills
   catalog alone in isolation; this number also includes the system
   prompt, tool definitions, the 12-plugin catalog, and CLAUDE.md, so it
   should be checked as a whole, not assumed from the skills number alone.)
2. Confirm a plugin slash command actually resolves in a real session --
   e.g. `/commit` or `/ralph-loop` -- not just that the plugin shows as
   installed in `claude plugin list`.
3. Confirm the appended "Local model notes" section is actually visible to
   the model (ask it what context window it thinks it has, or similar) --
   this repo has only verified the file on disk, not what the model does
   with it.
4. If step 1 comes in over budget, the biggest lever left is trimming
   `WANTED_PLUGINS` in `bin/sync-profile`, not the skills list -- skills
   were already measured as free.
