# Plan: llama-server + Qwen3.6-35B-A3B backend

Spec: ../specs/2026-08-19-llama-server-qwen36-design.md

Work is split into three independent tracks that run in parallel, then a
serial deploy/measure track once SSH to the PC is open.

## Track A: Mac launcher + OpenCode (no PC access needed)
Files: bin/claude-local, config/*, ~/.config/opencode/opencode.json, README.md
1. Add LOCAL_AGENT_BACKEND=llama|ollama to bin/claude-local. llama default.
   llama: base URL http://100.68.16.117:8080, model qwen3.6-coder,
   CTX 65536, MAX_CONTEXT = CTX-10000, health GET /health.
   ollama: current code path byte-for-byte (self-heal included).
2. OpenCode: add provider "llama" (openai-compatible, baseURL
   http://100.68.16.117:8080/v1, model qwen3.6-coder, 64k limit). Do not
   change the default model yet.
3. README: backend switch section, flags, undo. Measured numbers left as
   "to be measured" placeholders that Track D fills in.
4. Verify: `LOCAL_AGENT_BACKEND=ollama claude-local --version` still works;
   `zsh -n bin/claude-local`; `opencode` config still parses.

## Track B: Windows install scripts (no PC access needed to write)
Files: pc/install-llama.ps1, pc/run-qwen36.cmd, pc/register-task.ps1, pc/README.md
1. install-llama.ps1: download latest llama.cpp win-cuda release zip
   (verify the real asset name on GitHub releases), unzip to C:\llama\bin,
   download GGUF (verify exact filename on Hugging Face:
   unsloth/Qwen3.6-35B-A3B-GGUF UD-Q4_K_XL, fallback bartowski Q4_K_M) to
   C:\llama\models, idempotent, prints versions.
2. run-qwen36.cmd: unload any Ollama model (keep_alive 0), then launch
   llama-server with the spec flags, N_CPU_MOE overridable by env var.
3. register-task.ps1: scheduled task at logon, runs run-qwen36.cmd hidden,
   restart on failure. Firewall rule for 8080 restricted to 100.64.0.0/10.
4. Everything idempotent; no secrets; ASCII only so cmd.exe is happy.

## Track C: Benchmark harness (no PC access needed to write)
Files: bench/bench.sh (or .py), bench/README.md
1. speed: POST /v1/chat/completions with ~4k and ~48k prompts, read
   timings (prompt_per_second, predicted_per_second) from llama-server
   response; print tok/s, TTFT.
2. toolcall: send a request with tools and assert the reply contains a
   structured tool_calls entry, not JSON-in-text. Repeat 5x.
3. agent: run claude-local -p on ~/Developer/oc-testbed with (a) the
   9-turn single-file fix and (b) a two-module fix + pytest; time it; check
   git diff touches only intended files; report pass/fail.
4. Output one summary table and a JSON file under bench/results/.

## Track D: Deploy + measure (needs SSH)
1. scp pc/ to the PC, run install-llama.ps1, run-qwen36.cmd.
2. Tune --n-cpu-moe: start 20, lower until nvidia-smi ~15GB at 64k.
3. Run bench; compare against pass bar; record numbers in README.
4. If fail: GLM-4.7-Flash, then Devstral Small 2, same harness.
5. Register scheduled task. Commit.
