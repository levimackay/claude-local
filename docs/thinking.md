# Thinking / effort controls on the llama-server backend

Date: 2026-08-19. Server: llama.cpp build b10502 (Windows Vulkan),
`llama-server` on Qwen3.6-35B-A3B, launched via `run-model.cmd` with
`--jinja --chat-template-kwargs {"enable_thinking":false}` (the default,
`THINKING=0`). Client: `bin/claude-local`, which exports
`MAX_THINKING_TOKENS=0`.

## The facts, with sources

All line numbers are from `ggml-org/llama.cpp` at `master`
(2026-08-19), same lineage as the b10502 release this server runs.

### 1. `/v1/messages` does map `thinking.budget_tokens`, but only to a token cap

In the Anthropic-compatibility layer (`tools/server/server-chat.cpp`,
around line 585), an incoming Anthropic-format request is translated to
the internal OpenAI-style body:

```cpp
// Handle Anthropic-specific thinking param
if (body.contains("thinking")) {
    json thinking = json_value(body, "thinking", json::object());
    std::string thinking_type = json_value(thinking, "type", std::string());
    if (thinking_type == "enabled") {
        int budget_tokens = json_value(thinking, "budget_tokens", 10000);
        oai_body["thinking_budget_tokens"] = budget_tokens;
    }
}
```

That value flows into `tools/server/server-common.cpp` (~line 1350):

```cpp
int reasoning_budget = json_value(body, "reasoning_budget_tokens",
                       json_value(body, "thinking_budget_tokens", -1));
if (reasoning_budget == -1) {
    reasoning_budget = opt.reasoning_budget;   // server's --reasoning-budget flag
}

if (!chat_params.thinking_end_tags.empty()) {
    llama_params["reasoning_budget_tokens"]    = reasoning_budget;
    llama_params["reasoning_budget_start_tag"] = chat_params.thinking_start_tag;
    llama_params["reasoning_budget_end_tags"]  = chat_params.thinking_end_tags;
    llama_params["reasoning_budget_message"]   = json_value(body, "reasoning_budget_message", opt.reasoning_budget_message);
}
```

This block runs **whenever the chat template defines thinking tags at
all** -- regardless of whether thinking is actually enabled for this
request. `budget_tokens` only controls how many tokens the sampler lets
a thinking block run before it forcibly injects the end-of-thinking
sequence (`common/reasoning-budget.cpp`: states IDLE -> COUNTING ->
FORCING). It is a cap on thinking, not a switch that turns thinking on.

### 2. What actually turns thinking on or off is `chat_template_kwargs.enable_thinking`, and it is NOT set by the Anthropic `thinking` field

Still in `server-chat.cpp` (~line 578), the Anthropic-to-OpenAI
translator only copies a fixed allowlist of fields through verbatim:

```cpp
for (const auto & key : {"temperature", "top_p", "top_k", "stream", "chat_template_kwargs"}) {
    if (body.contains(key)) {
        oai_body[key] = body.at(key);
    }
}
```

`chat_template_kwargs` is copied through only if the *client* put it in
the request body. The Anthropic `thinking` object is handled completely
separately (fact 1) and never writes into `chat_template_kwargs`. So
sending `thinking: {type: "enabled", budget_tokens: N}` on `/v1/messages`
does **not** flip `enable_thinking` to `true`.

Server-side, `enable_thinking` resolution happens in
`server-common.cpp` (~line 1287-1319):

```cpp
inputs.enable_thinking = opt.enable_thinking;              // server startup default
auto chat_template_kwargs_object = json_value(body, "chat_template_kwargs", json::object());
inputs.chat_template_kwargs = opt.chat_template_kwargs;     // server startup default map
for (const auto & item : chat_template_kwargs_object.items()) {
    inputs.chat_template_kwargs[item.key()] = item.value().dump();   // per-request overrides
}
auto enable_thinking_kwarg = json_value(inputs.chat_template_kwargs, "enable_thinking", std::string(""));
if (enable_thinking_kwarg == "true")  inputs.enable_thinking = true;
else if (enable_thinking_kwarg == "false") inputs.enable_thinking = false;
```

`opt.enable_thinking` / `opt.chat_template_kwargs` come from the
server's `--chat-template-kwargs` launch flag (`run-model.cmd`'s
`THINK_ARGS`). A per-request `chat_template_kwargs.enable_thinking` in
the JSON body **would** override that default -- but Claude Code never
sends `chat_template_kwargs`; that's not a field in the Anthropic
Messages schema. Only a hand-crafted `curl` body can exercise it (see
the test plan below).

**Conclusion: with this server, whether the model thinks at all is set
entirely by the launch flag, not by anything Claude Code can send.**
`thinking.budget_tokens` from Claude Code can only ever cap thinking
that the server-side template default already permits.

### 3. Claude Code's `/effort` does nothing against this backend

The Claude API docs (`platform.claude.com/docs/en/build-with-claude/effort`)
show effort is sent as a **nested** field, `output_config.effort`, not a
top-level field and not part of the `thinking` object:

```json
{"model": "...", "max_tokens": 4096, "messages": [...],
 "output_config": {"effort": "medium"}}
```

Searching the entire `tools/server/` tree in llama.cpp for
`output_config` returns nothing -- there is no handling code for it at
all, on `/v1/messages` or `/v1/chat/completions`. The only "effort"
concept llama-server understands is `reasoning.effort` on the
`/v1/responses`-style endpoint (`server-chat.cpp` ~line 287,
`reasoning_effort` -> passed to the chat template as a string), which is
a different endpoint from the one claude-local uses, and a different
request shape from what Claude Code's `/effort` sends.

**Conclusion: `/effort` in Claude Code is a no-op against llama-server.**
Whatever level is set, the field is either dropped (unrecognized JSON
key, server ignores unknown fields) or never reaches a code path that
does anything with it.

### 4. `MAX_THINKING_TOKENS=0` and third-party providers

Claude Code's own docs (`code.claude.com/docs/en/settings`,
`alwaysThinkingEnabled`):

> To force thinking off regardless of this setting, set
> `MAX_THINKING_TOKENS=0` in `env`, which disables thinking on the
> Anthropic API except on Fable 5, which cannot have thinking turned
> off. **On third-party providers this omits the `thinking` parameter
> instead**, and adaptive-reasoning models may still think.

`bin/claude-local` sets `ANTHROPIC_BASE_URL` to the llama-server URL,
which makes Claude Code treat it as a third-party provider. So today,
`MAX_THINKING_TOKENS=0` means Claude Code sends **no `thinking` field at
all** in the request body -- not `thinking: {budget_tokens: 0}`. Given
fact 2, this makes no practical difference either way: the server-side
`enable_thinking:false` launch flag already prevents thinking regardless
of what Claude Code sends.

### 5. Why a stray `</think>` can leak into content at `--reasoning-budget 0`

The reasoning-budget sampler (`common/reasoning-budget.cpp`) is armed
whenever the chat template defines thinking tags -- independent of
`enable_thinking` (see fact 1's code: the `if (!chat_params.thinking_end_tags.empty())`
guard has nothing to do with `enable_thinking`). It watches the raw
token stream for the thinking *start* tag sequence. With
`--reasoning-budget 0`, the moment it detects a start-tag match it
transitions straight to FORCING and injects the forced end-of-thinking
sequence into the output.

Qwen3.6, like other "hybrid" reasoning models, has non-zero probability
of emitting a stray `<think>`/`</think>` token even when
`enable_thinking:false` suppressed the template's own thinking
scaffolding (no prompt-side invitation to think, but the token is still
in-vocabulary and can appear). When that happens with
`--reasoning-budget 0` set, the sampler's forced end-tag gets spliced
into the token stream. Since `enable_thinking` was false, the server's
content-vs-reasoning splitter was never expecting a reasoning block in
this response, so the forced tag (and whatever partial text surrounds
it) shows up as literal text in `message.content` / the Anthropic `text`
block instead of being routed to `reasoning_content` / a `thinking`
block. That is the leak the team saw. It is a real interaction between
two independent mechanisms (`enable_thinking` at the template layer,
`reasoning-budget` at the sampler layer), not a single documented "off"
switch -- the fix is to leave `--reasoning-budget` at its default (`-1`,
unrestricted) whenever `enable_thinking:false` is what's actually doing
the suppression, rather than layering a `0` budget on top.

### 6. How thinking is returned on `/v1/messages` (when it is enabled)

Confirmed against `tools/server/tests/unit/test_compat_anthropic.py`
(`test_anthropic_thinking_streaming`, `test_anthropic_thinking_non_streaming`):
a `thinking` content block appears first in `content`, containing a
`thinking` string field and a `signature` field (required by the
Anthropic schema); a `text` block follows. In streaming mode, a
`content_block_start` with `content_block.type == "thinking"` at index
0, then `content_block_delta` events of type `thinking_delta`, then a
`signature_delta` before the block closes.

## Design

**Update, 2026-08-19: per-request control is now available, through the
router, not a server patch.** The idea flagged as out of scope below
(patching `tools/server/server-chat.cpp` to promote `thinking.type ==
"enabled"` into `chat_template_kwargs.enable_thinking = "true"`) turned
out to be doable without touching the vendored llama.cpp at all --
`bin/claude-local-router` does the same translation one layer up, at the
proxy, before the request ever reaches `llama-server`.

Two things confirmed live that day, with Claude Code 2.1.235, changed the
picture from what fact 4 above assumed:

- Claude Code no longer omits the `thinking` field against a third-party
  base_url. Every `/v1/messages` request now carries
  `thinking:{type:"adaptive",display:"omitted"}`, plus
  `output_config:{effort:"low"|"medium"|"high"|"max"}` (set by `/effort`,
  the `effortLevel` setting, or `CLAUDE_CODE_EFFORT_LEVEL`) and an
  `anthropic-beta` header listing `effort-2025-11-24`.
- llama-server understands neither of those on its own. `"adaptive"`
  isn't a thinking type it recognizes, and there is still no code path
  for `output_config` (fact 3 still holds). Left alone, with the
  server's template thinking OFF, that combination just answers with no
  thinking at all no matter what effort was requested -- correct for
  effort=low, wrong for medium/high/max.

So the router reads `output_config.effort` on the primary (llama) route
only and, for medium/high/max, replaces the adaptive `thinking` object
with an explicit one and adds the `chat_template_kwargs` override that
fact 2 already identified as the real switch:

    thinking                              -> {"type": "enabled", "budget_tokens": N}
    chat_template_kwargs.enable_thinking  -> true

    effort=low or absent   -> body left unchanged, no thinking
    effort=medium          -> N = 2048   (ROUTER_THINKING_MEDIUM)
    effort=high             -> N = 6144   (ROUTER_THINKING_HIGH)
    effort=max                -> N = 12288  (ROUTER_THINKING_MAX)
    ROUTER_EFFORT_THINKING=0 disables the mapping entirely

Verified live against the PC (build b10502, template thinking still OFF)
on 2026-08-19: a direct request with `budget_tokens=2048` produced a
capped thinking block followed by clean text (684 output tokens);
`budget_tokens=1` produced no thinking block at all. End to end through a
real `claude-local -p` call routed through the router, the bat-and-ball
riddle came back correct both ways -- `CLAUDE_CODE_EFFORT_LEVEL=low` in 5
output tokens with no thinking, `CLAUDE_CODE_EFFORT_LEVEL=high` in 93
output tokens with a visible capped thinking block.

This only applies to the router's primary route. The small-model route
(Mac Ollama) and the fallback route (PC Ollama, `gpt-oss-cc:20b`) are
left alone -- gpt-oss has its own, different reasoning-effort handling
and is out of scope here. Full mechanism, env vars, and the request log
format are in `docs/router.md`.

It does not remove the plain `llama` backend's limitation, though.
`bin/claude-local` with no router in front still talks to `llama-server`
directly, and Claude Code still never sends a concrete `budget_tokens` of
its own to a third-party URL, only the `adaptive` object. Without a proxy
in the middle to translate that, the plain llama backend still needs the
launcher-level on/off switch below, which requires a server restart to
change.

**The launcher-level on/off switch (plain `llama` backend, no router in
front) -- still the only option without the router, and still requires a
server restart to change:**

- `LOCAL_AGENT_THINKING` env var on `bin/claude-local`, values `on` /
  `off` (default `off`, matching today's behavior).
  - `off` (default): `MAX_THINKING_TOKENS=0`, as today. Third-party
    provider path means Claude Code sends no `thinking` field; harmless
    either way per fact 4, but kept explicit and unchanged so nothing
    about the existing behavior shifts silently.
  - `on`: leaves `MAX_THINKING_TOKENS` unset, so Claude Code uses its
    own default thinking budget and will send a `thinking` field. This
    only has any effect if the server is *also* running with
    `THINKING=1` (i.e. launched without `--chat-template-kwargs
    {"enable_thinking":false}`) -- see fact 2. `claude-local` cannot
    change that remotely without SSHing to the PC, which is off-limits
    right now, so `LOCAL_AGENT_THINKING=on` prints a one-line reminder
    of the exact restart command instead of silently doing nothing.
- On the PC side, `run-model.cmd` already has exactly the matching
  half of this switch: `THINKING=1` (env var, see the file's existing
  comment) drops `--chat-template-kwargs {"enable_thinking":false}`
  entirely, which is the correct behavior per fact 2 and needed no
  change. **`run-model.cmd` was left untouched.** One thing worth
  doing at the next restart, not done here: also make sure
  `--reasoning-budget` is left at its default (`-1`) rather than `0`
  when `THINKING=1`, per fact 5 -- currently the script never sets
  `--reasoning-budget` explicitly either way, so it already inherits
  the safe default; this is a note to future-you not to add
  `--reasoning-budget 0` back without also setting
  `enable_thinking:true`.

Restart command, to run when SSH access is next allowed (see
`pc/README.md` for the full remote-management pattern):

```
ssh <windows-host> "powershell -Command \"Get-Process llama-server -ErrorAction SilentlyContinue | Stop-Process -Force\""
ssh <windows-host> "powershell -Command \"[Environment]::SetEnvironmentVariable('THINKING','1','User')\""
ssh <windows-host> "powershell -ExecutionPolicy Bypass -File C:\llama\register-task.ps1"
ssh <windows-host> "powershell -Command \"Start-ScheduledTask -TaskName llama-server\""
```

(Setting `THINKING` as a User env var, not just for one SSH session, so
the scheduled task also picks it up at next logon -- `run-model.cmd`
reads it from the process environment via `if not defined THINKING`.)

## Verify later

Do this once the server is reachable again (not now -- the gaming PC is
off-limits per the current hard rule).

### A. Confirm today's `enable_thinking:false` default actually suppresses thinking

```bash
curl -s http://100.68.16.117:8080/v1/messages \
  -H 'content-type: application/json' \
  -d '{"model":"qwen3.6-coder","max_tokens":200,
       "messages":[{"role":"user","content":"What is 2+2? Answer in one word."}]}' | jq .
```

Expected: `content` has exactly one `text` block, no `thinking` block,
no stray `<think>`/`</think>` in the text.

### B. Confirm `thinking.budget_tokens` alone does NOT enable thinking (fact 2)

```bash
curl -s http://100.68.16.117:8080/v1/messages \
  -H 'content-type: application/json' \
  -d '{"model":"qwen3.6-coder","max_tokens":200,
       "thinking":{"type":"enabled","budget_tokens":500},
       "messages":[{"role":"user","content":"What is 2+2? Answer in one word."}]}' | jq .
```

Expected (while server still has `enable_thinking:false` baked in): same
as test A -- still no `thinking` block. If a `thinking` block *does*
appear, fact 2's read of the source was wrong for this build and the
design above needs revisiting.

### C. Confirm the per-request override in fact 2 actually works

```bash
curl -s http://100.68.16.117:8080/v1/messages \
  -H 'content-type: application/json' \
  -d '{"model":"qwen3.6-coder","max_tokens":500,
       "thinking":{"type":"enabled","budget_tokens":500},
       "chat_template_kwargs":{"enable_thinking":"true"},
       "messages":[{"role":"user","content":"What is 2+2? Think step by step."}]}' | jq .
```

Expected: first content block `type: "thinking"` with a non-empty
`thinking` string and a `signature` field, then a `text` block. If this
works, it's a real per-request thinking toggle available to any raw HTTP
client today -- just not to Claude Code, which never sends
`chat_template_kwargs`.

### D. After restarting the server with `THINKING=1` (see above), confirm the launcher's `on` mode round-trips through Claude Code

```bash
LOCAL_AGENT_THINKING=on claude-local -p "What is 2+2?" --output-format json | jq '.usage'
```

Expected: `usage.output_tokens_details.thinking_tokens` (or whatever the
installed Claude Code version actually names it -- confirm the exact key
by inspecting the full JSON output once, then pin it here) is greater
than 0. Compare against:

```bash
LOCAL_AGENT_THINKING=off claude-local -p "What is 2+2?" --output-format json | jq '.usage'
```

which should show it at 0 or absent.

### E. Confirm `/effort` is genuinely a no-op (fact 3)

Inside a `claude-local` session, run `/effort max`, ask a trivial
question, and capture the raw request with a local proxy or
`--output-format json` usage stats. Expect no observable difference in
token spend or behavior versus `/effort low`, since llama-server has no
code path for `output_config.effort`. If a difference does show up, it
means either Claude Code silently falls back to some other signal for
unrecognized models, or a newer llama.cpp release added
`output_config` support since this doc was written -- re-check the
source with `gh search code "output_config" --repo ggml-org/llama.cpp`.

### F. The candidate that might give real per-request control (untested)

Facts 1 and 5 together suggest a third configuration nobody has measured
yet: launch with thinking ENABLED in the template (`THINKING=1`) and a
server-wide `--reasoning-budget 0`. In that shape the splitter expects a
reasoning block, the budget sampler closes it immediately, so the default
reply should be clean with an empty think block, and a request that
carries `thinking.budget_tokens` (which is what `MAX_THINKING_TOKENS=N`
makes Claude Code send) should raise the cap for that request only. If it
holds, `LOCAL_AGENT_THINKING=on` becomes a per-session knob with no server
restart, and the launcher should set `MAX_THINKING_TOKENS` to a real budget
(start at 4096) instead of unsetting it. Test exactly like A through D but
with the server in this configuration, and watch for the stray
`</think>` in text blocks; if it appears in this shape too, the idea is
dead and the fallback design above stands.

## Out of scope, flagged for a future server-side change

Making `/effort` and `thinking.budget_tokens` actually control thinking
per-request (rather than only via server restart) would require a small
patch to `tools/server/server-chat.cpp`'s Anthropic body translator: when
`thinking.type == "enabled"`, also set
`oai_body["chat_template_kwargs"]["enable_thinking"] = "true"` (and the
inverse for `type == "disabled"` or absent, once `enable_thinking:false`
is the server's baked-in default). That's a real code change to a
vendored dependency, not something to carry as a local patch without
buy-in -- noted here, not done.
