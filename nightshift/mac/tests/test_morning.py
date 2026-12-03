import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import morning as mo  # noqa: E402

NOW = datetime(2026, 12, 3, 8, 0)


def write(path, text="x"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def report(rows, notes=()):
    out = ["# Night shift 2026-12-03 01:00", ""] + [f"- {n}" for n in notes]
    out += ["", "| Job | Status | Duration | Summary |", "|---|---|---|---|"]
    out += [f"| [{n}]({n}/log.txt) | {s} | {d} | {m} |" for n, s, d, m in rows]
    return "\n".join(out) + "\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"NS_MAC_HOME": str(self.home), "NS_PI_HOSTS": "u@h1,u@h2"})
        env.start()
        self.addCleanup(env.stop)
        self.runs = self.home / "runs"

    def make_run(self, name, rows=None, notes=(), files=None):
        run = self.runs / name
        run.mkdir(parents=True, exist_ok=True)
        if rows is not None:
            write(run / "report.md", report(rows, notes))
        for rel, text in (files or {}).items():
            write(run / rel, text)
        return run

    def out(self, argv, now=NOW):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = mo.main(argv, now=now)
        return code, buf.getvalue()


class TestParsing(unittest.TestCase):
    def test_table_rows(self):
        text = report([("alpha", "ok", "1m15s", "a \\| b / c"), ("beta", "timeout", "1h05m", "-")],
                      notes=["PC was asleep", "second note"])
        notes, jobs = mo.parse_report(text)
        self.assertEqual(notes, ["PC was asleep", "second note"])
        self.assertEqual([j["name"] for j in jobs], ["alpha", "beta"])
        self.assertEqual(jobs[0]["summary"], "a | b / c")
        self.assertEqual(jobs[0]["duration"], "1m15s")
        self.assertEqual(jobs[1]["summary"], "")
        self.assertEqual(jobs[1]["status"], "timeout")

    def test_durations(self):
        self.assertEqual(mo.parse_duration("0m04s"), 4)
        self.assertEqual(mo.parse_duration("0m52s"), 52)
        self.assertEqual(mo.parse_duration("1h05m"), 3900)
        self.assertIsNone(mo.parse_duration("-"))


class TestCheck(Base):
    def test_missing_runs_folder(self):
        code, out = self.out(["check"])
        self.assertEqual(code, 1)
        self.assertIn("run pull first", out)

    def test_clean_job_output(self):
        self.make_run("2026-12-03_0100", [("alpha", "ok", "1m15s", "did it / more")], notes=["woken"],
                      files={"alpha/log.txt": "log", "alpha/a.md": "x" * 3584, "alpha/drills.db": "y" * 245760})
        code, out = self.out(["check"])
        self.assertEqual(code, 0)
        self.assertIn("== RUN 2026-12-03_0100 (runner) ==", out)
        self.assertIn("notes: woken", out)
        self.assertIn("job alpha: ok in 1m15s | did it / more", out)
        self.assertIn("  files: a.md (3.5 KB), drills.db (240 KB), log.txt (3 B)", out)
        self.assertNotIn("flags:", out)
        self.assertTrue(out.endswith("UNCHECKED: 2026-12-03_0100\n"))
        self.assertNotIn("NO_RUN_LAST_NIGHT", out)

    def test_job_flags(self):
        self.make_run("2026-12-03_0100", [
            ("bad", "failed (exit 2)", "0m30s", "-"),
            ("nosum", "ok", "1m00s", "-"),
            ("noout", "ok", "1m00s", "something"),
            ("fast", "ok", "0m04s", "fine"),
        ], files={"bad/log.txt": "l", "nosum/out.md": "data", "noout/log.txt": "l",
                  "noout/summary.txt": "s", "fast/out.md": "data"})
        _, out = self.out(["check"])
        self.assertIn("flags: NOT_OK", out)
        self.assertIn("flags: NO_SUMMARY", out)
        self.assertIn("flags: NO_OUTPUT", out)
        self.assertIn("flags: TOO_FAST", out)
        self.assertIn("job nosum: ok in 1m00s | no summary", out)

    def test_zero_byte_output_does_not_count(self):
        self.make_run("2026-12-03_0100", [("a", "ok", "1m00s", "s")], files={"a/out.md": ""})
        _, out = self.out(["check"])
        self.assertIn("flags: NO_OUTPUT", out)

    def test_run_without_report(self):
        self.make_run("2026-12-03_0100", None, files={"alpha/log.txt": "boom", "alpha/x.md": "hi"})
        _, out = self.out(["check"])
        self.assertIn("flags: RUN_NO_REPORT (still running, or the runner died)", out)
        self.assertIn("job alpha: unknown", out)
        self.assertIn("files: log.txt (4 B), x.md (2 B)", out)

    def test_manual_run_with_files(self):
        self.make_run("smoke-2346", None, files={
            "answers.md": "a", "drills.db": "b" * 2048, "questions.md": "q",
            "summary.txt": "line one\n\nline two\nline three\nline four\n"})
        _, out = self.out(["check"])
        self.assertIn("== RUN smoke-2346 (manual) ==", out)
        self.assertIn("job smoke-2346: manual in - | line one / line two / line three", out)
        self.assertIn("files: answers.md (1 B), drills.db (2.0 KB), questions.md (1 B), summary.txt", out)
        self.assertNotIn("log tail", out)
        self.assertNotIn("NOT_OK", out)

    def test_missing_job_folder_still_listed(self):
        self.make_run("2026-12-03_0100", [("ghost", "ok", "2m00s", "s")])
        _, out = self.out(["check"])
        self.assertIn("job ghost: ok in 2m00s | s", out)
        self.assertIn("files: none", out)

    def test_file_list_capped(self):
        files = {f"a/f{i:02d}.md": "x" for i in range(15)}
        self.make_run("2026-12-03_0100", [("a", "ok", "1m00s", "s")], files=files)
        _, out = self.out(["check"])
        self.assertIn("f11.md (1 B), +3 more", out)
        self.assertNotIn("f12.md", out)

    def test_failed_job_log_tail(self):
        log = "\n".join(f"line{i}" for i in range(40))
        self.make_run("2026-12-03_0100", [("bad", "failed (exit 1)", "0m30s", "-")], files={"bad/log.txt": log})
        _, out = self.out(["check"])
        self.assertIn("  log tail:", out)
        self.assertIn("    line39", out)
        self.assertIn("    line25", out)
        self.assertNotIn("line24", out)
        self.assertEqual(out.count("    line"), 15)

    def test_control_characters_are_stripped(self):
        log = "before\x1b[2Jafter\rtail\x07"
        self.make_run("2026-12-03_0100", [("bad", "failed (exit 1)", "0m30s", "sum\x1b]0;title\x07mary")],
                      files={"bad/log.txt": log, "bad/na\x1bme.md": "x"})
        _, out = self.out(["check"])
        self.assertIn("| sum?]0;title?mary", out)
        self.assertIn("    before?[2Jafter", out)
        self.assertIn("    tail?", out)
        self.assertIn("na?me.md (1 B)", out)
        for ch in ("\x1b", "\r", "\x07"):
            self.assertNotIn(ch, out)

    def test_job_name_cannot_leave_the_run_folder(self):
        write(self.home / "outside" / "log.txt", "SECRET")
        write(self.home / "outside" / "private.md", "x")
        self.make_run("2026-12-03_0100", [("../../outside", "failed (exit 1)", "0m30s", "-")])
        _, out = self.out(["check"])
        self.assertIn("job ../../outside: failed (exit 1)", out)
        self.assertIn("files: none", out)
        self.assertNotIn("SECRET", out)
        self.assertNotIn("private.md", out)

    def test_mark_rejects_names_outside_runs(self):
        self.make_run("2026-12-03_0100", [("a", "ok", "1m00s", "s")])
        (self.home / "outside").mkdir()
        code, _ = self.out(["mark", "../outside"])
        self.assertEqual(code, 1)
        self.assertFalse((self.home / "state" / "checked.txt").exists())

    def test_latest_symlink_and_files_ignored(self):
        self.make_run("2026-12-03_0100", [("a", "ok", "1m00s", "s")], files={"a/o.md": "x"})
        (self.runs / "latest").symlink_to("2026-12-03_0100")
        write(self.runs / "stray.txt")
        _, out = self.out(["check"])
        self.assertEqual(out.count("== RUN"), 1)
        self.assertTrue(out.endswith("UNCHECKED: 2026-12-03_0100\n"))

    def test_oldest_first(self):
        self.make_run("2026-12-03_0100", [])
        self.make_run("2026-12-02_0100", [])
        _, out = self.out(["check"])
        self.assertLess(out.index("2026-12-02_0100"), out.index("2026-12-03_0100"))
        self.assertTrue(out.endswith("UNCHECKED: 2026-12-02_0100 2026-12-03_0100\n"))

    def test_suffixed_run_is_a_runner_run(self):
        self.make_run("2026-12-03_0300-queue", [("queue", "ok", "1m00s", "1 done")],
                      files={"queue/tasks.md": "x"})
        _, out = self.out(["check"])
        self.assertIn("== RUN 2026-12-03_0300-queue (runner) ==", out)
        self.assertIn("job queue: ok in 1m00s | 1 done", out)
        self.assertEqual(mo.run_start("2026-12-03_0300-queue"), datetime(2026, 12, 3, 3, 0))

    def test_suffixed_run_does_not_count_as_last_night(self):
        self.make_run("2026-12-03_0300-queue", [("queue", "ok", "1m00s", "s")])
        self.assertIn("NO_RUN_LAST_NIGHT", self.out(["check"])[1])
        self.make_run("2026-12-03_0100", [("a", "ok", "1m00s", "s")])
        self.assertNotIn("NO_RUN_LAST_NIGHT", self.out(["check"])[1])

    def test_nothing_to_do_gets_no_flags(self):
        self.make_run("2026-12-03_0100", [("queue", "ok", "0m01s", "Nothing to do")])
        _, out = self.out(["check"])
        self.assertIn("job queue: ok in 0m01s | Nothing to do", out)
        self.assertNotIn("flags:", out)

    def test_nothing_to_do_does_not_hide_failures(self):
        self.make_run("2026-12-03_0100", [("queue", "failed (exit 1)", "0m01s", "nothing to do")])
        self.assertIn("flags: NOT_OK", self.out(["check"])[1])

    def test_pi_timer_lines(self):
        self.make_run("2026-12-03_0100", [])
        write(self.home / "state" / "pi-timer.txt", "l1\nl2\nl3\nl4\n")
        _, out = self.out(["check"])
        self.assertIn("pi timer:\n  l1\n  l2\n  l3\nUNCHECKED", out)
        self.assertNotIn("l4", out)


class TestMark(Base):
    def test_mark_then_check(self):
        self.make_run("2026-12-03_0100", [("a", "ok", "1m00s", "s")], files={"a/o.md": "x"})
        self.assertEqual(self.out(["mark", "2026-12-03_0100"])[0], 0)
        self.assertEqual(self.out(["mark", "2026-12-03_0100"])[0], 0)
        self.assertEqual((self.home / "state" / "checked.txt").read_text(), "2026-12-03_0100\n")
        code, out = self.out(["check"])
        self.assertEqual(code, 0)
        self.assertNotIn("== RUN", out)
        self.assertTrue(out.endswith("UNCHECKED: none\n"))

    def test_mark_unknown_writes_nothing(self):
        self.make_run("2026-12-03_0100", [])
        code, out = self.out(["mark", "2026-12-03_0100", "nope"])
        self.assertEqual(code, 1)
        self.assertIn("nope", out)
        self.assertFalse((self.home / "state" / "checked.txt").exists())


class TestStale(Base):
    def test_no_run_last_night(self):
        self.make_run("2026-12-03_0100", [])
        late = datetime(2026, 12, 4, 7, 0)
        self.assertIn("NO_RUN_LAST_NIGHT", self.out(["check"], now=late)[1])
        early = datetime(2026, 12, 3, 9, 0)
        self.assertNotIn("NO_RUN_LAST_NIGHT", self.out(["check"], now=early)[1])

    def test_no_runner_run_at_all(self):
        self.make_run("smoke-1", None, files={"a.md": "x"})
        self.assertIn("NO_RUN_LAST_NIGHT", self.out(["check"])[1])

    def test_checked_runs_still_count(self):
        self.make_run("2026-12-03_0100", [])
        self.out(["mark", "2026-12-03_0100"])
        self.assertNotIn("NO_RUN_LAST_NIGHT", self.out(["check"])[1])


class TestPull(Base):
    def fake_run(self, ssh_ok, rsync_code=0, stderr=""):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            res = mock.Mock(returncode=0, stdout="", stderr="")
            if cmd[0] == "ssh" and cmd[-1] == "true":
                res.returncode = 0 if cmd[-2] in ssh_ok else 255
            elif cmd[0] == "ssh":
                res.stdout = "NEXT LEFT\nline\n"
            elif cmd[0] == "rsync":
                res.returncode, res.stderr = rsync_code, stderr
            return res

        return calls, run

    def test_uses_second_host(self):
        calls, run = self.fake_run(ssh_ok=["u@h2"])
        with mock.patch.object(mo.subprocess, "run", run):
            code, _ = self.out(["pull"])
        self.assertEqual(code, 0)
        rsync = [c for c in calls if c[0] == "rsync"][0]
        self.assertIn("u@h2:nightshift/runs/", rsync)
        self.assertEqual((self.home / "state" / "pi-timer.txt").read_text(), "NEXT LEFT\nline\n")

    def test_unreachable(self):
        calls, run = self.fake_run(ssh_ok=[])
        with mock.patch.object(mo.subprocess, "run", run):
            code, out = self.out(["pull"])
        self.assertEqual(code, 2)
        self.assertIn("Pi unreachable (tried: u@h1, u@h2)", out)
        self.assertFalse([c for c in calls if c[0] == "rsync"])

    def test_rsync_failure(self):
        _, run = self.fake_run(ssh_ok=["u@h1"], rsync_code=23, stderr="oops\nlast words\n")
        with mock.patch.object(mo.subprocess, "run", run):
            code, out = self.out(["pull"])
        self.assertEqual(code, 3)
        self.assertIn("rsync failed (exit 23)", out)
        self.assertIn("last words", out)

    def test_rsync_flags(self):
        calls, run = self.fake_run(ssh_ok=["u@h1"])
        with mock.patch.object(mo.subprocess, "run", run):
            self.out(["pull"])
        rsync = [c for c in calls if c[0] == "rsync"][0]
        for ex in ("bench/", "bin/", "__pycache__/"):
            self.assertEqual(rsync[rsync.index(ex) - 1], "--exclude")
        self.assertNotIn("--delete", " ".join(rsync))
        self.assertEqual(rsync[-1], f"{self.runs}/")

    def test_timer_failure_is_not_an_error(self):
        def run(cmd, **kw):
            code = 1 if "systemctl" in cmd else 0
            return mock.Mock(returncode=code, stdout="t", stderr="")

        with mock.patch.object(mo.subprocess, "run", run):
            code, _ = self.out(["pull"])
        self.assertEqual(code, 0)
        self.assertFalse((self.home / "state" / "pi-timer.txt").exists())

    def test_default_pulls_then_checks_even_on_failure(self):
        self.make_run("2026-12-03_0100", [("a", "ok", "1m00s", "s")], files={"a/o.md": "x"})
        _, run = self.fake_run(ssh_ok=[])
        with mock.patch.object(mo.subprocess, "run", run):
            code, out = self.out([])
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("Pi unreachable"))
        self.assertIn("== RUN 2026-12-03_0100", out)


if __name__ == "__main__":
    unittest.main()
