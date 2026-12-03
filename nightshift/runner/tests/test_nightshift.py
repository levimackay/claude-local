import os
import sys
import tempfile
import threading
import time
import unittest
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import nightshift as ns  # noqa: E402


def make_job(jobs_dir, name, script="#!/bin/sh\nexit 0\n", mode=0o755, extra=None):
    d = Path(jobs_dir) / name
    d.mkdir(parents=True)
    (d / "run").write_text(script)
    (d / "run").chmod(mode)
    for fname, content in (extra or {}).items():
        (d / fname).write_text(content)
    return d


class TestPieces(unittest.TestCase):
    def test_magic_packet(self):
        pkt = ns.magic_packet("10:7C:61:3F:36:9D")
        mac = bytes.fromhex("107C613F369D")
        self.assertEqual(len(pkt), 102)
        self.assertEqual(pkt[:6], b"\xff" * 6)
        self.assertEqual(pkt[6:], mac * 16)

    def test_config_parsing(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "config"
            p.write_text("# note\nMODEL=abc\n\n CTX = 4096 \nNTFY_TOPIC=\"x y\"\nbad line\n")
            self.assertEqual(ns.parse_config(p), {"MODEL": "abc", "CTX": "4096", "NTFY_TOPIC": "x y"})
            self.assertEqual(ns.parse_config(Path(t) / "missing"), {})

    def test_discovery(self):
        with tempfile.TemporaryDirectory() as t:
            make_job(t, "b_second", extra={"timeout_min": "5"})
            make_job(t, "a_first")
            make_job(t, "c_disabled", extra={"disabled": ""})
            make_job(t, "d_notexec", mode=0o644)
            make_job(t, "e_badtimeout", extra={"timeout_min": "soon"})
            (Path(t) / "f_norun").mkdir()
            jobs = ns.discover_jobs(t)
            self.assertEqual([j.name for j in jobs], ["a_first", "b_second", "e_badtimeout"])
            self.assertEqual([j.timeout_s for j in jobs], [90 * 60, 300, 90 * 60])
            self.assertEqual([j.name for j in ns.discover_jobs(t, only="b_second")], ["b_second"])
            self.assertEqual(ns.discover_jobs(Path(t) / "nope"), [])

    def test_report_rendering(self):
        results = [ns.Result("alpha", "ok", 75, ["did it", "more"]),
                   ns.Result("beta", "failed (exit 2)", 3700)]
        text = ns.render_report(datetime(2026, 12, 3, 1, 0), ["PC was asleep and was woken"], results)
        self.assertIn("# Night shift 2026-12-03 01:00", text)
        self.assertIn("PC was asleep and was woken", text)
        self.assertIn("| [alpha](alpha/log.txt) | ok | 1m15s | did it / more |", text)
        self.assertIn("| [beta](beta/log.txt) | failed (exit 2) | 1h01m | - |", text)

    def test_notify_body_cap_and_format(self):
        body = ns.notify_body([ns.Result("alpha", "ok", 75, ["first", "second"])])
        self.assertEqual(body, "alpha: ok (1m15s): first")
        many = [ns.Result(f"job{i}", "ok", 1, ["x" * 100]) for i in range(30)]
        self.assertEqual(len(ns.notify_body(many)), ns.NTFY_CAP)

    def test_notify_skipped_without_topic(self):
        with mock.patch("urllib.request.urlopen") as uo:
            ns.notify({}, "hi")
            uo.assert_not_called()

    def test_notify_swallows_errors(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            ns.notify({"NTFY_TOPIC": "t"}, "hi")


class TestRunJob(unittest.TestCase):
    def test_env_summary_and_timeout(self):
        with tempfile.TemporaryDirectory() as t:
            jobs, runs = Path(t) / "jobs", Path(t) / "runs"
            make_job(jobs, "ok", "#!/bin/sh\necho $NS_MODEL $NS_CTX $NS_LLM_BASE\n"
                     "printf 'one\\ntwo\\nthree\\nfour\\n' > \"$NS_OUT/summary.txt\"\n")
            make_job(jobs, "slow", "#!/bin/sh\nsleep 30\n")
            ok, slow = ns.discover_jobs(jobs)[0], ns.discover_jobs(jobs)[1]
            res = ns.run_job(ok, runs, {"MODEL": "m1"}, threading.Event())
            self.assertEqual((res.status, res.summary), ("ok", ["one", "two", "three"]))
            self.assertIn("m1 131072 http://127.0.0.1:18080", (runs / "ok" / "log.txt").read_text())
            slow.timeout_s = 1
            with mock.patch.object(ns, "KILL_GRACE", 2):
                res = ns.run_job(slow, runs, {}, threading.Event())
            self.assertEqual(res.status, "timeout")
            self.assertLess(res.duration, 10)

    def test_game_stops_job(self):
        with tempfile.TemporaryDirectory() as t:
            make_job(Path(t) / "jobs", "slow", "#!/bin/sh\nsleep 30\n")
            ev = threading.Event()
            ev.set()
            with mock.patch.object(ns, "KILL_GRACE", 2):
                res = ns.run_job(ns.discover_jobs(Path(t) / "jobs")[0], Path(t) / "runs", {}, ev)
            self.assertEqual(res.status, "stopped: game started")


class TestBudget(unittest.TestCase):
    def budget(self, hhmm, cfg=None):
        h, m = map(int, hhmm.split(":"))
        return ns.one_off_budget(cfg or {}, datetime(2026, 12, 3, h, m))

    def test_before_the_nightly_run(self):
        self.assertEqual(self.budget("00:30"), 900.0)
        self.assertEqual(self.budget("00:50"), -300.0)

    def test_no_budget_right_after_the_nightly_start(self):
        self.assertEqual(self.budget("01:00"), 0.0)
        self.assertEqual(self.budget("01:04"), 0.0)

    def test_budget_returns_once_the_nightly_run_has_had_time_to_start(self):
        self.assertEqual(self.budget("01:05"), 24 * 3600 - 5 * 60 - 15 * 60)

    def test_afternoon(self):
        self.assertEqual(self.budget("13:00"), 12 * 3600 - 15 * 60)

    def test_config_override(self):
        self.assertEqual(self.budget("00:30", {"NIGHTLY_AT": "02:30"}), 2 * 3600 - 15 * 60)

    def test_malformed_config_falls_back(self):
        for bad in ("soon", "25:00", "1:75", "", "01:00:00"):
            self.assertEqual(self.budget("00:30", {"NIGHTLY_AT": bad}), 900.0, bad)


class TestStopAt(unittest.TestCase):
    def stop_seen_by_job(self, stop_at):
        with tempfile.TemporaryDirectory() as t:
            make_job(Path(t) / "jobs", "a", "#!/bin/sh\nprintf '%s' \"$NS_STOP_AT\" > \"$NS_OUT/stop\"\n")
            job = ns.discover_jobs(Path(t) / "jobs")[0]
            with mock.patch.dict(os.environ, {"NS_STOP_AT": "123"}):
                ns.run_job(job, Path(t) / "runs", {}, threading.Event(), stop_at=stop_at)
            return (Path(t) / "runs" / "a" / "stop").read_text()

    def test_job_is_told_the_stop_time(self):
        stop_at = time.time() + 600
        self.assertEqual(self.stop_seen_by_job(stop_at), str(int(stop_at)))

    def test_nightly_job_gets_no_stop_time(self):
        self.assertEqual(self.stop_seen_by_job(None), "")

    def test_running_job_is_stopped(self):
        with tempfile.TemporaryDirectory() as t:
            make_job(Path(t) / "jobs", "slow", "#!/bin/sh\necho $$ > \"$NS_OUT/pid\"\nsleep 30\n")
            job = ns.discover_jobs(Path(t) / "jobs")[0]
            with mock.patch.object(ns, "KILL_GRACE", 2):
                res = ns.run_job(job, Path(t) / "runs", {}, threading.Event(), stop_at=time.time() + 1)
            self.assertEqual(res.status, "stopped: nightly run is next")
            self.assertLess(res.duration, 10)
            pid = int((Path(t) / "runs" / "slow" / "pid").read_text())
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)


class TestFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"NS_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.calls = []
        self.status = {"ok": True, "state": "off", "game": None, "model": None}

        def fake_gate(cmd):
            self.calls.append(cmd)
            if cmd == "status":
                return self.status
            return {"ok": True}

        self.awake = True
        patches = {
            "pc_awake": mock.patch.object(ns, "pc_awake", lambda: self.awake),
            "wake": mock.patch.object(ns, "wake_and_wait", mock.Mock(return_value=True)),
            "gate": mock.patch.object(ns, "gate", fake_gate),
            "tunnel": mock.patch.object(ns, "start_tunnel", mock.Mock()),
            "stop": mock.patch.object(ns, "stop_tunnel", mock.Mock()),
            "health": mock.patch.object(ns, "wait_health", mock.Mock(return_value=True)),
            "watch": mock.patch.object(ns, "game_watcher", mock.Mock()),
            "notify": mock.patch.object(ns, "notify", mock.Mock()),
            "budget": mock.patch.object(ns, "one_off_budget", mock.Mock(return_value=3600.0)),
            "run_job": mock.patch.object(ns, "run_job", lambda job, d, c, ev, stop_at=None: ns.Result(job.name, "ok", 1)),
        }
        self.m = {k: p.start() for k, p in patches.items()}
        for p in patches.values():
            self.addCleanup(p.stop)

    def run_it(self, only=None, if_awake=False):
        return ns.cmd_run(Namespace(dry_run=False, only=only, if_awake=if_awake))

    def test_no_jobs_no_wake(self):
        self.awake = False
        self.assertEqual(self.run_it(), 0)
        self.m["wake"].assert_not_called()
        self.assertEqual(self.calls, [])

    def test_dry_run_touches_nothing(self):
        make_job(self.home / "jobs", "a")
        self.assertEqual(ns.cmd_run(Namespace(dry_run=True, only=None, if_awake=False)), 0)
        self.assertEqual(self.calls, [])
        self.assertFalse((self.home / "runs").exists())

    def test_if_awake_leaves_jobs_when_pc_asleep(self):
        make_job(self.home / "jobs", "a")
        self.awake = False
        self.assertEqual(self.run_it(if_awake=True), 0)
        self.m["wake"].assert_not_called()
        self.assertEqual(self.calls, [])
        self.assertFalse((self.home / "runs").exists())
        self.assertFalse((self.home / ".lock").exists())
        self.m["notify"].assert_not_called()

    def test_if_awake_runs_when_pc_awake(self):
        make_job(self.home / "jobs", "a")
        self.assertEqual(self.run_it(if_awake=True), 0)
        self.assertEqual(self.calls, ["status", "on", "off"])

    def test_without_if_awake_pc_is_woken(self):
        make_job(self.home / "jobs", "a")
        self.awake = False
        self.run_it()
        self.m["wake"].assert_called_once()

    def test_only_names_the_run_folder(self):
        make_job(self.home / "jobs", "a")
        make_job(self.home / "jobs", "b")
        self.assertEqual(self.run_it(only="b"), 0)
        names = [p.name for p in (self.home / "runs").iterdir() if p.name != "latest"]
        self.assertEqual(len(names), 1)
        self.assertRegex(names[0], r"^\d{4}-\d{2}-\d{2}_\d{4}-b$")

    def test_run_folder_without_only_has_no_suffix(self):
        make_job(self.home / "jobs", "a")
        self.run_it()
        names = [p.name for p in (self.home / "runs").iterdir() if p.name != "latest"]
        self.assertRegex(names[0], r"^\d{4}-\d{2}-\d{2}_\d{4}$")

    def test_if_awake_too_close_to_nightly_run(self):
        make_job(self.home / "jobs", "a")
        self.m["budget"].return_value = ns.MIN_ONE_OFF - 1
        self.assertEqual(self.run_it(if_awake=True), 0)
        self.assertEqual(self.calls, [])
        self.assertFalse((self.home / ".lock").exists())
        self.assertFalse((self.home / "runs").exists())
        self.m["notify"].assert_not_called()

    def test_if_awake_passes_stop_time_to_jobs(self):
        make_job(self.home / "jobs", "a")
        seen = []

        def fake_run(job, d, c, ev, stop_at=None):
            seen.append(stop_at)
            return ns.Result(job.name, "ok", 1)

        self.m["budget"].return_value = 1000.0
        before = time.time()
        with mock.patch.object(ns, "run_job", fake_run):
            self.run_it(if_awake=True)
        self.assertTrue(before + 1000 <= seen[0] <= time.time() + 1000)

    def test_job_after_stop_time_is_skipped(self):
        make_job(self.home / "jobs", "a")
        self.m["budget"].return_value = -1.0
        with mock.patch.object(ns, "MIN_ONE_OFF", -10):
            self.assertEqual(self.run_it(if_awake=True), 0)
        self.assertIn("skipped: nightly run is next", (self.home / "runs" / "latest" / "report.md").read_text())

    def test_without_if_awake_budget_is_never_checked(self):
        make_job(self.home / "jobs", "a")
        self.run_it()
        self.m["budget"].assert_not_called()

    def test_game_at_start_aborts_without_on(self):
        make_job(self.home / "jobs", "a")
        self.status = {"ok": True, "state": "off", "game": "game.exe", "model": None}
        self.assertEqual(self.run_it(), 0)
        self.assertNotIn("on", self.calls)
        self.assertIn("PC busy: game.exe", (self.home / "runs" / "latest" / "report.md").read_text())
        self.m["notify"].assert_called_once()

    def test_normal_run_turns_server_off(self):
        make_job(self.home / "jobs", "a")
        self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.calls, ["status", "on", "off", "sleep"])
        self.assertTrue((self.home / "runs" / "latest").is_symlink())

    def test_server_already_on_not_turned_off(self):
        make_job(self.home / "jobs", "a")
        self.status = {"ok": True, "state": "on", "game": None, "model": "m"}
        self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.calls, ["status", "sleep"])

    def test_woke_pc_sleeps_at_end(self):
        make_job(self.home / "jobs", "a")
        self.awake = False
        self.assertEqual(self.run_it(), 0)
        self.m["wake"].assert_called_once()
        self.assertEqual(self.calls[-2:], ["off", "sleep"])

    def test_pc_never_wakes(self):
        make_job(self.home / "jobs", "a")
        self.awake = False
        self.m["wake"].return_value = False
        self.assertEqual(self.run_it(), 1)
        self.assertEqual(self.calls, [])
        self.assertIn("PC did not wake", (self.home / "runs" / "latest" / "report.md").read_text())

    def test_timeout_job_marked_in_report(self):
        make_job(self.home / "jobs", "a")
        with mock.patch.object(ns, "run_job", lambda j, d, c, ev, stop_at=None: ns.Result(j.name, "timeout", 5400)):
            self.assertEqual(self.run_it(), 0)
        self.assertIn("timeout", (self.home / "runs" / "latest" / "report.md").read_text())

    def test_game_midway_skips_rest(self):
        make_job(self.home / "jobs", "a")
        make_job(self.home / "jobs", "b")

        def fake_run(job, d, c, ev, stop_at=None):
            ev.set()
            return ns.Result(job.name, "stopped: game started", 1)

        with mock.patch.object(ns, "run_job", fake_run):
            self.assertEqual(self.run_it(), 0)
        report = (self.home / "runs" / "latest" / "report.md").read_text()
        self.assertIn("stopped: game started", report)
        self.assertIn("skipped: game started", report)

    def test_second_run_exits_when_locked(self):
        import fcntl
        make_job(self.home / "jobs", "a")
        with open(self.home / ".lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
