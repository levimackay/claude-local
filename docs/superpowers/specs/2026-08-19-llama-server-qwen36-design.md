# claude-local v2: llama-server + Qwen3.6-35B-A3B

Date: 2026-08-19
Status: approved for planning

## Problem

When the Claude Code weekly limit runs out there is no usable free fallback.
The current claude-local setup (Claude Code pointed at Ollama on the gaming PC,
gpt-oss-cc:20b at 98k context) has working tool calls and 64 tok/s but the
model is not smart enough for multi-step, multi-file agentic work. Everything
larger tried so far on Ollama (qwen2.5-coder-32b, qwen-coder-cc:32b) spills to
CPU and is too slow, and qwen2.5-coder-14b breaks tool calling.

## Constraint that drives the design

Hardware: Windows gaming PC, 16GB VRAM NVIDIA (4080 class), Ryzen 7 5800X3D,
32GB DDR4, Ollama 0.32.x, reachable at 100.68.16.117 over Tailscale. Client is
an M2 MacBook Air 16GB.

"Fits in 16GB VRAM" is the wrong constraint. The models that are actually good
at agentic coding in this hardware class are ~30-35B mixture-of-experts with
~3B active parameters. They are 21-24GB at Q4 so they do not fit in VRAM, but
only ~3B parameters fire per token. If attention and KV cache stay on the GPU
and idle experts live in system RAM, decode runs near GPU speed. Ollama cannot
do that split (it offloads whole layers; ollama/ollama#11772 is still open).
llama.cpp can (`--n-cpu-moe`). A 4080 owner reports ~60 tok/s on Qwen3.6-35B-A3B
this way. Our DDR4 is slower than the DDR5 in most reports, so expect less.

## Decision

Replace the inference server with llama.cpp `llama-server` running
Qwen3.6-35B-A3B, and point the existing claude-local launcher at its
Anthropic-compatible `/v1/messages` endpoint. Ollama stays installed as a
fallback and is not modified.

Model: `unsloth/Qwen3.6-35B-A3B-GGUF`, UD-Q4_K_XL (~21GB). If that file is
not published, fall back to bartowski Q4_K_M. Rationale: released April 2026,
Apache 2.0, 256k native context, trained for agentic coding (73.4 SWE-bench
Verified), native tool calling with a llama.cpp chat parser.

Fallback models, same server, tried in order only if the pass bar fails:
GLM-4.7-Flash (30B-A3B, stronger on Terminal-Bench), then Devstral Small 2
(24B dense, fits VRAM, slower, very reliable tool calls).

Harness: Claude Code via claude-local (primary, "as close to Claude Code as
possible" is the goal). OpenCode gets a second provider entry pointing at the
same server so it stays a one-line switch.

## Components

### 1. Server on the PC (`C:\llama`)

- Prebuilt llama.cpp Windows CUDA release zip unpacked to `C:\llama\bin`.
  No compiler, no build.
- Models in `C:\llama\models`. Downloaded with `llama-server -hf` or curl from
  Hugging Face. Need ~25GB free disk.
- Launch script `C:\llama\run-qwen36.cmd`, starting flags:

      llama-server -m C:\llama\models\Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf ^
        --alias qwen3.6-coder ^
        -ngl 99 --n-cpu-moe 20 ^
        --flash-attn on --cache-type-k q8_0 --cache-type-v q8_0 ^
        -c 65536 --jinja ^
        --host 100.68.16.117 --port 8080

  `--n-cpu-moe` is tuned downward until nvidia-smi shows ~15GB used at 64k
  context, then locked in. Bound to the Tailscale IP only, not 0.0.0.0.
- Runs as a Windows scheduled task at logon (or NSSM service) so it survives
  reboots. Only one of llama-server / Ollama can hold the GPU at a time; the
  launch script unloads any Ollama model first via
  `curl http://localhost:11434/api/generate -d '{"model":"...","keep_alive":0}'`
  and otherwise leaves Ollama alone.
- Management from the Mac over SSH (Windows OpenSSH Server, key auth).

### 2. Mac side (`~/Developer/claude-local`)

- `bin/claude-local` gains `LOCAL_AGENT_BACKEND` with values `llama` (new
  default) and `ollama` (today's behaviour, unchanged).
  - `llama`: `ANTHROPIC_BASE_URL=http://100.68.16.117:8080`,
    model `qwen3.6-coder`, `CLAUDE_CODE_MAX_CONTEXT_TOKENS=55536`
    (65536 - 10000 so auto-compact fires before the server truncates),
    health check on `GET /health`.
  - `ollama`: exactly the current code path, including the self-heal that
    recreates gpt-oss-cc:20b.
- `LOCAL_AGENT_URL`, `LOCAL_AGENT_MODEL`, `LOCAL_AGENT_CTX` overrides keep
  working for both backends.
- `MAX_THINKING_TOKENS=0` stays the default. Qwen3.6 supports non-thinking
  mode and tool calls should be fast; thinking can be re-enabled per session
  to compare.
- OpenCode: add a `llama` provider entry (OpenAI-compatible,
  `http://100.68.16.117:8080/v1`, model `qwen3.6-coder`, 64k limit) beside the
  existing Ollama provider. Default model unchanged until the bench passes.
- README updated: new "why Ollama was not enough" section, the
  llama-server flags, the backend switch, measured numbers, undo steps.

### 3. Measurement (pass bar before it becomes the default)

Reuse the benchmark approach from the 2026-08-18 OpenCode session.

1. Decode and prefill tok/s at ~4k and ~48k prompt, from llama-server
   `/metrics` or timings in the response.
2. VRAM split from `nvidia-smi` at idle and at 48k context.
3. The 9-turn read-fix-verify task gpt-oss-cc:20b completes in 57s.
4. A multi-file task gpt-oss fails at (two bugs across two modules plus a
   test run).

Pass: >= 25 tok/s decode at 48k context; tool calls never arrive as plain
JSON text; task 4 completed correctly. Fail: try the fallback models in order,
same harness, before changing anything else.

## Out of scope

- Replacing Ollama entirely or deleting models on the PC.
- Mobile/iPhone access (separate design, docs/2026-08-18-mobile-claude-local-design.md).
- Any change to the paid `claude` command or `~/.claude`.
- vLLM, LM Studio, or a proxy layer (llama-server speaks Anthropic Messages
  natively; a proxy only adds failure modes).

## Risks

- DDR4 bandwidth may land decode nearer 25-35 tok/s than 60. Still above the
  bar and still a smarter model than gpt-oss.
- Long-prompt prefill on CPU-resident experts is slower than decode; first
  message of a session may take 20-40s. Prompt caching (on by default) makes
  later turns cheap.
- If the Anthropic-compatible endpoint in the installed llama.cpp build turns
  out to lack tool-call translation for some edge case, the fallback is
  Claude Code -> OpenCode for that session, not a proxy.

## Needed from Levi before implementation

- Windows OpenSSH Server enabled and `sshd` set to Automatic on the PC.
- Mac public key added to `authorized_keys` (or
  `C:\ProgramData\ssh\administrators_authorized_keys` for an admin account).
- ~25GB free on the PC's drive.
