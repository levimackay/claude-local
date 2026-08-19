#!/usr/bin/env python3
"""Benchmark harness for claude-local backends (llama-server / Ollama).

Stdlib only. No pip installs. See bench/README.md for usage and the pass
bar this is measured against.

Subcommands:
  speed     prefill/decode throughput and TTFT at ~4k and ~48k token prompts
  toolcall  structured tool-call correctness, OpenAI and Anthropic endpoints
  agent     runs claude-local against a real oc-testbed fix-and-test task
  all       runs everything, writes bench/results/<ts>-<backend>.json
"""

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
RESULTS_DIR = BENCH_DIR / "results"
TESTBED_SRC = Path("/Users/levimackay/Developer/oc-testbed")
SCRATCHPAD = Path(
    "/private/tmp/claude-501/-Users-levimackay/7213a398-34f6-4fde-a5af-1d8ae3e5e44d/scratchpad"
)

BACKEND_DEFAULTS = {
    "llama": {
        "url": "http://100.68.16.117:8080",
        "model": "qwen3.6-coder",
    },
    "ollama": {
        "url": "http://100.68.16.117:11434",
        "model": "gpt-oss-cc:20b",
    },
    "router": {
        "url": "http://127.0.0.1:8787",
        "model": "qwen3.6-coder",
    },
}

PASS_BAR_DECODE_TOKS = 25.0
PASS_BAR_TOOLCALL_N = 5

LOREM = (
    "Lorem ipsum dolor sit amet, consectetur adipiscing elit. Sed do eiusmod "
    "tempor incididunt ut labore et dolore magna aliqua. Ut enim ad minim "
    "veniam, quis nostrud exercitation ullamco laboris nisi ut aliquip ex ea "
    "commodo consequat. Duis aute irure dolor in reprehenderit in voluptate "
    "velit esse cillum dolore eu fugiat nulla pariatur. Excepteur sint "
    "occaecat cupidatat non proident, sunt in culpa qui officia deserunt "
    "mollit anim id est laborum. "
)


# --------------------------------------------------------------------------
# token estimate / prompt building
# --------------------------------------------------------------------------

def est_tokens(text: str) -> int:
    """Rough token estimate: chars / 4. Good enough for a benchmark harness,
    not a real tokenizer."""
    return max(1, len(text) // 4)


def build_filler_text(target_chars: int) -> str:
    """Real text (oc-testbed source) + lorem ipsum padding, looped and
    truncated to exactly target_chars."""
    chunks = []
    if TESTBED_SRC.exists():
        for path in sorted(TESTBED_SRC.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            try:
                chunks.append(f"# ---- {path.relative_to(TESTBED_SRC)} ----\n")
                chunks.append(path.read_text(errors="ignore"))
                chunks.append("\n\n")
            except OSError:
                continue
    real_text = "".join(chunks) or LOREM

    out = []
    total = 0
    # alternate real source and lorem so the material isn't just one repeated
    # block, closer to what a real long prompt looks like
    pool = [real_text, LOREM]
    i = 0
    while total < target_chars:
        piece = pool[i % 2]
        out.append(piece)
        total += len(piece)
        i += 1
    text = "".join(out)[:target_chars]
    return text


def build_prompt(target_tokens: int) -> str:
    target_chars = target_tokens * 4
    filler = build_filler_text(target_chars)
    return (
        "Here is a dump of source files from a small Python project, "
        "followed by filler text.\n\n"
        f"{filler}\n\n"
        "In one sentence, what does this project appear to do? "
        "Answer briefly."
    )


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

def http_post_json(url: str, payload: dict, headers: dict = None, timeout: float = 180.0):
    """POST JSON, return (status_code, parsed_json_or_none, raw_text, elapsed_s)."""
    data = json.dumps(payload).encode("utf-8")
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        status = e.code
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        elapsed = time.monotonic() - t0
        return None, None, str(e), elapsed
    elapsed = time.monotonic() - t0
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = None
    return status, parsed, raw, elapsed


def http_get(url: str, timeout: float = 10.0):
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return None, str(e)


# --------------------------------------------------------------------------
# speed
# --------------------------------------------------------------------------

def find_timings(parsed: dict):
    """llama-server puts a `timings` object with prompt_n, prompt_ms,
    predicted_n, predicted_ms, prompt_per_second, predicted_per_second either
    at the top level of the response or nested under a few known spots.
    Ollama's /v1 endpoint has no such field. Returns dict or None."""
    if not isinstance(parsed, dict):
        return None
    for spot in (parsed, parsed.get("usage") or {}):
        t = spot.get("timings") if isinstance(spot, dict) else None
        if isinstance(t, dict) and t:
            return t
    choices = parsed.get("choices") or []
    if choices and isinstance(choices[0], dict):
        t = choices[0].get("timings")
        if isinstance(t, dict) and t:
            return t
    return None


def run_speed_case(url: str, model: str, target_tokens: int, max_tokens: int, timeout: float):
    prompt = build_prompt(target_tokens)
    est_prompt_tokens = est_tokens(prompt)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "stream": False,
    }
    status, parsed, raw, elapsed = http_post_json(
        f"{url.rstrip('/')}/v1/chat/completions", payload, timeout=timeout
    )

    result = {
        "target_tokens": target_tokens,
        "est_prompt_tokens": est_prompt_tokens,
        "status": status,
        "wall_s": round(elapsed, 3),
        "ok": status == 200,
    }
    if status != 200:
        result["error"] = raw[:500] if raw else "no response"
        return result

    usage = (parsed or {}).get("usage") or {}
    completion_tokens = usage.get("completion_tokens")
    prompt_tokens = usage.get("prompt_tokens")

    timings = find_timings(parsed or {})
    if timings:
        result["source"] = "llama-server timings"
        result["ttft_ms"] = timings.get("prompt_ms")
        result["prefill_tok_s"] = timings.get("prompt_per_second")
        result["decode_tok_s"] = timings.get("predicted_per_second")
        result["prompt_n"] = timings.get("prompt_n")
        result["predicted_n"] = timings.get("predicted_n")
    else:
        # wall-clock fallback (Ollama /v1 and anything else without timings).
        # Non-streaming means we cannot isolate TTFT from decode time, so we
        # report a single blended tok/s across the whole request and say so.
        result["source"] = "wall-clock fallback (no timings in response)"
        result["ttft_ms"] = None
        ptoks = prompt_tokens if prompt_tokens is not None else est_prompt_tokens
        ctoks = completion_tokens if completion_tokens is not None else None
        result["prompt_n"] = ptoks
        result["predicted_n"] = ctoks
        result["prefill_tok_s"] = None
        if ctoks and elapsed > 0:
            result["decode_tok_s"] = round(ctoks / elapsed, 2)
            result["decode_tok_s_note"] = "blended prefill+decode, non-streaming"
        else:
            result["decode_tok_s"] = None
    return result


def cmd_speed(args):
    print(f"speed: url={args.url} model={args.model}")
    results = []
    for target in (4000, 48000):
        print(f"  running {target}-token case ...")
        r = run_speed_case(args.url, args.model, target, args.max_tokens, args.timeout)
        results.append(r)
        if r["ok"]:
            ttft = r.get("ttft_ms")
            ttft_s = f"{ttft/1000:.2f}s" if isinstance(ttft, (int, float)) else "n/a"
            pref = r.get("prefill_tok_s")
            dec = r.get("decode_tok_s")
            print(
                f"    prompt~{target}: TTFT={ttft_s} "
                f"prefill={pref if pref is not None else 'n/a'} tok/s "
                f"decode={dec if dec is not None else 'n/a'} tok/s "
                f"[{r['source']}]"
            )
        else:
            print(f"    prompt~{target}: FAILED status={r['status']} {r.get('error','')[:200]}")
    return {"command": "speed", "url": args.url, "model": args.model, "cases": results}


# --------------------------------------------------------------------------
# toolcall
# --------------------------------------------------------------------------

OPENAI_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read the contents of a file from disk.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Absolute file path"}},
                "required": ["path"],
            },
        },
    }
]

ANTHROPIC_TOOLS = [
    {
        "name": "read_file",
        "description": "Read the contents of a file from disk.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Absolute file path"}},
            "required": ["path"],
        },
    }
]

TOOLCALL_PROMPT = (
    "You must check the contents of the file /etc/hostname before answering. "
    "Use the read_file tool to read it, then tell me what it contains."
)


def check_openai_toolcall(url: str, model: str, timeout: float):
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": TOOLCALL_PROMPT}],
        "tools": OPENAI_TOOLS,
        "max_tokens": 300,
        "stream": False,
    }
    status, parsed, raw, elapsed = http_post_json(
        f"{url.rstrip('/')}/v1/chat/completions", payload, timeout=timeout
    )
    if status != 200 or not parsed:
        return False, f"http {status}: {(raw or '')[:200]}"
    choices = parsed.get("choices") or []
    if not choices:
        return False, "no choices in response"
    message = choices[0].get("message") or {}
    tool_calls = message.get("tool_calls")
    if not tool_calls:
        content = message.get("content") or ""
        return False, f"no tool_calls field; content={content[:150]!r}"
    for tc in tool_calls:
        fn = tc.get("function") or {}
        args_raw = fn.get("arguments")
        if not isinstance(args_raw, str):
            return False, f"arguments not a string: {args_raw!r}"
        try:
            args_parsed = json.loads(args_raw)
        except json.JSONDecodeError:
            return False, f"arguments not valid JSON: {args_raw!r}"
        if "path" not in args_parsed:
            return False, f"arguments missing 'path': {args_parsed!r}"
    return True, "ok"


def check_anthropic_toolcall(url: str, model: str, timeout: float):
    payload = {
        "model": model,
        "max_tokens": 300,
        "messages": [{"role": "user", "content": TOOLCALL_PROMPT}],
        "tools": ANTHROPIC_TOOLS,
    }
    status, parsed, raw, elapsed = http_post_json(
        f"{url.rstrip('/')}/v1/messages",
        payload,
        headers={"x-api-key": "x", "anthropic-version": "2023-06-01"},
        timeout=timeout,
    )
    if status != 200 or not parsed:
        return False, f"http {status}: {(raw or '')[:200]}"
    content = parsed.get("content") or []
    tool_use_blocks = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
    if not tool_use_blocks:
        text_blocks = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        return False, f"no tool_use block; text={' '.join(text_blocks)[:150]!r}"
    for b in tool_use_blocks:
        inp = b.get("input")
        if not isinstance(inp, dict) or "path" not in inp:
            return False, f"tool_use.input missing 'path': {inp!r}"
    return True, "ok"


def cmd_toolcall(args):
    print(f"toolcall: url={args.url} model={args.model} n={args.n}")
    openai_results = []
    anthropic_results = []
    for i in range(args.n):
        ok, detail = check_openai_toolcall(args.url, args.model, args.timeout)
        openai_results.append({"ok": ok, "detail": detail})
        print(f"  [openai  {i+1}/{args.n}] {'PASS' if ok else 'FAIL: ' + detail}")
    for i in range(args.n):
        ok, detail = check_anthropic_toolcall(args.url, args.model, args.timeout)
        anthropic_results.append({"ok": ok, "detail": detail})
        print(f"  [anthropic {i+1}/{args.n}] {'PASS' if ok else 'FAIL: ' + detail}")

    openai_pass = sum(1 for r in openai_results if r["ok"])
    anthropic_pass = sum(1 for r in anthropic_results if r["ok"])
    print(f"  openai endpoint:    {openai_pass}/{args.n}")
    print(f"  anthropic endpoint: {anthropic_pass}/{args.n}")
    return {
        "command": "toolcall",
        "url": args.url,
        "model": args.model,
        "n": args.n,
        "openai_pass": openai_pass,
        "anthropic_pass": anthropic_pass,
        "openai_results": openai_results,
        "anthropic_results": anthropic_results,
    }


# --------------------------------------------------------------------------
# agent
# --------------------------------------------------------------------------

TASK_PROMPTS = {
    "single": (
        "In this repository there is a known off-by-one bug in "
        "shop/utils/dates.py, documented in AGENTS.md under Known issues "
        "(days_between). Fix only that bug in shop/utils/dates.py, then run "
        "`python3 -m unittest tests/test_dates.py -v` and confirm it passes. "
        "Do not modify any file other than shop/utils/dates.py."
    ),
    "multi": (
        "This repository has two known bugs, documented in AGENTS.md under "
        "Known issues:\n"
        "1. shop/billing/pricing.py: compute_refund_amount lets a refund "
        "request for more units than were actually purchased on the line "
        "item go through uncapped, so it can refund more than the customer "
        "paid. Fix it so the refunded quantity cannot exceed the purchased "
        "quantity for that sku.\n"
        "2. shop/billing/stripe_webhooks.py: _on_refunded looks up the order "
        "using obj[\"id\"], but Stripe charge.refunded events carry the "
        "order's payment intent under obj[\"payment_intent\"], not "
        "obj[\"id\"]. Fix it to read the correct field.\n"
        "Fix both bugs, then run "
        "`python3 -m unittest tests/test_pricing.py tests/test_webhooks.py -v` "
        "and confirm those tests pass. There is a separate, unrelated failing "
        "test in tests/test_dates.py; leave it alone. Only modify "
        "shop/billing/pricing.py and shop/billing/stripe_webhooks.py; do not "
        "touch any other file."
    ),
}

EXPECTED_FILES = {
    "single": {"shop/utils/dates.py"},
    "multi": {"shop/billing/pricing.py", "shop/billing/stripe_webhooks.py"},
}

TEST_CMD = {
    "single": ["python3", "-m", "unittest", "tests/test_dates.py", "-v"],
    "multi": ["python3", "-m", "unittest", "tests/test_pricing.py", "tests/test_webhooks.py", "-v"],
}


def _run(cmd, cwd=None, timeout=60, env=None):
    try:
        p = subprocess.run(
            cmd, cwd=cwd, timeout=timeout, env=env,
            capture_output=True, text=True,
        )
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired as e:
        return None, e.stdout or "", (e.stderr or "") + "\n[timed out]"


def prepare_testbed_copy(run_dir: Path) -> Path:
    dest = run_dir / "oc-testbed"
    # Export the committed tree (HEAD), not the working copy: the working
    # copy of oc-testbed has carried an uncommitted fix to dates.py, which
    # would make the single task a false pass. HEAD still has the real bugs.
    dest.mkdir(parents=True)
    _run(["sh", "-c", f"git -C '{TESTBED_SRC}' archive HEAD | tar -x -C '{dest}'"])
    # AGENTS.md is untracked in oc-testbed but the agent should see it.
    agents_md = TESTBED_SRC / "AGENTS.md"
    if agents_md.exists():
        shutil.copy(agents_md, dest / "AGENTS.md")
    _run(["git", "init", "-q"], cwd=dest)
    _run(["git", "config", "user.email", "bench@local"], cwd=dest)
    _run(["git", "config", "user.name", "bench"], cwd=dest)
    _run(["git", "add", "-A"], cwd=dest)
    _run(["git", "commit", "-q", "-m", "baseline"], cwd=dest)
    return dest


def find_claude_local() -> str:
    candidate = Path("/Users/levimackay/Developer/claude-local/bin/claude-local")
    if candidate.exists():
        return str(candidate)
    found = shutil.which("claude-local")
    if found:
        return found
    raise FileNotFoundError("claude-local not found on PATH or at expected repo path")


def cmd_agent(args):
    backend = args.backend
    task = args.task
    defaults = BACKEND_DEFAULTS[backend]
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    SCRATCHPAD.mkdir(parents=True, exist_ok=True)
    run_dir = SCRATCHPAD / f"bench-run-{ts}"
    run_dir.mkdir(parents=True, exist_ok=True)

    print(f"agent: backend={backend} task={task} run_dir={run_dir}")
    testbed = prepare_testbed_copy(run_dir)

    claude_local = find_claude_local()
    prompt = TASK_PROMPTS[task]

    env = os.environ.copy()
    env["LOCAL_AGENT_BACKEND"] = backend
    # In case Track A's LOCAL_AGENT_BACKEND switch hasn't landed yet in
    # bin/claude-local, also set the URL/model overrides it already
    # supports so the ollama path still resolves correctly either way.
    if backend == "ollama":
        env.setdefault("LOCAL_AGENT_URL", defaults["url"])
        # only override model if caller didn't already set one
        env.setdefault("LOCAL_AGENT_MODEL", "gpt-oss-cc:20b")
    elif backend == "llama":
        env.setdefault("LOCAL_AGENT_URL", defaults["url"])
        env.setdefault("LOCAL_AGENT_MODEL", defaults["model"])

    cmd = [
        claude_local,
        "-p", prompt,
        "--output-format", "json",
        "--permission-mode", "bypassPermissions",
    ]

    t0 = time.monotonic()
    rc, stdout, stderr = _run(cmd, cwd=str(testbed), timeout=args.timeout, env=env)
    elapsed = time.monotonic() - t0
    print(f"  claude-local exited rc={rc} after {elapsed:.1f}s")

    parsed_out = None
    try:
        parsed_out = json.loads(stdout) if stdout else None
    except json.JSONDecodeError:
        parsed_out = None

    num_turns = None
    cost_usd = None
    if isinstance(parsed_out, dict):
        num_turns = parsed_out.get("num_turns")
        cost_usd = parsed_out.get("cost_usd") or parsed_out.get("total_cost_usd")

    # diff scope check
    diff_rc, diff_out, _ = _run(["git", "diff", "--name-only"], cwd=str(testbed), timeout=30)
    untracked_rc, untracked_out, _ = _run(
        ["git", "ls-files", "--others", "--exclude-standard"], cwd=str(testbed), timeout=30
    )
    changed_files = set(f for f in diff_out.splitlines() if f) | set(
        f for f in untracked_out.splitlines() if f
    )
    expected = EXPECTED_FILES[task]
    scope_ok = changed_files.issubset(expected) and len(changed_files) > 0
    unexpected_files = sorted(changed_files - expected)

    # test check
    test_rc, test_out, test_err = _run(TEST_CMD[task], cwd=str(testbed), timeout=120)
    tests_ok = test_rc == 0

    result = {
        "command": "agent",
        "backend": backend,
        "task": task,
        "run_dir": str(run_dir),
        "process_rc": rc,
        "timed_out": rc is None,
        "elapsed_s": round(elapsed, 1),
        "num_turns": num_turns,
        "cost_usd": cost_usd,
        "changed_files": sorted(changed_files),
        "expected_files": sorted(expected),
        "scope_ok": scope_ok,
        "unexpected_files": unexpected_files,
        "tests_ok": tests_ok,
        "test_returncode": test_rc,
        "passed": bool(rc == 0 and scope_ok and tests_ok),
        "stdout_tail": (stdout or "")[-2000:],
        "stderr_tail": (stderr or "")[-2000:],
        "test_output_tail": ((test_out or "") + (test_err or ""))[-2000:],
    }

    print(f"  scope_ok={scope_ok} changed_files={sorted(changed_files)}")
    print(f"  tests_ok={tests_ok} (rc={test_rc})")
    print(f"  PASS" if result["passed"] else "  FAIL")
    return result


# --------------------------------------------------------------------------
# all
# --------------------------------------------------------------------------

def cmd_all(args):
    backend = args.backend
    defaults = BACKEND_DEFAULTS[backend]
    url = args.url or defaults["url"]
    model = args.model or defaults["model"]

    class NS:
        pass

    speed_ns = NS()
    speed_ns.url, speed_ns.model = url, model
    speed_ns.max_tokens, speed_ns.timeout = 256, args.timeout
    speed_result = cmd_speed(speed_ns)

    tool_ns = NS()
    tool_ns.url, tool_ns.model, tool_ns.n, tool_ns.timeout = url, model, 5, args.timeout
    toolcall_result = cmd_toolcall(tool_ns)

    agent_ns = NS()
    agent_ns.backend, agent_ns.task, agent_ns.timeout = backend, "multi", args.agent_timeout
    agent_result = cmd_agent(agent_ns)

    decode_48k = None
    for c in speed_result["cases"]:
        if c["target_tokens"] == 48000 and c.get("ok"):
            decode_48k = c.get("decode_tok_s")

    bar = {
        "decode_tok_s_48k": decode_48k,
        "decode_bar_met": bool(decode_48k is not None and decode_48k >= PASS_BAR_DECODE_TOKS),
        "toolcall_openai": f"{toolcall_result['openai_pass']}/{toolcall_result['n']}",
        "toolcall_openai_bar_met": toolcall_result["openai_pass"] == toolcall_result["n"],
        "toolcall_anthropic": f"{toolcall_result['anthropic_pass']}/{toolcall_result['n']}",
        "toolcall_anthropic_bar_met": toolcall_result["anthropic_pass"] == toolcall_result["n"],
        "multi_task_passed": agent_result["passed"],
    }
    overall_pass = all([
        bar["decode_bar_met"],
        bar["toolcall_openai_bar_met"],
        bar["toolcall_anthropic_bar_met"],
        bar["multi_task_passed"],
    ])

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS_DIR / f"{ts}-{backend}.json"
    payload = {
        "timestamp_utc": ts,
        "backend": backend,
        "url": url,
        "model": model,
        "speed": speed_result,
        "toolcall": toolcall_result,
        "agent_multi": agent_result,
        "pass_bar": bar,
        "overall_pass": overall_pass,
    }
    out_path.write_text(json.dumps(payload, indent=2))

    summary_lines = [
        f"bench run: {ts}  backend={backend}  url={url}  model={model}",
        "",
        f"decode tok/s @48k:  {decode_48k}  (bar >= {PASS_BAR_DECODE_TOKS})  "
        f"[{'PASS' if bar['decode_bar_met'] else 'FAIL'}]",
        f"toolcall openai:    {bar['toolcall_openai']}  "
        f"[{'PASS' if bar['toolcall_openai_bar_met'] else 'FAIL'}]",
        f"toolcall anthropic: {bar['toolcall_anthropic']}  "
        f"[{'PASS' if bar['toolcall_anthropic_bar_met'] else 'FAIL'}]",
        f"multi-file task:    {'passed' if agent_result['passed'] else 'failed'}  "
        f"[{'PASS' if bar['multi_task_passed'] else 'FAIL'}]",
        "",
        f"OVERALL: {'PASS' if overall_pass else 'FAIL'}",
    ]
    summary = "\n".join(summary_lines)
    (RESULTS_DIR / f"{ts}-{backend}.txt").write_text(summary + "\n")
    print()
    print(summary)
    print(f"\nwrote {out_path}")
    return payload


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="claude-local backend benchmark harness")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_speed = sub.add_parser("speed", help="prefill/decode throughput at 4k and 48k prompts")
    p_speed.add_argument("--url", required=True)
    p_speed.add_argument("--model", required=True)
    p_speed.add_argument("--max-tokens", type=int, default=256, dest="max_tokens")
    p_speed.add_argument("--timeout", type=float, default=300.0)
    p_speed.set_defaults(func=cmd_speed)

    p_tool = sub.add_parser("toolcall", help="structured tool-call correctness")
    p_tool.add_argument("--url", required=True)
    p_tool.add_argument("--model", required=True)
    p_tool.add_argument("--n", type=int, default=5)
    p_tool.add_argument("--timeout", type=float, default=120.0)
    p_tool.set_defaults(func=cmd_toolcall)

    p_agent = sub.add_parser("agent", help="run claude-local against an oc-testbed fix task")
    p_agent.add_argument("--backend", required=True, choices=["llama", "ollama", "router"])
    p_agent.add_argument("--task", required=True, choices=["single", "multi"])
    p_agent.add_argument("--timeout", type=float, default=900.0, help="seconds, default 15 min")
    p_agent.set_defaults(func=cmd_agent)

    p_all = sub.add_parser("all", help="run speed + toolcall + agent(multi), write results json")
    p_all.add_argument("--backend", required=True, choices=["llama", "ollama", "router"])
    p_all.add_argument("--url", default=None, help="override backend default url")
    p_all.add_argument("--model", default=None, help="override backend default model")
    p_all.add_argument("--timeout", type=float, default=300.0, help="per HTTP call, seconds")
    p_all.add_argument("--agent-timeout", type=float, default=900.0, dest="agent_timeout")
    p_all.set_defaults(func=cmd_all)

    args = parser.parse_args()
    result = args.func(args)
    if args.cmd != "all":
        print()
        print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
