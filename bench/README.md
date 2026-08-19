# bench

Benchmark harness for claude-local's inference backends (llama-server on the
gaming PC, and the current Ollama fallback). Python 3 stdlib only, no pip
installs. Lives at `bench/bench.py`.

## Why this exists

Before Qwen3.6-35B-A3B on llama-server becomes the default backend, it has
to clear a specific bar. This harness measures that bar and produces a
result file to check against it, both now (against Ollama, to prove the
harness itself works) and later (against llama-server, once it is deployed
on the PC).

## Commands

Run everything from the repo root: `python3 bench/bench.py <subcommand> ...`

### speed

    python3 bench/bench.py speed --url http://100.68.16.117:8080 --model qwen3.6-coder

Sends two non-streaming chat completions to `POST {url}/v1/chat/completions`,
one with roughly a 4,000-token prompt and one with roughly a 48,000-token
prompt (built from real oc-testbed source files plus lorem ipsum padding,
token count estimated as characters divided by 4, which is a rough estimate
and not a real tokenizer count). `max_tokens` is 256 for both.

It reads llama-server's `timings` object from the response
(`prompt_n`, `prompt_ms`, `predicted_n`, `predicted_ms`,
`prompt_per_second`, `predicted_per_second`) and reports TTFT, prefill
tok/s, and decode tok/s from that. Ollama's `/v1` endpoint does not return
a `timings` object, so when one is absent the harness falls back to a
wall-clock measurement instead: total request time and a single blended
tok/s figure (`completion_tokens / wall_seconds`). That blended number
mixes prefill and decode time together and is a lower bound on true decode
speed, not an apples-to-apples figure with the llama-server number. TTFT is
reported as `n/a` in fallback mode because a non-streaming request gives no
way to see when the first token arrived.

### toolcall

    python3 bench/bench.py toolcall --url http://100.68.16.117:8080 --model qwen3.6-coder --n 5

Sends a chat request that defines a `read_file(path)` function tool and
asks a question that requires calling it, `n` times (default 5) against
each of two endpoints:

- `POST {url}/v1/chat/completions` (OpenAI-compatible), checking that the
  reply has a `choices[0].message.tool_calls` entry with a `function.name`
  and JSON-parseable `function.arguments` containing `path`. A reply that
  puts the same information in `message.content` as a text blob instead of
  a structured `tool_calls` entry counts as a fail, that is exactly the
  failure mode this harness exists to catch.
- `POST {url}/v1/messages` (Anthropic-compatible, `x-api-key: x` header),
  checking for a `tool_use` content block with an `input.path` field. This
  is the endpoint Claude Code itself talks to, so it is the one that
  actually matters for claude-local.

Reports pass count out of `n` for each endpoint separately.

### agent

    python3 bench/bench.py agent --backend ollama --task single
    python3 bench/bench.py agent --backend llama  --task multi

Copies `~/Developer/oc-testbed` into a fresh directory under the session
scratchpad, `git init`s and commits it there, then runs:

    LOCAL_AGENT_BACKEND=<backend> claude-local -p "<task prompt>" \
      --output-format json --permission-mode bypassPermissions

with that directory as the working directory, timing the whole run
(15-minute timeout by default, override with `--timeout`).

After the run it checks three things:

1. `git diff --name-only` plus untracked files touched only the file(s) the
   task was scoped to, nothing else.
2. The relevant tests now pass (`tests/test_dates.py` for `single`, the
   full suite for `multi`).
3. `num_turns` and cost, if the `--output-format json` result exposes them
   (it currently reports `num_turns` and `total_cost_usd`; it does not
   expose a tool-call count, so that number is not reported here).

Task prompts, matching the bugs documented in oc-testbed's `AGENTS.md`:

- `single`: fix only the off-by-one in `shop/utils/dates.py` and run
  `tests/test_dates.py`, touching no other file.
- `multi`: fix the refund-quantity bug in `shop/billing/pricing.py` and the
  wrong-field bug in `shop/billing/stripe_webhooks.py` (`_on_refunded`
  reads `obj["id"]` instead of `obj["payment_intent"]`), then run the full
  test suite, touching only those two files.

### all

    python3 bench/bench.py all --backend llama

Runs `speed`, `toolcall` (n=5), and `agent --task multi` against one
backend's defaults, then writes `bench/results/<timestamp>-<backend>.json`
and a matching `.txt` summary with a pass/fail line for each bar (see
below). `--url`/`--model` override the backend's defaults if needed;
`--agent-timeout` controls the agent step's timeout separately from the
per-HTTP-call `--timeout`.

## Pass bar

From the design spec (`docs/superpowers/specs/2026-08-19-llama-server-qwen36-design.md`):

- Decode throughput at the 48k-token prompt is at least 25 tok/s.
- Tool calls arrive as structured `tool_calls` / `tool_use`, never as JSON
  text inside a message, 5 out of 5 times on both the OpenAI-style and
  Anthropic-style endpoints.
- The multi-file task (`agent --task multi`) completes correctly: only the
  two intended files touched, full test suite passes.

If any of these fail against Qwen3.6-35B-A3B, the plan is to try the same
harness against the fallback models (GLM-4.7-Flash, then Devstral Small 2)
before changing anything else.

## Backend defaults

- `llama`: `http://100.68.16.117:8080`, model `qwen3.6-coder`.
- `ollama`: `http://100.68.16.117:11434`, model `gpt-oss-cc:20b`.

These match `bin/claude-local`'s own defaults for each `LOCAL_AGENT_BACKEND`
value. `speed` and `toolcall` need `--url`/`--model` passed explicitly since
they talk to the server directly; `agent` and `all` take `--backend`
instead and resolve the URL/model themselves.

## What this harness cannot determine on its own

- Real token counts. The 4k/48k prompt sizing and the wall-clock fallback's
  `prompt_n` both use characters/4 as an estimate, not the model's actual
  tokenizer, so treat the "48k" label as approximate, not exact.
- VRAM usage. That comes from `nvidia-smi` on the PC directly, not from
  anything the harness can see over HTTP.
- Whether a `tool_calls` pass on `toolcall` means the agent task will
  actually use tools correctly in a long multi-turn session. It is a
  narrow, repeatable check of the specific failure mode (JSON-in-text
  instead of a structured call), not a full agentic eval; `agent` is what
  covers the multi-turn case.
- Tool-call counts per agent run. `claude-local -p --output-format json`
  exposes `num_turns` and cost but not a per-run tool-call tally, so
  `agent`'s report only includes what the JSON result actually contains.

## Known oc-testbed quirk found while verifying this harness

At the time this harness was built, `~/Developer/oc-testbed`'s working tree
already had an uncommitted change to `shop/utils/dates.py`: the last line
of `days_between` read `(parse_iso_date(b) - parse_iso_date(a)).days`
instead of the committed `... .days + 1`. That means the actual off-by-one
bug (present in the last commit, `bea26a0`) was already silently patched
in the working copy before this harness ever ran, and
`tests/test_dates.py` passed against it unmodified. This is not something
`bench.py` did: `agent` only ever copies `oc-testbed` into a scratch
directory, it never writes to the source repo, and `git status` in
`oc-testbed` itself shows the modification predates that copy.

Running `agent --backend ollama --task single` against gpt-oss-cc:20b
confirmed the effect: the model found no failing test and no real bug to
fix, edited only the docstring, and the run still counted as passed
(tests were already green, only the expected file touched). If `single` is
going to be used to gate anything, either commit the existing working-tree
fix or run `git checkout -- shop/utils/dates.py` in oc-testbed first to
restore the real bug before benchmarking. `pricing.py` and
`stripe_webhooks.py` (the `multi` case) do have live, test-failing bugs as
described, unaffected by this.
