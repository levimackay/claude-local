# Night shift

A small runner that uses the gaming PC's local model while you sleep.

1. A timer on the Pi starts the runner at 1 AM.
2. It finds the jobs in `~/nightshift/jobs/`. No jobs, nothing happens and the PC stays asleep.
3. The PC wakes itself at 12:55 AM with a Windows wake timer (the Pi reaches it over Tailscale, so Wake-on-LAN can't cross).
4. If a game is running it stops and reports "PC busy". It never touches the server then.
5. Otherwise it starts the model server and opens an SSH tunnel to it.
6. It runs the jobs one at a time, in name order, with a time limit each.
7. While jobs run it checks every minute for a game. If one starts, the current job is stopped and the rest are skipped.
8. At the end it closes the tunnel, turns the server off if it started it, and asks the PC to sleep. The PC only sleeps if its wake timer woke it and nobody is using it.
9. It writes a report and, if configured, sends a short phone notification.

## Install

On the Pi, with this folder at `~/nightshift/runner/`:

    cd ~/nightshift/runner && ./install.sh

Edit `~/nightshift/config` (see `config.example`). Check things with:

    python3 nightshift.py status
    python3 nightshift.py run --dry-run

`python3 nightshift.py wake` wakes the PC and waits. `run --only NAME` runs one job.

## Add a job

Make a folder `~/nightshift/jobs/<name>/` with an executable file called `run`.
Optional files: `timeout_min` (a whole number, default 90) and `disabled` (its
presence skips the job).

The job runs inside its own folder with these environment variables:

- `NS_LLM_BASE` the model server address (an OpenAI-style API)
- `NS_MODEL` model alias, `NS_CTX` context size
- `NS_OUT` a folder for this job's output in tonight's run
- `NS_HOME` the nightshift folder, `NS_JOB_DIR` the job's own folder

Everything the job prints goes to `log.txt` in `NS_OUT`. To show something in the
report and notification, write up to three lines to `$NS_OUT/summary.txt`.
Exit 0 means success. Only the summary lines are ever sent in a notification.

## Where reports go

`~/nightshift/runs/<date>_<time>/report.md`, with each job's folder and `log.txt`
beside it and the runner's own `runner.log`. `~/nightshift/runs/latest` points at
the newest run. Set `NTFY_TOPIC` in the config to get a short summary on your phone.

## Morning check on the Mac

The Mac is off at night, so `nightshift/mac/morning.py` pulls the results and lists them.

    python3 nightshift/mac/morning.py          # pull, then check
    python3 nightshift/mac/morning.py pull     # copy runs from the Pi into ~/nightshift/runs/
    python3 nightshift/mac/morning.py check    # list runs not marked yet, no network
    python3 nightshift/mac/morning.py mark NAME...   # mark runs as read

It tries the Pi hosts in `NS_PI_HOSTS` (comma-separated `user@host`) in order. `NS_MAC_HOME`
moves the mirror and the notes about what you have read (default `~/nightshift`).
`check` flags jobs that failed, have no summary or output, or ran in under 5 seconds, and
prints `NO_RUN_LAST_NIGHT` when the newest run is over 26 hours old. The last line is always
`UNCHECKED: ...`. Exit codes for `pull`: 2 Pi unreachable, 3 rsync failed.

## One-time tasks (the queue)

The `queue` job runs tasks you hand it once. Each lives in `~/nightshift/queue/<id>/` as a
`task.json` (title, prompt, `each`, `max_tokens`) plus an optional `files/` folder. Folders
starting with a dot are uploads still in progress and are ignored.

    python3 nightshift/mac/nsqueue.py add "Summarise these notes" --file notes.txt
    python3 nightshift/mac/nsqueue.py add - --each --file a.md --file b.md   # prompt from stdin
    python3 nightshift/mac/nsqueue.py list

`add` uploads the task and asks the Pi to run it now; use `--no-run` to leave it for 1 AM. It runs
now only if the PC is awake and not in use (`run --only queue --if-awake`). Files are text, at most
2 MB each, 50 per task. Without `--each` the prompt and all files go in one call; with `--each` the
model answers once per file.

Answers land in `~/nightshift/runs/<date>_<time>[-queue]/queue/<id>/` (`result.md`, or `out/` with one
file per input, plus `status.json`) and `tasks.md` lists them; `morning.py pull` brings them to the Mac.
A finished task, even a failed one, moves to `~/nightshift/queue-done/` and never runs again. If the
model server is unreachable the task stays in the queue.

Max tokens per task is capped at 16384, and one model call may take up to 20 minutes. If a call fails
while the server is still up, only that task fails. If the server is down, the job stops and the tasks
stay queued; a task that hits a dead server on three separate runs is marked failed and moved out, so
it cannot block the queue.

A run started by `add` keeps clear of the 1 AM run, because the 1 AM run exits when another run holds
the lock. It is not started from 30 minutes before 1 AM until 5 minutes after, starts no new task in
its last 10 minutes, and is stopped 15 minutes before 1 AM; unfinished tasks stay queued for 1 AM. It
also never asks the PC to sleep. If the timer is not at 1 AM, set `NIGHTLY_AT=HH:MM` in
`~/nightshift/config`.
