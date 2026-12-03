#!/usr/bin/env python3
"""Mac side of the night shift queue: hand the Pi a one-time task, or list what is waiting."""
import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import morning  # noqa: E402

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_FILES = 50
TITLE_CHARS = 60
DEFAULT_MAX_TOKENS = 4096
MAX_TOKENS_CAP = 16384
DONE_SHOWN = 5
START_CMD = ('systemd-run --user --collect --quiet --unit nightshift-queue-{id} '
             'python3 "$HOME/nightshift/runner/nightshift.py" run --only queue --if-awake')
LIST_CMD = ('for f in nightshift/queue/*/task.json; do [ -f "$f" ] && { tr -d "\\n" < "$f"; echo; }; done; '
            'echo ---; '
            'for d in $(ls -1 nightshift/queue-done 2>/dev/null | sort -r | head -%d); do '
            'f="nightshift/queue-done/$d/task.json"; [ -f "$f" ] && { tr -d "\\n" < "$f"; echo; }; done; true'
            % DONE_SHOWN)


def default_title(prompt):
    for line in prompt.splitlines():
        if line.strip():
            return line.strip()[:TITLE_CHARS]
    return ""


def text_problem(path):
    try:
        path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return "not text (UTF-8)"
    except OSError as e:
        return f"cannot read ({e.strerror})"
    return None


def check_files(paths, each):
    problems = []
    if len(paths) > MAX_FILES:
        problems.append(f"too many files: {len(paths)}, at most {MAX_FILES}")
    names = [Path(p).name for p in paths]
    for p in paths:
        path = Path(p)
        if not path.is_file():
            problems.append(f"not a regular file: {p}")
        elif path.stat().st_size > MAX_FILE_BYTES:
            problems.append(f"file over 2 MB: {p}")
        elif text_problem(path):
            problems.append(f"{text_problem(path)}: {p}")
    for name in sorted(set(n for n in names if names.count(n) > 1)):
        problems.append(f"two files share the name {name}")
    if each and not paths:
        problems.append("--each needs at least one --file")
    return problems


def build_task(folder, task, paths):
    Path(folder, "task.json").write_text(json.dumps(task, indent=2) + "\n", encoding="utf-8")
    if paths:
        Path(folder, "files").mkdir()
    for p in paths:
        shutil.copyfile(p, Path(folder, "files", Path(p).name))


def ssh(host, *remote):
    return subprocess.run(["ssh", *morning.SSH_OPTS, host, *remote], capture_output=True, text=True)


def upload_steps(host, tmp, tid):
    incoming = f"nightshift/queue/.incoming-{tid}"
    return [
        ["ssh", *morning.SSH_OPTS, host, "mkdir", "-p", "nightshift/queue"],
        ["rsync", "-a", "-e", "ssh " + " ".join(morning.SSH_OPTS), f"{tmp}/", f"{host}:{incoming}/"],
        ["ssh", *morning.SSH_OPTS, host, "mv", incoming, f"nightshift/queue/{tid}"],
    ]


def last_line(res):
    lines = res.stderr.strip().splitlines()
    return morning.clean(lines[-1]) if lines else f"exit {res.returncode}"


def pick_host():
    hosts = morning.pi_hosts()
    host = morning.find_host(hosts)
    if host is None:
        print(f"Pi unreachable (tried: {', '.join(hosts)})")
    return host


def read_prompt(arg):
    return sys.stdin.read() if arg == "-" else arg


def cmd_add(args, now, token):
    if not 1 <= args.max_tokens <= MAX_TOKENS_CAP:
        print(f"error: --max-tokens must be between 1 and {MAX_TOKENS_CAP}")
        return 1
    prompt = read_prompt(args.prompt)
    if not prompt.strip():
        print("error: the prompt is empty")
        return 1
    problems = check_files(args.file, args.each)
    if problems:
        print("\n".join(f"error: {p}" for p in problems))
        return 1
    tid = f"{now:%Y%m%d-%H%M%S}-{token}"
    title = args.title or default_title(prompt)
    task = {"id": tid, "title": title, "prompt": prompt, "each": args.each,
            "max_tokens": args.max_tokens, "created": f"{now:%Y-%m-%d %H:%M}"}
    host = pick_host()
    if host is None:
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        build_task(tmp, task, args.file)
        for argv in upload_steps(host, tmp, tid):
            res = subprocess.run(argv, capture_output=True, text=True)
            if res.returncode != 0:
                print(f"upload failed: {last_line(res)}")
                return 3
    print(f"queued {tid}: {morning.clean(title)}")
    if not args.no_run:
        start_now(host, tid)
    return 0


def start_now(host, tid):
    res = ssh(host, START_CMD.format(id=tid))
    if res.returncode == 0:
        print("asked the Pi to run it now (it runs if the PC is awake and free, otherwise tonight at 1 AM)")
    else:
        print("could not start it now; it will run tonight at 1 AM")


def parse_list(text):
    waiting, done = [], []
    current = waiting
    for line in text.splitlines():
        if line.strip() == "---":
            current = done
            continue
        try:
            task = json.loads(line)
        except ValueError:
            continue
        if isinstance(task, dict):
            current.append((str(task.get("id", "")), str(task.get("title", ""))))
    return waiting, done


def section(name, rows):
    out = [name]
    out += [f"  {morning.clean(i)}  {morning.clean(t)}" for i, t in rows] or ["  none"]
    return out


def cmd_list(_args):
    host = pick_host()
    if host is None:
        return 2
    res = ssh(host, LIST_CMD)
    if res.returncode != 0:
        print(f"list failed: {last_line(res)}")
        return 3
    waiting, done = parse_list(res.stdout)
    print("\n".join(section("waiting:", waiting) + section(f"done (latest {DONE_SHOWN}):", done[:DONE_SHOWN])))
    return 0


def main(argv=None, now=None, token=None):
    p = argparse.ArgumentParser(description="Night shift one-time task queue")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("prompt", metavar="PROMPT")
    a.add_argument("--title")
    a.add_argument("--file", action="append", default=[], metavar="PATH")
    a.add_argument("--each", action="store_true")
    a.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    a.add_argument("--no-run", action="store_true")
    a.set_defaults(fn=lambda ns: cmd_add(ns, now or datetime.now(), token or secrets.token_hex(2)))
    sub.add_parser("list").set_defaults(fn=cmd_list)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
