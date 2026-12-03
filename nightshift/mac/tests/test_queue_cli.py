import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

MAC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(MAC))
sys.dont_write_bytecode = True
qc = SourceFileLoader("queue_cli", str(MAC / "nsqueue.py")).load_module()
mo = qc.morning

NOW = datetime(2026, 12, 3, 15, 12, 9)
TID = "20261203-151209-ab12"
OPTS = mo.SSH_OPTS


def done(code=0, out="", err=""):
    return SimpleNamespace(returncode=code, stdout=out, stderr=err)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"NS_PI_HOSTS": "u@h1,u@h2"})
        env.start()
        self.addCleanup(env.stop)
        self.calls = []
        self.uploaded = {}
        self.handler = lambda argv: done()
        patch = mock.patch("subprocess.run", self.fake_run)
        patch.start()
        self.addCleanup(patch.stop)

    def fake_run(self, argv, **kw):
        self.calls.append(argv)
        if argv[0] == "rsync":
            src = Path(argv[-2])
            self.uploaded = {str(p.relative_to(src)): p.read_text() for p in src.rglob("*") if p.is_file()}
        if argv[0] == "ssh" and argv[-1] == "true":
            return done(0 if argv[-2] == self.up else 1) if hasattr(self, "up") else done()
        return self.handler(argv)

    def run_cli(self, argv, stdin=None):
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch("sys.stdin", io.StringIO(stdin or "")):
            code = qc.main(argv, now=NOW, token="ab12")
        return code, buf.getvalue()

    def real_calls(self):
        return [c for c in self.calls if c[-1] != "true"]

    def file(self, name, size=3):
        p = self.work / name
        p.write_text("x" * size)
        return str(p)


class Add(Base):
    def test_task_json_and_files(self):
        a, b = self.file("a.txt", 4), self.file("b.md", 2)
        code, out = self.run_cli(["add", "Summarise this\nmore", "--file", a, "--file", b, "--each",
                                  "--max-tokens", "900", "--no-run"])
        self.assertEqual(code, 0)
        task = json.loads(self.uploaded["task.json"])
        self.assertEqual(task, {"id": TID, "title": "Summarise this", "prompt": "Summarise this\nmore",
                                "each": True, "max_tokens": 900, "created": "2026-12-03 15:12"})
        self.assertEqual(self.uploaded["files/a.txt"], "xxxx")
        self.assertEqual(self.uploaded["files/b.md"], "xx")
        self.assertEqual(out, f"queued {TID}: Summarise this\n")

    def test_defaults(self):
        self.run_cli(["add", "hello", "--no-run"])
        task = json.loads(self.uploaded["task.json"])
        self.assertEqual((task["each"], task["max_tokens"], task["title"]), (False, 4096, "hello"))
        self.assertNotIn("files", " ".join(self.uploaded))

    def test_default_title_first_non_empty_line_cut(self):
        self.run_cli(["add", "\n\n  " + "t" * 80 + "\nsecond", "--no-run"])
        self.assertEqual(json.loads(self.uploaded["task.json"])["title"], "t" * 60)

    def test_explicit_title(self):
        self.run_cli(["add", "hello", "--title", "Mine", "--no-run"])
        self.assertEqual(json.loads(self.uploaded["task.json"])["title"], "Mine")

    def test_prompt_from_stdin(self):
        code, _ = self.run_cli(["add", "-", "--no-run"], stdin="from stdin\n")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.uploaded["task.json"])["prompt"], "from stdin\n")

    def assert_rejected(self, argv, text, stdin=None):
        code, out = self.run_cli(argv, stdin=stdin)
        self.assertEqual(code, 1)
        self.assertIn(text, out)
        self.assertEqual(self.calls, [])

    def test_empty_prompt(self):
        self.assert_rejected(["add", "   "], "prompt is empty")
        self.assert_rejected(["add", "-"], "prompt is empty", stdin="\n")

    def test_missing_file(self):
        self.assert_rejected(["add", "p", "--file", str(self.work / "nope")], "not a regular file")

    def test_directory_is_not_a_file(self):
        self.assert_rejected(["add", "p", "--file", str(self.work)], "not a regular file")

    def test_file_too_big(self):
        big = self.work / "big.bin"
        big.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
        self.assert_rejected(["add", "p", "--file", str(big)], "over 2 MB")

    def test_two_mb_exactly_is_fine(self):
        ok = self.work / "ok.bin"
        ok.write_bytes(b"x" * (2 * 1024 * 1024))
        self.assertEqual(self.run_cli(["add", "p", "--file", str(ok), "--no-run"])[0], 0)

    def test_too_many_files(self):
        argv = ["add", "p"]
        for i in range(51):
            argv += ["--file", self.file(f"f{i}.txt")]
        self.assert_rejected(argv, "too many files")

    def test_fifty_files_fine(self):
        argv = ["add", "p", "--no-run"]
        for i in range(50):
            argv += ["--file", self.file(f"f{i}.txt")]
        self.assertEqual(self.run_cli(argv)[0], 0)

    def test_duplicate_base_names(self):
        (self.work / "d1").mkdir()
        (self.work / "d2").mkdir()
        (self.work / "d1" / "x.txt").write_text("1")
        (self.work / "d2" / "x.txt").write_text("2")
        self.assert_rejected(["add", "p", "--file", str(self.work / "d1" / "x.txt"),
                              "--file", str(self.work / "d2" / "x.txt")], "x.txt")

    def test_max_tokens_out_of_range(self):
        for bad in ("0", "16385", "-5"):
            self.assert_rejected(["add", "p", "--max-tokens", bad],
                                 "error: --max-tokens must be between 1 and 16384")

    def test_max_tokens_limit_accepted(self):
        self.assertEqual(self.run_cli(["add", "p", "--max-tokens", "16384", "--no-run"])[0], 0)
        self.assertEqual(json.loads(self.uploaded["task.json"])["max_tokens"], 16384)

    def test_binary_file_refused(self):
        bad = self.work / "blob.bin"
        bad.write_bytes(b"\xff\xfe\x00")
        self.assert_rejected(["add", "p", "--file", str(bad)], f"not text (UTF-8): {bad}")

    def test_each_needs_file(self):
        self.assert_rejected(["add", "p", "--each"], "--each needs")


class Upload(Base):
    def test_three_commands_in_order(self):
        self.up = "u@h2"
        self.run_cli(["add", "hello", "--no-run"])
        cmds = self.real_calls()
        self.assertEqual(len(cmds), 3)
        self.assertEqual(cmds[0], ["ssh", *OPTS, "u@h2", "mkdir", "-p", "nightshift/queue"])
        self.assertEqual(cmds[1][:4], ["rsync", "-a", "-e", "ssh " + " ".join(OPTS)])
        self.assertTrue(cmds[1][4].endswith("/"))
        self.assertEqual(cmds[1][5], f"u@h2:nightshift/queue/.incoming-{TID}/")
        self.assertEqual(cmds[2], ["ssh", *OPTS, "u@h2", "mv", f"nightshift/queue/.incoming-{TID}",
                                   f"nightshift/queue/{TID}"])

    def test_no_host(self):
        self.up = "nobody"
        code, out = self.run_cli(["add", "hello"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "Pi unreachable (tried: u@h1, u@h2)\n")
        self.assertEqual(self.real_calls(), [])

    def test_rsync_failure(self):
        self.handler = lambda a: done(23, err="warn\nrsync: boom\x1b[2J") if a[0] == "rsync" else done()
        code, out = self.run_cli(["add", "hello"])
        self.assertEqual(code, 3)
        self.assertEqual(out, "upload failed: rsync: boom?[2J\n")
        self.assertFalse(any("mv" in c for c in self.real_calls()))
        self.assertEqual(len(self.real_calls()), 2)

    def test_mkdir_failure(self):
        self.handler = lambda a: done(255, err="Permission denied") if "mkdir" in a else done()
        code, out = self.run_cli(["add", "hello"])
        self.assertEqual((code, out), (3, "upload failed: Permission denied\n"))
        self.assertEqual(len(self.real_calls()), 1)


class Start(Base):
    def test_start_command_is_one_string(self):
        code, out = self.run_cli(["add", "hello"])
        self.assertEqual(code, 0)
        cmd = self.real_calls()[-1]
        self.assertEqual(cmd[:len(OPTS) + 2], ["ssh", *OPTS, "u@h1"])
        self.assertEqual(len(cmd), len(OPTS) + 3)
        remote = cmd[-1]
        self.assertIn("--only queue --if-awake", remote)
        self.assertIn(f"--unit nightshift-queue-{TID}", remote)
        self.assertIn('"$HOME/nightshift/runner/nightshift.py"', remote)
        self.assertTrue(remote.startswith("systemd-run --user --collect --quiet"))
        self.assertIn("asked the Pi to run it now", out)

    def test_no_run_skips_start(self):
        self.run_cli(["add", "hello", "--no-run"])
        self.assertEqual(len(self.real_calls()), 3)
        self.assertFalse(any("systemd-run" in c[-1] for c in self.calls))

    def test_start_failure_still_exits_zero(self):
        self.handler = lambda a: done(1, err="no systemd") if "systemd-run" in a[-1] else done()
        code, out = self.run_cli(["add", "hello"])
        self.assertEqual(code, 0)
        self.assertIn(f"queued {TID}: hello", out)
        self.assertIn("could not start it now; it will run tonight at 1 AM", out)


class Listing(Base):
    def lines(self, waiting, finished):
        return "\n".join([json.dumps(w) if isinstance(w, dict) else w for w in waiting] + ["---"] +
                         [json.dumps(d) if isinstance(d, dict) else d for d in finished]) + "\n"

    def test_waiting_and_done(self):
        text = self.lines([{"id": "w1", "title": "First"}, "garbage {", {"id": "w2", "title": "Second"}],
                          [{"id": "d2", "title": "Newer"}, {"id": "d1", "title": "Older"}, "oops"])
        self.handler = lambda a: done(0, out=text)
        code, out = self.run_cli(["list"])
        self.assertEqual(code, 0)
        self.assertEqual(out, "waiting:\n  w1  First\n  w2  Second\ndone (latest 5):\n  d2  Newer\n  d1  Older\n")
        cmd = self.real_calls()[0]
        self.assertEqual(len(cmd), len(OPTS) + 3)
        self.assertIn("nightshift/queue/*/task.json", cmd[-1])
        self.assertIn("queue-done", cmd[-1])
        self.assertIn("head -5", cmd[-1])

    def test_empty(self):
        self.handler = lambda a: done(0, out="---\n")
        code, out = self.run_cli(["list"])
        self.assertEqual(out, "waiting:\n  none\ndone (latest 5):\n  none\n")

    def test_control_characters_replaced(self):
        text = self.lines([{"id": "w\x1b1", "title": "ti\x1b[2Jtle\rx"}], [])
        self.handler = lambda a: done(0, out=text)
        _, out = self.run_cli(["list"])
        self.assertIn("  w?1  ti?[2Jtle?x", out)
        for ch in ("\x1b", "\r"):
            self.assertNotIn(ch, out)

    def test_control_characters_in_queued_title(self):
        code, out = self.run_cli(["add", "p", "--title", "a\x1bb", "--no-run"])
        self.assertIn("queued " + TID + ": a?b", out)

    def test_only_five_done(self):
        text = self.lines([], [{"id": f"d{i}", "title": "t"} for i in range(8)])
        self.handler = lambda a: done(0, out=text)
        _, out = self.run_cli(["list"])
        self.assertEqual(out.count("  d"), 5)

    def test_no_host(self):
        self.up = "nobody"
        code, out = self.run_cli(["list"])
        self.assertEqual((code, out), (2, "Pi unreachable (tried: u@h1, u@h2)\n"))


if __name__ == "__main__":
    unittest.main()
