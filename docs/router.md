# claude-local-router

A single-file Python reverse proxy that sits between Claude Code and the two
inference backends, so `claude-local` can send different kinds of requests to
different places. Stdlib only, no dependencies to install.

## What it does

Claude Code makes two kinds of model calls on every turn: the main
conversation, and a "small fast model" call for things like titles, session
summaries, and context compaction. Both the llama and ollama backends point
both of those at the same PC model, which means the small housekeeping calls
compete with the main turn for the same GPU and add latency to both.

The router looks at the `model` field of every request body and splits them:

- `model: "local-small"` (or whatever `ROUTER_SMALL_MODEL` is set to) goes to
  Ollama on the Mac, model rewritten to the real Ollama tag.
- Everything else goes to the primary upstream, `llama-server` on the PC,
  unchanged.
- If the primary is down, it falls back to the secondary upstream, Ollama on
  the PC, with the model name rewritten to the fallback model.
- If both are down, the client gets a 503 with a message that says exactly
  what to do next, instead of a request that hangs or times out.

On the primary route it also reads Claude Code's `/effort` level and, when
above `low`, turns it into an actual bounded thinking budget for
llama-server (see "Effort and thinking budget" below) -- something the
server has no way to do with what Claude Code sends it directly.

It also does plain reverse-proxy things correctly: SSE responses stream
through live, chunk by chunk, without waiting for the whole response first;
headers like `x-api-key` and `anthropic-version` pass through unchanged;
hop-by-hop headers get stripped; client disconnects are handled without
crashing the server thread.

## Why

**Small-model offload.** Moving titles/summaries/compaction off the PC and
onto the Mac's own Ollama frees the PC's GPU for the actual coding turn, and
removes the queueing delay those housekeeping calls otherwise add in front of
it.

**Auto-fallback.** If `llama-server` on the PC crashes or the PC reboots
mid-session, requests keep working against Ollama instead of the session just
dying. It's a downgrade, not a fix, but it's better than a hard stop.

**Nothing Anthropic.** This project has to stay independent of Levi's actual
Anthropic subscription. The router only ever talks to `ROUTER_PRIMARY`,
`ROUTER_FALLBACK`, and `ROUTER_SMALL_UPSTREAM`, all of which default to
localhost or the Tailscale PC address. There is no code path to
`api.anthropic.com`, no OAuth, no API key handling beyond passing through
whatever header the client sent.

## Starting and stopping

Normal use is through `bin/claude-local` with
`LOCAL_AGENT_BACKEND=router` (see below); it starts the router itself if one
isn't already running. To run it by hand:

    bin/claude-local-router                # daemonize, log to ~/.claude-local/router.log
    bin/claude-local-router --once         # foreground, for debugging or tests
    bin/claude-local-router --port 9999    # different port
    bin/claude-local-router --log FILE     # explicit log path

    bin/claude-local-router-stop           # stop the daemon

Starting it twice is safe. If the port is already answering `/health` with
the router's own shape, the second call prints "already running" and exits 0
instead of erroring. If the port is busy with something else entirely, it
exits 1 and says so.

`GET /health` on the router itself is answered locally, not proxied to any
upstream. That's what makes the idempotent-start check possible, and it's
also a quick way to check the router is alive: `curl 127.0.0.1:8787/health`.

## Environment variables

    ROUTER_PORT                  listen port, default 8787
    ROUTER_SMALL_MODEL           model name that triggers small-model routing,
                                  default local-small
    ROUTER_SMALL_UPSTREAM        where small-model requests go,
                                  default http://127.0.0.1:11434 (Mac Ollama)
    ROUTER_SMALL_UPSTREAM_MODEL  the real Ollama tag to rewrite "model" to,
                                  default local-small (see "The small model" below)
    ROUTER_PRIMARY                default http://100.68.16.117:8080 (PC llama-server)
    ROUTER_FALLBACK               default http://100.68.16.117:11434 (PC Ollama)
    ROUTER_FALLBACK_MODEL         model name to rewrite to on the fallback route,
                                  default gpt-oss-cc:20b
    ROUTER_EFFORT_THINKING       set to 0 to disable the effort -> thinking
                                  budget mapping entirely, default on (primary
                                  route only)
    ROUTER_THINKING_MEDIUM       thinking budget_tokens for effort=medium,
                                  default 2048
    ROUTER_THINKING_HIGH         thinking budget_tokens for effort=high,
                                  default 6144
    ROUTER_THINKING_MAX          thinking budget_tokens for effort=max,
                                  default 12288

Primary health is checked at `/health` (the llama-server convention).
Fallback health is checked at `/api/version` (the Ollama convention, since
Ollama has no `/health` route and 404s on it). Both are cached for 15
seconds so a downed backend doesn't get hit with a health check on every
single request.

## The small model

`local-small` is a derived Ollama model on the Mac: `qwen3.5:4b` (a 4B
Q4_K_M instruct model, about 3.4 GB on disk) with `num_ctx` raised to 32768
and `temperature` set to 0.3. The `num_ctx` override matters for the same
reason it matters everywhere else in this project: Ollama defaults every
model to `num_ctx=4096` and silently truncates anything longer, and Claude
Code's system prompt alone is well past that.

Recreate it any time with:

    curl -s http://127.0.0.1:11434/api/create -d '{
      "model":"local-small",
      "from":"qwen3.5:4b",
      "parameters":{"num_ctx":32768,"temperature":0.3}
    }'

The router also unconditionally overwrites the request's `thinking` field
with `{"type": "disabled"}` on every request it sends to the small model,
whatever the client sent. Qwen3.5 is a hybrid reasoning model that thinks by
default. Claude Code 2.1.235 always sends
`thinking:{"type":"adaptive","display":"omitted"}` on every `/v1/messages`
request now (this was not always true; see the 2026-08-19 update in
`docs/thinking.md`), and Ollama has no idea what `"adaptive"` means, so
leaving that field as sent is the same bug as a request with no `thinking`
field at all -- without the override a plain title/summary call spends its
whole output budget thinking and never actually answers. Measured directly:
a one-sentence summary request with `max_tokens: 200` and no override used
all 200 tokens on an unfinished thinking block and produced no text at all.
With the override it answered in 15 output tokens.

## Effort and thinking budget (primary route only)

Claude Code also sends `output_config:{"effort":"low"|"medium"|"high"|"max"}`
on every request, set by `/effort`, the `effortLevel` setting, or
`CLAUDE_CODE_EFFORT_LEVEL`. llama-server has no code path that reads
`output_config` at all, and doesn't recognize the `"adaptive"` thinking type
Claude Code sends alongside it, so left alone the server just answers with no
thinking regardless of the requested effort. That's correct for `low`, wrong
for anything higher.

On the primary (llama) route only, the router reads `output_config.effort`
and, for `medium`, `high`, or `max`, replaces the `thinking` object and adds
the one `chat_template_kwargs` override that actually flips thinking on for
this server:

    effort=low or absent  -> body left unchanged, no thinking
    effort=medium         -> thinking: {type: enabled, budget_tokens: 2048}
                              chat_template_kwargs: {enable_thinking: true}
    effort=high            -> budget_tokens: 6144
    effort=max                -> budget_tokens: 12288

Env overrides: `ROUTER_THINKING_MEDIUM`, `ROUTER_THINKING_HIGH`,
`ROUTER_THINKING_MAX` change the budgets. `ROUTER_EFFORT_THINKING=0` turns
the whole mapping off and leaves every request unchanged, including
medium/high/max, which is useful for comparing behavior with and without it.
If the request already has its own `chat_template_kwargs`, the router merges
`enable_thinking` into it rather than replacing it outright.

This exists because Claude Code never sends a concrete `budget_tokens` of
its own to a third-party base URL -- only the `adaptive` placeholder -- so
the router is the only place this knob can live short of patching
llama.cpp. The small-model route (Mac Ollama) and the fallback route (PC
Ollama, `gpt-oss-cc:20b`) never get this treatment; `gpt-oss` has its own,
different reasoning-effort handling and is out of scope here. The effective
effort and budget show up in the per-request log line:
`route=primary model=qwen3.6-coder status=200 ms=9454 effort=high
thinking_budget=6144 input_tokens=2 output_tokens=300`.

Verified live against the real PC on 2026-08-19 (llama-server build b10502,
template thinking OFF): a direct request with `budget_tokens=2048` produced
a capped thinking block followed by clean text; `budget_tokens=1` produced
no thinking block at all. End to end through `claude-local -p` in router
mode, the classic bat-and-ball riddle came back correct both ways --
`CLAUDE_CODE_EFFORT_LEVEL=low` answered in 5 output tokens with no thinking
(442ms), `CLAUDE_CODE_EFFORT_LEVEL=high` answered in 93 output tokens with a
visible thinking block (35.7s, most of it spent thinking).

## Wiring into claude-local

    LOCAL_AGENT_BACKEND=router claude-local

sets `ANTHROPIC_BASE_URL=http://127.0.0.1:8787`, the main model to
`qwen3.6-coder`, and the small/fast/haiku model to `local-small`, then starts
the router in the background if it isn't already running. This is not the
default backend yet, only opt-in. The `llama` and `ollama` backends in
`bin/claude-local` are unchanged.

## Verified live against the PC, 2026-08-19

With the PC awake and not mid-game, `claude-local-router` was started
normally (`ROUTER_PRIMARY` at its default, the real `llama-server` on
`100.68.16.117:8080`) and driven through real `LOCAL_AGENT_BACKEND=router
claude-local -p ...` calls from `oc-testbed`, not just direct curl:

- The main turn's request line showed `route=primary` going to the PC,
  correctly, for every call, including the effort-level comparisons above.
- No connection errors to the PC. (Two unrelated `status=404` lines showed
  up in the log for requests with no `model` field; a direct curl confirmed
  those are `llama-server` itself 404ing on a path Claude Code probes that
  the server doesn't implement -- not a router bug, and not new.)
- No `route=small` line appeared in either single-shot `-p` session. Claude
  Code does use the small/fast model for some calls, but neither of these
  one-turn, non-interactive sessions triggered one -- most likely because
  there was no existing session to title or summarize. This is reported as
  observed rather than forced; the small route was separately confirmed
  working (correct rewrite, correct forced `thinking:disabled`, real answer
  back from Mac Ollama) via direct requests to the router earlier in this
  project, just not inside one of these two `-p` calls.

Given the primary route is now confirmed correct against the real PC across
several calls including the effort mapping, and the only unconfirmed piece
is a small-model call happening to land within a single `-p` turn (a
timing/session detail, not a routing question), the remaining risk in
flipping the default is low. It has deliberately not been flipped in
`bin/claude-local` here -- that's a one-line change
(`BACKEND="${LOCAL_AGENT_BACKEND:-llama}"`) worth a longer/interactive
session first, to actually catch a `route=small` line, rather than doing it
off a single-shot test.

## Keeping Ollama running on the Mac

The router's small-model route needs Ollama running on the Mac at
`127.0.0.1:11434`. For a one-off test, `ollama serve` in the background is
enough. To have it survive reboots and terminal closures, the persistent way
is:

    brew services start ollama

That line is documentation, not something this project turns on by itself.
Run it by hand when the small-model route needs to be reliably available.

## Tests

    python3 -m unittest tests.test_router -v

Stdlib `unittest`, no network access beyond loopback: every test spins up
its own fake upstream HTTP server on a free local port and points the
router at that, never at the real PC or the real Mac Ollama. 17 cases,
covering model-based routing, the small-model rewrite (including the
unconditional forced `thinking: disabled`), the effort -> thinking-budget
mapping at each level plus env overrides plus the small/fallback routes
never getting it, SSE passthrough (byte-for-byte, and genuinely incremental
rather than buffered), fallback when the primary is down, 503 when both are
down, and header passthrough.

Two live checks exist outside the automated suite, both run by hand while
building this:

- The small-model route, with `ROUTER_PRIMARY` pointed at a dead local port
  so the PC is never contacted: a real Anthropic-format request with
  `model: local-small` came back correctly for both a plain-text summary and
  a tool-use call, from the Mac's own Ollama. `local-small` was unloaded
  from RAM afterward (`keep_alive: 0`) so it doesn't sit resident when
  nothing's using it.
- The effort mapping and the primary route, against the real PC (see
  "Verified live against the PC" above).
