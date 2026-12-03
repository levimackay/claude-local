#!/usr/bin/env python3
"""Mac side of the night shift: pull the runs from the Pi and list what is new."""
import argparse
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

DEFAULT_HOSTS = "levimackay@192.168.0.113,levimackay@100.104.53.47"
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
            "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3"]
RUN_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{4}(-[A-Za-z0-9_.-]+)?$")
NIGHT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{4}$")
STALE_HOURS = 26
FAST_SECONDS = 5
MAX_FILES = 12
LOG_TAIL = 15
SUMMARY_LINES = 3
TIMER_LINES = 3
UNSAFE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f  ‪-‮⁦-⁩]")


def mac_home():
    return Path(os.environ.get("NS_MAC_HOME") or "~/nightshift").expanduser()


def runs_dir():
    return mac_home() / "runs"


def state_dir():
    return mac_home() / "state"


def pi_hosts():
    raw = os.environ.get("NS_PI_HOSTS") or DEFAULT_HOSTS
    return [h.strip() for h in raw.split(",") if h.strip()]


# ---------- pull ----------

def find_host(hosts):
    for host in hosts:
        res = subprocess.run(["ssh", *SSH_OPTS, host, "true"], capture_output=True, text=True)
        if res.returncode == 0:
            return host
    return None


def rsync_command(host):
    return ["rsync", "-a", "--exclude", "bench/", "--exclude", "bin/", "--exclude", "__pycache__/",
            "-e", "ssh " + " ".join(SSH_OPTS), f"{host}:nightshift/runs/", f"{runs_dir()}/"]


def save_timer(host):
    res = subprocess.run(["ssh", *SSH_OPTS, host, "systemctl", "--user", "list-timers",
                          "nightshift.timer", "--no-pager"], capture_output=True, text=True)
    if res.returncode == 0:
        (state_dir() / "pi-timer.txt").write_text(res.stdout)


def do_pull():
    runs_dir().mkdir(parents=True, exist_ok=True)
    state_dir().mkdir(parents=True, exist_ok=True)
    hosts = pi_hosts()
    host = find_host(hosts)
    if host is None:
        return 2, f"Pi unreachable (tried: {', '.join(hosts)})"
    res = subprocess.run(rsync_command(host), capture_output=True, text=True)
    if res.returncode != 0:
        lines = res.stderr.strip().splitlines()
        return 3, f"rsync failed (exit {res.returncode})" + (f": {clean(lines[-1])}" if lines else "")
    save_timer(host)
    return 0, ""


def cmd_pull(_args):
    code, msg = do_pull()
    if msg:
        print(msg)
    return code


# ---------- parsing ----------

def parse_duration(text):
    m = re.fullmatch(r"(\d+)h(\d+)m", text.strip())
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60
    m = re.fullmatch(r"(\d+)m(\d+)s", text.strip())
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    return None


def split_row(line):
    cells = re.split(r"(?<!\\)\|", line.strip())
    return [c.strip() for c in cells[1:-1]]


def parse_report(text):
    notes, jobs, in_table = [], [], False
    for line in text.splitlines():
        if line.startswith("|"):
            in_table = True
            cells = split_row(line)
            if len(cells) < 4 or cells[0] == "Job" or set(cells[0]) <= set("-: "):
                continue
            link = re.match(r"\[([^\]]*)\]\(", cells[0])
            summary = cells[3].replace("\\|", "|")
            jobs.append({"name": link.group(1) if link else cells[0], "status": cells[1],
                         "duration": cells[2], "summary": "" if summary == "-" else summary})
        elif not in_table and line.startswith("- "):
            notes.append(line[2:].strip())
    return notes, jobs


def read_summary(folder):
    try:
        lines = (Path(folder) / "summary.txt").read_text(errors="replace").splitlines()
    except OSError:
        return ""
    return " / ".join([ln.strip() for ln in lines if ln.strip()][:SUMMARY_LINES])


def clean(text):
    return UNSAFE.sub("?", text)


def job_folder(run_folder, name):
    if name in ("", ".", "..") or any(c in name for c in ("/", "\\", "\0")):
        return None
    return run_folder / name


def run_files(folder):
    if folder is None:
        return []
    d = Path(folder)
    if not d.is_dir():
        return []
    return sorted((p for p in d.iterdir() if p.is_file()), key=lambda p: p.name)


def fmt_size(n):
    if n < 1024:
        return f"{n} B"
    kb = n / 1024
    if kb < 10:
        return f"{kb:.1f} KB"
    if kb < 1024:
        return f"{kb:.0f} KB"
    return f"{kb / 1024:.1f} MB"


def list_runs():
    root = runs_dir()
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.is_symlink())


def run_start(name):
    if RUN_RE.match(name):
        return datetime.strptime(name[:15], "%Y-%m-%d_%H%M")
    return None


# ---------- report ----------

def job_flags(job, files):
    flags = []
    if job["status"] == "ok" and job["summary"].lower().startswith("nothing to do"):
        return flags
    if job["status"] not in ("ok", "manual"):
        flags.append("NOT_OK")
    if job["status"] == "ok":
        if not job["summary"]:
            flags.append("NO_SUMMARY")
        if not any(f.stat().st_size > 0 and f.name not in ("log.txt", "summary.txt") for f in files):
            flags.append("NO_OUTPUT")
        secs = parse_duration(job["duration"])
        if secs is not None and secs < FAST_SECONDS:
            flags.append("TOO_FAST")
    return flags


def tail_lines(folder):
    if folder is None:
        return ["(no log.txt)"]
    try:
        lines = (Path(folder) / "log.txt").read_text(errors="replace").splitlines()
    except OSError:
        return ["(no log.txt)"]
    return lines[-LOG_TAIL:]


def render_job(job, folder):
    files = run_files(folder)
    if job["status"] == "unknown":
        head = f"job {job['name']}: unknown"
    else:
        head = f"job {job['name']}: {job['status']} in {job['duration']} | {job['summary'] or 'no summary'}"
    out = [head]
    shown = ", ".join(f"{f.name} ({fmt_size(f.stat().st_size)})" for f in files[:MAX_FILES])
    if len(files) > MAX_FILES:
        shown += f", +{len(files) - MAX_FILES} more"
    out.append(f"  files: {shown or 'none'}")
    flags = job_flags(job, files)
    if flags:
        out.append(f"  flags: {', '.join(flags)}")
    if job["status"] not in ("ok", "manual"):
        out.append("  log tail:")
        out += [f"    {ln}" for ln in tail_lines(folder)]
    return out


def manual_job(name, folder):
    return {"name": name, "status": "manual", "duration": "-", "summary": read_summary(folder)}


def render_run(name):
    folder = runs_dir() / name
    kind = "runner" if run_start(name) else "manual"
    out = [f"== RUN {name} ({kind}) =="]
    subdirs = sorted(p for p in folder.iterdir() if p.is_dir())
    if kind == "manual":
        if run_files(folder):
            out += render_job(manual_job(name, folder), folder)
        for d in subdirs:
            out += render_job(manual_job(d.name, d), d)
        return out
    report = folder / "report.md"
    if not report.is_file():
        out.append("flags: RUN_NO_REPORT (still running, or the runner died)")
        for d in subdirs:
            out += render_job({"name": d.name, "status": "unknown", "duration": "-", "summary": ""}, d)
        return out
    notes, jobs = parse_report(report.read_text(errors="replace"))
    if notes:
        out.append("notes: " + "; ".join(notes))
    for job in jobs:
        out += render_job(job, job_folder(folder, job["name"]))
    return out


def read_checked():
    try:
        return [ln.strip() for ln in (state_dir() / "checked.txt").read_text().splitlines() if ln.strip()]
    except OSError:
        return []


def no_run_last_night(names, now):
    starts = [run_start(n) for n in names if NIGHT_RE.match(n)]
    return not starts or max(starts) < now - timedelta(hours=STALE_HOURS)


def timer_lines():
    try:
        text = (state_dir() / "pi-timer.txt").read_text(errors="replace")
    except OSError:
        return []
    return ["pi timer:"] + [f"  {ln}" for ln in text.splitlines()[:TIMER_LINES]]


def do_check(now=None):
    now = now or datetime.now()
    if not runs_dir().is_dir():
        print(f"no runs folder at {runs_dir()}: run pull first")
        return 1
    names = list_runs()
    checked = set(read_checked())
    unchecked = [n for n in names if n not in checked]
    out = []
    for name in unchecked:
        out += render_run(name)
    if no_run_last_night(names, now):
        out.append("NO_RUN_LAST_NIGHT")
    out += timer_lines()
    out.append("UNCHECKED: " + (" ".join(unchecked) or "none"))
    print("\n".join(clean(ln) for ln in out))
    return 0


def cmd_check(_args, now=None):
    return do_check(now)


# ---------- mark ----------

def cmd_mark(args):
    known = set(list_runs()) if runs_dir().is_dir() else set()
    unknown = [n for n in args.names if n not in known]
    if unknown:
        print(clean(f"not a run folder: {', '.join(unknown)}"))
        return 1
    checked = read_checked()
    for name in args.names:
        if name not in checked:
            checked.append(name)
    state_dir().mkdir(parents=True, exist_ok=True)
    (state_dir() / "checked.txt").write_text("\n".join(checked) + "\n")
    return 0


def cmd_default(_args, now=None):
    code, msg = do_pull()
    if code:
        print(msg)
    return do_check(now)


def main(argv=None, now=None):
    p = argparse.ArgumentParser(description="Night shift morning check")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("pull").set_defaults(fn=cmd_pull)
    sub.add_parser("check").set_defaults(fn=lambda a: cmd_check(a, now))
    m = sub.add_parser("mark")
    m.add_argument("names", nargs="+", metavar="NAME")
    m.set_defaults(fn=cmd_mark)
    p.set_defaults(fn=lambda a: cmd_default(a, now))
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
