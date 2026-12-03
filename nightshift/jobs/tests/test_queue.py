import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import support
from support import nslib

q = support.load_job("queue", "queue_run")
real_server_healthy = q.server_healthy

JOB_DIR = os.path.join(support.JOBS, "queue")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.out = Path(self.tmp.name) / "out"
        self.home.mkdir()
        self.out.mkdir()
        self.calls = []
        self.replies = []
        self.hook = None
        self.far = 10 ** 12
        self.healthy = False
        patches = [
            mock.patch.dict(os.environ, {"NS_HOME": str(self.home), "NS_OUT": str(self.out),
                                         "NS_JOB_DIR": JOB_DIR, "NS_CTX": "131072"}),
            mock.patch.object(nslib, "chat", self.chat),
            mock.patch.object(nslib, "soft_deadline", lambda d: self.far),
            mock.patch.object(q, "server_healthy", lambda: self.healthy),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def chat(self, messages, **kw):
        self.calls.append((messages, kw))
        if self.hook:
            self.hook(len(self.calls))
        if self.replies:
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        return "answer %d" % len(self.calls)

    def add(self, tid, prompt="do it", files=None, raw=None, **extra):
        d = self.home / "queue" / tid
        d.mkdir(parents=True)
        if raw is not None:
            (d / "task.json").write_text(raw)
        else:
            task = {"id": tid, "title": "Title " + tid, "prompt": prompt, "each": False,
                    "max_tokens": 4096, "created": "2026-12-03 10:00"}
            task.update(extra)
            (d / "task.json").write_text(json.dumps(task))
        if files is not None:
            (d / "files").mkdir()
            for name, data in files.items():
                (d / "files" / name).write_bytes(data if isinstance(data, bytes) else data.encode())
        return d

    def run_job(self):
        return q.main()

    def status(self, tid):
        return json.loads((self.out / tid / "status.json").read_text())

    def queued(self):
        return [p.name for p in q.list_tasks(self.home)]

    def done_dir(self):
        return self.home / "queue-done"

    def summary(self):
        return (self.out / "summary.txt").read_text().splitlines()


class Empty(Base):
    def test_no_queue_folder(self):
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(self.summary(), ["nothing to do"])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["summary.txt"])
        self.assertEqual(self.calls, [])

    def test_only_dot_folders_and_files(self):
        self.add(".incoming-x")
        (self.home / "queue" / "stray.txt").write_text("x")
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(self.summary(), ["nothing to do"])
        self.assertEqual(self.calls, [])
        self.assertTrue((self.home / "queue" / ".incoming-x").is_dir())
        self.assertFalse(self.done_dir().exists())


class Single(Base):
    def test_no_files(self):
        self.add("t1", prompt="Say hi", max_tokens=100)
        self.replies = ["hello"]
        self.assertEqual(self.run_job(), 0)
        messages, kw = self.calls[0]
        self.assertEqual(messages[0], {"role": "system", "content": q.SYSTEM})
        self.assertEqual(messages[1], {"role": "user", "content": "Say hi"})
        self.assertEqual(kw, {"max_tokens": 100, "timeout": q.CHAT_TIMEOUT})
        self.assertEqual((self.out / "t1" / "result.md").read_text(), "hello\n")
        st = self.status("t1")
        self.assertEqual((st["id"], st["title"], st["status"]), ("t1", "Title t1", "done"))
        self.assertEqual((st["outputs"], st["errors"], st["not_done"]), (["result.md"], [], []))
        self.assertTrue(st["started"] and st["finished"])
        self.assertEqual(json.loads((self.out / "t1" / "task.json").read_text())["prompt"], "Say hi")

    def test_system_message_text(self):
        self.assertEqual(q.SYSTEM, "You are working through a queue of tasks while nobody is watching. "
                         "Do exactly what the task asks and nothing else. If the task cannot be done with "
                         "what you were given, say what is missing in one short paragraph. "
                         "Answer in plain text or Markdown.")

    def test_default_max_tokens(self):
        self.add("t1", max_tokens=None)
        self.run_job()
        self.assertEqual(self.calls[0][1], {"max_tokens": 4096, "timeout": q.CHAT_TIMEOUT})

    def test_two_files_message_layout(self):
        self.add("t1", prompt="Compare", files={"b.txt": "second\n", "a.txt": "first"})
        self.run_job()
        user = self.calls[0][0][1]["content"]
        self.assertEqual(user, "Compare\n\n===== FILE: a.txt =====\nfirst\n===== FILE: b.txt =====\nsecond\n")
        self.assertEqual(len(self.calls), 1)

    def test_non_text_file_skipped_and_partial(self):
        self.add("t1", files={"a.txt": "fine", "b.bin": b"\xff\xfe\x00\x80"})
        self.assertEqual(self.run_job(), 1)
        self.assertNotIn("b.bin", self.calls[0][0][1]["content"])
        st = self.status("t1")
        self.assertEqual(st["status"], "partial")
        self.assertEqual(st["errors"], ["b.bin: not text"])
        self.assertEqual(st["outputs"], ["result.md"])

    def test_subfolders_in_files_ignored(self):
        d = self.add("t1", files={"a.txt": "fine"})
        (d / "files" / "sub").mkdir()
        (d / "files" / "sub" / "x.txt").write_text("hidden")
        self.run_job()
        self.assertNotIn("hidden", self.calls[0][0][1]["content"])
        self.assertEqual(self.status("t1")["status"], "done")

    def test_oversize_fails_with_message(self):
        self.add("t1", prompt="p", max_tokens=100, files={"big.txt": "x" * 600})
        with mock.patch.dict(os.environ, {"NS_CTX": "2200"}):
            self.assertEqual(self.run_job(), 1)
        limit = (2200 - 100 - 2000) * 3
        n = len(q.user_message("p", [("big.txt", "x" * 600)]))
        st = self.status("t1")
        self.assertEqual(st["status"], "failed")
        self.assertEqual(st["errors"], [f"task: input too large: {n} chars, limit {limit}. Split it or use each mode."])
        self.assertEqual(self.calls, [])
        self.assertEqual(st["outputs"], [])

    def test_limit_formula(self):
        self.assertEqual(q.limit_chars(131072, 4096), (131072 - 4096 - 2000) * 3)
        self.add("t1", max_tokens=1000, files={"a.txt": "x" * 100})
        with mock.patch.dict(os.environ, {"NS_CTX": "3200"}):
            self.run_job()
        self.assertEqual(self.status("t1")["status"], "done")

    def test_empty_reply_is_error(self):
        self.add("t1")
        self.replies = ["   "]
        self.assertEqual(self.run_job(), 1)
        st = self.status("t1")
        self.assertEqual((st["status"], st["errors"]), ("failed", ["task: empty reply"]))


class EachMode(Base):
    def test_one_output_per_file(self):
        self.add("t1", prompt="Summarise", each=True, files={"a.txt": "AA", "b.md": "BB"})
        self.replies = ["sum a", "sum b"]
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0][0][1]["content"], "Summarise\n\n===== FILE: a.txt =====\nAA")
        self.assertEqual(self.calls[1][0][1]["content"], "Summarise\n\n===== FILE: b.md =====\nBB")
        self.assertEqual((self.out / "t1" / "out" / "a.txt.md").read_text(), "sum a\n")
        self.assertEqual((self.out / "t1" / "out" / "b.md.md").read_text(), "sum b\n")
        self.assertFalse((self.out / "t1" / "result.md").exists())
        self.assertEqual(self.status("t1")["outputs"], ["out/a.txt.md", "out/b.md.md"])

    def test_non_text_skipped(self):
        self.add("t1", each=True, files={"a.txt": "AA", "b.bin": b"\xff\xff"})
        self.assertEqual(self.run_job(), 1)
        st = self.status("t1")
        self.assertEqual((st["status"], st["errors"]), ("partial", ["b.bin: not text"]))
        self.assertEqual(len(self.calls), 1)

    def test_oversize_file_skipped(self):
        self.add("t1", prompt="p", each=True, max_tokens=100, files={"a.txt": "small", "b.txt": "y" * 400})
        with mock.patch.dict(os.environ, {"NS_CTX": "2120"}):
            self.run_job()
        limit = (2120 - 100 - 2000) * 3
        n = len(q.user_message("p", [("b.txt", "y" * 400)]))
        st = self.status("t1")
        self.assertEqual(st["status"], "partial")
        self.assertEqual(st["errors"], [f"b.txt: input too large: {n} chars, limit {limit}. Split it or use each mode."])
        self.assertEqual(st["outputs"], ["out/a.txt.md"])

    def test_no_files_fails(self):
        self.add("t1", each=True)
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.status("t1")["status"], "failed")

    def test_one_file_exception_keeps_going(self):
        self.add("t1", each=True, files={"a.txt": "A", "b.txt": "B"})
        self.replies = [ValueError("odd"), "ok b"]
        self.run_job()
        st = self.status("t1")
        self.assertEqual((st["status"], st["errors"], st["outputs"]), ("partial", ["a.txt: odd"], ["out/b.txt.md"]))

    def test_deadline_midway_is_partial_with_not_done(self):
        self.add("t1", each=True, files={"a.txt": "A", "b.txt": "B", "c.txt": "C"})
        times = iter([0, 0, 10 ** 13])
        with mock.patch.object(q.time, "monotonic", lambda: next(times)):
            self.assertEqual(self.run_job(), 1)
        st = self.status("t1")
        self.assertEqual(st["status"], "partial")
        self.assertEqual(st["outputs"], ["out/a.txt.md"])
        self.assertEqual(st["not_done"], ["b.txt", "c.txt"])
        self.assertEqual(self.queued(), [])


class Bad(Base):
    def test_bad_task_json_variants(self):
        self.add("t1", raw="{not json")
        self.add("t2", raw="[1, 2]")
        self.add("t3", raw=json.dumps({"title": "x"}))
        self.add("t4", raw=json.dumps({"prompt": "   "}))
        self.add("t5", raw=json.dumps({"prompt": 5}))
        self.add("t6")
        (self.home / "queue" / "t6" / "task.json").unlink()
        self.assertEqual(self.run_job(), 1)
        for tid in ("t1", "t2", "t3", "t4", "t5", "t6"):
            st = self.status(tid)
            self.assertEqual((st["status"], st["errors"]), ("failed", ["task: bad task.json"]), tid)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.queued(), [])

    def test_ordinary_exception_fails_only_that_task(self):
        self.add("a1")
        self.add("a2")
        self.replies = [KeyError("boom"), "fine"]
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.status("a1")["status"], "failed")
        self.assertIn("boom", self.status("a1")["errors"][0])
        self.assertEqual(self.status("a2")["status"], "done")
        self.assertEqual(self.queued(), [])


class Lifecycle(Base):
    def test_done_task_moves_and_does_not_rerun(self):
        self.add("t1")
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(self.queued(), [])
        self.assertTrue((self.done_dir() / "t1" / "task.json").is_file())
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.summary(), ["nothing to do"])

    def test_failed_task_is_moved_too(self):
        self.add("t1", raw="nope")
        self.run_job()
        self.assertTrue((self.done_dir() / "t1").is_dir())

    def test_target_exists_gets_suffix(self):
        (self.done_dir() / "t1").mkdir(parents=True)
        (self.done_dir() / "t1-2").mkdir()
        self.add("t1")
        self.run_job()
        self.assertTrue((self.done_dir() / "t1-3" / "task.json").is_file())
        self.assertFalse((self.done_dir() / "t1" / "task.json").exists())

    def test_runs_in_sorted_order(self):
        self.add("20261203-b", prompt="second")
        self.add("20261203-a", prompt="first")
        self.add(".incoming-z")
        self.run_job()
        self.assertEqual([m[0][1]["content"] for m in self.calls], ["first", "second"])
        lines = (self.out / "tasks.md").read_text().splitlines()
        self.assertTrue(lines[0].startswith("- 20261203-a |"))
        self.assertTrue(lines[1].startswith("- 20261203-b |"))
        self.assertTrue((self.home / "queue" / ".incoming-z").is_dir())

    def test_unreachable_stops_and_leaves_queue(self):
        self.add("t1")
        self.add("t2")
        self.add("t3")
        self.replies = ["ok one", RuntimeError("request failed")]
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.queued(), ["t2", "t3"])
        self.assertFalse((self.out / "t2").exists())
        self.assertTrue((self.out / "t1" / "result.md").is_file())
        self.assertTrue((self.done_dir() / "t1").is_dir())
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.summary()[0], "1 done, 0 partial, 0 failed, 2 still queued")
        self.assertNotIn("t2", (self.out / "tasks.md").read_text())

    def test_unreachable_on_first_task_leaves_no_output(self):
        self.add("t1")
        self.replies = [RuntimeError("down")]
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.queued(), ["t1"])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["summary.txt"])
        self.assertEqual(self.summary(), ["0 done, 0 partial, 0 failed, 1 still queued"])

    def test_unreachable_in_each_mode_removes_output(self):
        self.add("t1", each=True, files={"a.txt": "A", "b.txt": "B"})
        self.replies = ["fine", RuntimeError("down")]
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.queued(), ["t1"])
        self.assertFalse((self.out / "t1").exists())

    def test_deadline_passed_leaves_tasks_queued(self):
        self.add("t1")
        self.add("t2")
        self.far = -1
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.queued(), ["t1", "t2"])
        self.assertEqual(self.summary(), ["0 done, 0 partial, 0 failed, 2 still queued"])
        self.assertFalse((self.out / "tasks.md").exists())

    def test_deadline_after_first_task(self):
        self.add("t1")
        self.add("t2")
        times = iter([0, 10 ** 13])
        with mock.patch.object(q.time, "monotonic", lambda: next(times)):
            self.assertEqual(self.run_job(), 0)
        self.assertEqual(self.queued(), ["t2"])
        self.assertEqual(self.summary()[0], "1 done, 0 partial, 0 failed, 1 still queued")


class Growing(Base):
    def test_task_added_during_run_is_handled(self):
        self.add("t1", prompt="first")
        self.hook = lambda n: self.add("t2", prompt="late") if n == 1 else None
        self.assertEqual(self.run_job(), 0)
        self.assertEqual([m[0][1]["content"] for m in self.calls], ["first", "late"])
        self.assertEqual(self.queued(), [])
        self.assertTrue((self.done_dir() / "t2").is_dir())

    def test_failed_task_is_not_picked_up_twice_in_a_run(self):
        self.add("t1")
        self.replies = [RuntimeError("down")]
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(len(self.calls), 1)


class ServerUp(Base):
    def test_failed_call_with_server_up_fails_only_that_task(self):
        self.add("t1")
        self.add("t2")
        self.healthy = True
        self.replies = [RuntimeError("timed out"), "fine"]
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.queued(), [])
        st = self.status("t1")
        self.assertEqual(st["status"], "failed")
        self.assertIn("with the server up: timed out", st["errors"][0])
        self.assertFalse((self.done_dir() / "t1" / "unreachable").exists())
        self.assertEqual(self.status("t2")["status"], "done")
        self.assertEqual(self.summary()[0], "1 done, 0 partial, 1 failed, 0 still queued")

    def test_each_mode_carries_on_after_a_failed_call(self):
        self.add("t1", each=True, files={"a.txt": "A", "b.txt": "B"})
        self.healthy = True
        self.replies = [RuntimeError("timed out"), "fine"]
        self.assertEqual(self.run_job(), 1)
        st = self.status("t1")
        self.assertEqual((st["status"], st["outputs"]), ("partial", ["out/b.txt.md"]))
        self.assertIn("a.txt: the model call failed with the server up", st["errors"][0])


class Health(unittest.TestCase):
    def check(self, reply):
        def fake(url, **kw):
            self.seen = (url, kw)
            if isinstance(reply, Exception):
                raise reply
            return reply

        with mock.patch.dict(os.environ, {"NS_LLM_BASE": "http://127.0.0.1:18080/"}), \
                mock.patch.object(nslib, "http_json", fake):
            return real_server_healthy()

    def test_ok(self):
        self.assertTrue(self.check({"status": "ok"}))
        self.assertEqual(self.seen, ("http://127.0.0.1:18080/health",
                                     {"timeout": q.HEALTH_TIMEOUT, "retries": 0}))

    def test_not_ok(self):
        for reply in ({"status": "loading model"}, ["ok"], RuntimeError("down"), OSError("refused")):
            self.assertFalse(self.check(reply), reply)

    def test_no_server_address(self):
        with mock.patch.dict(os.environ, clear=True):
            self.assertFalse(real_server_healthy())


class StopTime(Base):
    def stop_in(self, seconds):
        p = mock.patch.dict(os.environ, {"NS_STOP_AT": str(seconds)})
        p.start()
        self.addCleanup(p.stop)

    def test_too_close_to_the_stop_time_starts_nothing(self):
        import time
        self.add("t1")
        self.stop_in(int(time.time()) + q.STOP_RESERVE - 60)
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.queued(), ["t1"])
        self.assertEqual(self.summary(), ["0 done, 0 partial, 0 failed, 1 still queued"])

    def test_far_stop_time_runs_the_task(self):
        import time
        self.add("t1")
        self.stop_in(int(time.time()) + q.STOP_RESERVE + 3600)
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(self.queued(), [])

    def test_bad_stop_time_is_ignored(self):
        self.add("t1")
        self.stop_in("soon")
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(self.queued(), [])

    def test_job_timeout_still_wins_when_sooner(self):
        import time
        self.add("t1")
        self.far = -1
        self.stop_in(int(time.time()) + q.STOP_RESERVE + 3600)
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(self.queued(), ["t1"])


class Caps(Base):
    def test_max_tokens_capped(self):
        self.add("t1", max_tokens=50000)
        self.run_job()
        self.assertEqual(self.calls[0][1], {"max_tokens": 16384, "timeout": q.CHAT_TIMEOUT})


class GiveUp(Base):
    def counter(self, tid):
        return (self.home / "queue" / tid / "unreachable").read_text().strip()

    def test_counter_on_first_two_runs(self):
        self.add("t1")
        self.replies = [RuntimeError("down"), RuntimeError("down")]
        self.assertEqual(self.run_job(), 1)
        self.assertEqual((self.queued(), self.counter("t1")), (["t1"], "1"))
        self.assertEqual(self.run_job(), 1)
        self.assertEqual((self.queued(), self.counter("t1")), (["t1"], "2"))
        self.assertFalse((self.out / "t1").exists())

    def test_third_run_gives_up_and_continues(self):
        self.add("t1")
        self.add("t2", prompt="next")
        (self.home / "queue" / "t1" / "unreachable").write_text("2\n")
        self.replies = [RuntimeError("down"), "fine"]
        self.assertEqual(self.run_job(), 1)
        st = self.status("t1")
        self.assertEqual(st["status"], "failed")
        self.assertEqual(st["errors"], ["task: gave up, the model server failed on 3 runs: down"])
        self.assertTrue((self.done_dir() / "t1").is_dir())
        self.assertEqual(self.status("t2")["status"], "done")
        self.assertEqual(self.queued(), [])

    def test_bad_counter_file_counts_as_zero(self):
        self.add("t1")
        (self.home / "queue" / "t1" / "unreachable").write_text("lots")
        self.replies = [RuntimeError("down")]
        self.run_job()
        self.assertEqual((self.queued(), self.counter("t1")), (["t1"], "1"))

    def test_each_mode_gives_up_keeps_first_output(self):
        self.add("t1", each=True, files={"a.txt": "A", "b.txt": "B", "c.txt": "C"})
        (self.home / "queue" / "t1" / "unreachable").write_text("2")
        self.replies = ["out a", RuntimeError("down")]
        self.assertEqual(self.run_job(), 1)
        st = self.status("t1")
        self.assertEqual(st["status"], "partial")
        self.assertEqual(st["outputs"], ["out/a.txt.md"])
        self.assertEqual(st["not_done"], ["b.txt", "c.txt"])
        self.assertIn("gave up, the model server failed on 3 runs", st["errors"][0])
        self.assertEqual((self.out / "t1" / "out" / "a.txt.md").read_text(), "out a\n")
        self.assertTrue((self.done_dir() / "t1").is_dir())


class Reports(Base):
    def test_reports_exist_while_next_task_runs(self):
        self.add("t1", title="First")
        self.add("t2")
        seen = {}

        def hook(n):
            if n == 2:
                seen["tasks"] = (self.out / "tasks.md").read_text()
                seen["summary"] = self.summary()

        self.hook = hook
        self.run_job()
        self.assertEqual(seen["tasks"], "- t1 | done | First | t1/result.md\n")
        self.assertEqual(seen["summary"], ["1 done, 0 partial, 0 failed, 1 still queued", "First"])

    def test_pipe_in_title_replaced(self):
        self.add("t1", title="a | b|c")
        self.run_job()
        self.assertEqual((self.out / "tasks.md").read_text(), "- t1 | done | a / b/c | t1/result.md\n")

    def test_tasks_md_and_summary(self):
        self.add("t1", title="First thing")
        self.add("t2", raw="bad")
        self.add("t3", title="Third\nthing", each=True, files={"a.txt": "A", "b.bin": b"\xff"})
        self.add("t4", title="Fourth")
        self.assertEqual(self.run_job(), 1)
        self.assertEqual((self.out / "tasks.md").read_text(), "\n".join([
            "- t1 | done | First thing | t1/result.md",
            "- t2 | failed | t2 | -",
            "- t3 | partial | Third thing | t3/out/a.txt.md",
            "- t4 | done | Fourth | t4/result.md", ""]))
        self.assertEqual(self.summary(), ["2 done, 1 partial, 1 failed, 0 still queued",
                                          "First thing; t2; Third thing"])

    def test_summary_titles_cut_at_120(self):
        for i in range(3):
            self.add(f"t{i}", title="x" * 100)
        self.run_job()
        self.assertEqual(len(self.summary()[1]), 120)

    def test_exit_zero_when_all_done(self):
        self.add("t1")
        self.add("t2")
        self.assertEqual(self.run_job(), 0)

    def test_log_has_no_prompt_or_file_content(self):
        self.add("t1", prompt="SECRET-PROMPT", files={"a.txt": "SECRET-FILE"})
        err, out = io.StringIO(), io.StringIO()
        with redirect_stderr(err), redirect_stdout(out):
            self.run_job()
        for text in (err.getvalue(), out.getvalue()):
            self.assertNotIn("SECRET", text)
        self.assertIn("t1", err.getvalue())


if __name__ == "__main__":
    unittest.main()
