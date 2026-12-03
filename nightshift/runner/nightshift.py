#!/usr/bin/env python3
"""Night shift job runner: wakes the gaming PC, starts the LLM server,
runs jobs one after another, then puts everything back how it found it."""
import argparse
import fcntl
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

PC_HOST = "100.68.16.117"  # the PC's Tailscale address; it is not on the Pi's LAN
PC_MAC = "10:7C:61:3F:36:9D"
PC_USER = "levib"
SSH_KEY = "~/.ssh/id_ed25519_pcgate"
TUNNEL_PORT = 18080
TUNNEL_TARGET = "100.68.16.117:8080"
LLM_BASE = f"http://127.0.0.1:{TUNNEL_PORT}"
WAKE_WAIT = 180
HEALTH_WAIT = 300
GAME_POLL = 60
KILL_GRACE = 10
DEFAULT_TIMEOUT_MIN = 90
NTFY_CAP = 1000
NIGHTLY_AT = "01:00"
CLEAR_BEFORE = 15 * 60
CLEAR_AFTER = 5 * 60
MIN_ONE_OFF = 15 * 60

_run_log = None


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    if _run_log:
        with open(_run_log, "a") as f:
            f.write(line + "\n")


def ns_home():
    return Path(os.environ.get("NS_HOME") or "~/nightshift").expanduser()


def parse_config(path):
    cfg = {}
    try:
        text = Path(path).read_text()
    except OSError:
        return cfg
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        cfg[key.strip()] = val.strip().strip("\"'")
    return cfg


# ---------- jobs ----------

@dataclass
class Job:
    name: str
    path: Path
    timeout_s: int = DEFAULT_TIMEOUT_MIN * 60


@dataclass
class Result:
    name: str
    status: str
    duration: float = 0.0
    summary: list = field(default_factory=list)


def discover_jobs(jobs_dir, only=None):
    jobs = []
    if not Path(jobs_dir).is_dir():
        return jobs
    for d in sorted(Path(jobs_dir).iterdir()):
        run = d / "run"
        if not d.is_dir() or not run.is_file() or not os.access(run, os.X_OK):
            continue
        if (d / "disabled").exists() or (only and d.name != only):
            continue
        minutes = DEFAULT_TIMEOUT_MIN
        try:
            minutes = int((d / "timeout_min").read_text().strip())
        except (OSError, ValueError):
            pass
        jobs.append(Job(d.name, d, minutes * 60))
    return jobs


def nightly_time(cfg):
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", cfg.get("NIGHTLY_AT", "").strip())
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        return int(m.group(1)), int(m.group(2))
    hour, minute = NIGHTLY_AT.split(":")
    return int(hour), int(minute)


def one_off_budget(cfg, now=None):
    """Seconds a one-off run may use before it has to clear out of the nightly run's way.

    Zero just after the nightly start time: the timer can fire a little late, and a
    one-off run that took the lock first would make the nightly run exit.
    """
    now = now or datetime.now()
    hour, minute = nightly_time(cfg)
    nxt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if nxt <= now:
        nxt += timedelta(days=1)
    if (now - (nxt - timedelta(days=1))).total_seconds() < CLEAR_AFTER:
        return 0.0
    return (nxt - now).total_seconds() - CLEAR_BEFORE


def fmt_duration(sec):
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"


# ---------- PC, gate, tunnel ----------

def pc_awake():
    try:
        with socket.create_connection((PC_HOST, 22), timeout=3):
            return True
    except OSError:
        return False


def magic_packet(mac=PC_MAC):
    return b"\xff" * 6 + bytes.fromhex(mac.replace(":", "").replace("-", "")) * 16


def send_wol():
    pkt = magic_packet()
    for _ in range(3):
        for addr in ("192.168.0.255", "255.255.255.255"):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.sendto(pkt, (addr, 9))
            except OSError as e:
                log(f"wol send to {addr} failed: {e}")
        time.sleep(1)


def wake_and_wait(wait=WAKE_WAIT):
    send_wol()
    end = time.time() + wait
    while time.time() < end:
        if pc_awake():
            return True
        time.sleep(3)
    return pc_awake()


def ssh_base():
    return ["ssh", "-i", str(Path(SSH_KEY).expanduser()), "-o", "BatchMode=yes"]


def gate(cmd):
    argv = ssh_base() + ["-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=accept-new",
                         f"{PC_USER}@{PC_HOST}", cmd]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "reason": f"ssh failed: {e}"}
    for line in reversed(p.stdout.splitlines()):
        if line.strip().startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                break
    return {"ok": False, "reason": f"bad gate reply (exit {p.returncode})"}


def start_tunnel():
    argv = ssh_base() + ["-o", "ExitOnForwardFailure=yes", "-N",
                         "-L", f"127.0.0.1:{TUNNEL_PORT}:{TUNNEL_TARGET}", f"{PC_USER}@{PC_HOST}"]
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def stop_tunnel(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


def server_healthy():
    try:
        with urllib.request.urlopen(f"{LLM_BASE}/health", timeout=5) as r:
            return r.status == 200 and "ok" in r.read().decode(errors="replace").lower()
    except (OSError, ValueError):
        return False


def wait_health(tunnel, wait=HEALTH_WAIT):
    end = time.time() + wait
    while time.time() < end:
        if tunnel.poll() is not None:
            return False
        if server_healthy():
            return True
        time.sleep(5)
    return False


# ---------- running a job ----------

def kill_group(proc):
    for sig, grace in ((signal.SIGTERM, KILL_GRACE), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
            proc.wait(grace)
            return
        except ProcessLookupError:
            return
        except subprocess.TimeoutExpired:
            continue


def read_summary(out_dir):
    try:
        lines = (Path(out_dir) / "summary.txt").read_text().splitlines()
    except OSError:
        return []
    return [l for l in lines if l.strip()][:3]


def run_job(job, run_dir, cfg, game_event, stop_at=None):
    out = Path(run_dir) / job.name
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, NS_LLM_BASE=LLM_BASE, NS_MODEL=cfg.get("MODEL", "qwen3.6-coder"),
               NS_CTX=cfg.get("CTX", "131072"), NS_OUT=str(out), NS_HOME=str(ns_home()),
               NS_JOB_DIR=str(job.path))
    env.pop("NS_STOP_AT", None)
    if stop_at:
        env["NS_STOP_AT"] = str(int(stop_at))
    start = time.time()
    status = None
    with open(out / "log.txt", "wb") as logf:
        proc = subprocess.Popen([str(job.path / "run")], cwd=job.path, env=env, stdout=logf,
                                stderr=subprocess.STDOUT, start_new_session=True)
        while status is None:
            try:
                code = proc.wait(timeout=0.5)
                status = "ok" if code == 0 else f"failed (exit {code})"
            except subprocess.TimeoutExpired:
                if game_event.is_set():
                    status = "stopped: game started"
                elif time.time() - start > job.timeout_s:
                    status = "timeout"
                elif stop_at and time.time() >= stop_at:
                    status = "stopped: nightly run is next"
                if status:
                    kill_group(proc)
    return Result(job.name, status, time.time() - start, read_summary(out))


# ---------- report and notify ----------

def render_report(started, notes, results):
    out = [f"# Night shift {started:%Y-%m-%d %H:%M}", ""]
    out += [f"- {n}" for n in notes] + ["", "| Job | Status | Duration | Summary |", "|---|---|---|---|"]
    for r in results:
        summ = " / ".join(r.summary).replace("|", "\\|") or "-"
        out.append(f"| [{r.name}]({r.name}/log.txt) | {r.status} | {fmt_duration(r.duration)} | {summ} |")
    return "\n".join(out) + "\n"


def notify_body(results, notes=()):
    lines = list(notes)
    for r in results:
        first = f": {r.summary[0]}" if r.summary else ""
        lines.append(f"{r.name}: {r.status} ({fmt_duration(r.duration)}){first}")
    return "\n".join(lines)[:NTFY_CAP]


def notify(cfg, body):
    topic = cfg.get("NTFY_TOPIC")
    if not topic:
        return
    try:
        req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=body.encode(), method="POST",
                                     headers={"Title": "Night shift", "Tags": "crescent_moon"})
        urllib.request.urlopen(req, timeout=15).close()
    except Exception as e:
        log(f"notify failed: {e}")


def finish(run_dir, started, cfg, notes, results):
    (Path(run_dir) / "report.md").write_text(render_report(started, notes, results))
    latest = Path(run_dir).parent / "latest"
    tmp = latest.with_name("latest.tmp")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(Path(run_dir).name)
    os.replace(tmp, latest)
    notify(cfg, notify_body(results, notes))


# ---------- commands ----------

def game_watcher(stop, game_event):
    while not stop.wait(GAME_POLL):
        game = gate("status").get("game")
        if game:
            log(f"game detected: {game}")
            game_event.set()
            return


def cmd_run(args):
    global _run_log
    home = ns_home()
    cfg = parse_config(home / "config")
    jobs = discover_jobs(home / "jobs", args.only)
    if not jobs:
        log("no enabled jobs, nothing to do")
        return 0
    if args.dry_run:
        print(f"plan ({len(jobs)} jobs), NS_HOME={home}")
        for j in jobs:
            print(f"  {j.name} (timeout {j.timeout_s // 60} min)")
        return 0
    if args.if_awake and not pc_awake():
        log("PC asleep, leaving the jobs for the next run")
        return 0
    stop_at = None
    if args.if_awake:
        budget = one_off_budget(cfg)
        if budget < MIN_ONE_OFF:
            log("too close to the nightly run, leaving the jobs for it")
            return 0
        stop_at = time.time() + budget
    home.mkdir(parents=True, exist_ok=True)
    lock = open(home / ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        log("another run holds the lock, exiting")
        return 0
    started = datetime.now()
    suffix = f"-{args.only}" if args.only else ""
    run_dir = home / "runs" / f"{started:%Y-%m-%d_%H%M}{suffix}"
    run_dir.mkdir(parents=True, exist_ok=True)
    _run_log = run_dir / "runner.log"
    notes, results = [], []
    try:
        return _run_flow(jobs, run_dir, started, cfg, notes, results, stop_at=stop_at)
    finally:
        _run_log = None
        lock.close()


def _run_flow(jobs, run_dir, started, cfg, notes, results, stop_at=None):
    def abort(note, code):
        log(note)
        notes.append(note)
        return code

    if not pc_awake():
        log("PC asleep, sending wake-on-LAN")
        if not wake_and_wait():
            code = abort("PC did not wake", 1)
            finish(run_dir, started, cfg, notes, results)
            return code
        notes.append("PC was asleep and was woken")
    tunnel, server_was_on = None, None
    stop, game_event = threading.Event(), threading.Event()
    try:
        status = gate("status")
        if status.get("game"):
            return abort(f"PC busy: {status['game']}", 0)
        server_was_on = status.get("state") != "off"
        if not server_was_on:
            reply = gate("on")
            if not reply.get("ok"):
                return abort(f"could not start server: {reply.get('reason')}", 0)
        tunnel = start_tunnel()
        if not wait_health(tunnel):
            return abort("server did not become healthy", 1)
        threading.Thread(target=game_watcher, args=(stop, game_event), daemon=True).start()
        for job in jobs:
            if game_event.is_set():
                results.append(Result(job.name, "skipped: game started"))
                continue
            if stop_at and time.time() >= stop_at:
                results.append(Result(job.name, "skipped: nightly run is next"))
                continue
            log(f"job {job.name}: start")
            res = run_job(job, run_dir, cfg, game_event, stop_at=stop_at)
            log(f"job {job.name}: {res.status} in {fmt_duration(res.duration)}")
            results.append(res)
        return 0
    finally:
        stop.set()
        stop_tunnel(tunnel)
        if server_was_on is False:
            log(f"server off: {gate('off')}")
        # A one-off run found the PC awake and leaves it that way. After the nightly
        # run the PC decides: it only sleeps if the night shift timer or a wake
        # packet woke it, and nobody is using it.
        if stop_at is None:
            log(f"sleep: {gate('sleep')}")
        finish(run_dir, started, cfg, notes, results)


def cmd_wake(_args):
    if pc_awake():
        print("PC already awake")
        return 0
    ok = wake_and_wait()
    print("PC is awake" if ok else "PC did not wake")
    return 0 if ok else 1


def cmd_status(_args):
    awake = pc_awake()
    print(f"PC reachable (tcp 22): {awake}")
    if awake:
        print(f"gate: {json.dumps(gate('status'))}")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="Night shift job runner")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--only", metavar="NAME")
    r.add_argument("--if-awake", action="store_true")
    r.set_defaults(fn=cmd_run)
    sub.add_parser("wake").set_defaults(fn=cmd_wake)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
