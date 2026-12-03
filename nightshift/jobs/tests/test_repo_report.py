import os
import subprocess
import tempfile
import unittest
from unittest import mock

import support
from support import nslib

rr = support.load_job("repo-report", "repo_report_run")

# Built at runtime so no literal credential-shaped string sits in this file.
GH_TOKEN = "ghp_" + "Ab3dE6gH9jK2mN5pQ8sT1vW4yZ7bC0eF3hJ6"
SK_KEY = "sk-" + "proj" + "Zx9Qw8Er7Ty6Ui5Op4As3Df2Gh1"
AWS_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"
PEM_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7"
PEM = "-----BEGIN " + "PRIVATE KEY-----\n" + PEM_BODY + "\n-----END " + "PRIVATE KEY-----"


def write(root, rel, text="x = 1\n", binary=False):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if binary else "w") as f:
        f.write(text)


class Secrets(unittest.TestCase):
    def test_detects_kinds_with_lines(self):
        text = "a = 1\ntoken = '%s'\nkey: %s\naws = %s\n%s\n" % (GH_TOKEN, SK_KEY, AWS_KEY, PEM)
        found = rr.scan_text(text)
        kinds = {k for _, k in found}
        self.assertEqual(kinds, {"GitHub token", "API key (sk- style)", "AWS access key ID", "private key"})
        self.assertEqual(dict((k, l) for l, k in found)["GitHub token"], 2)
        self.assertEqual(dict((k, l) for l, k in found)["private key"], 5)

    def test_masking_removes_values(self):
        text = "t = %s\n%s\nk = %s\n" % (GH_TOKEN, PEM, SK_KEY)
        masked = rr.mask_secrets(text)
        for secret in (GH_TOKEN, SK_KEY, PEM_BODY):
            self.assertNotIn(secret, masked)
        self.assertIn("[REDACTED:GitHub token]", masked)
        self.assertIn("[REDACTED:private key]", masked)

    def test_placeholders_and_clean_text_ignored(self):
        self.assertEqual(rr.scan_text("export KEY=sk-xxxxxxxxxxxxxxxxxxxxxxxx\nyour sk-your-key-goes-here-please\n"), [])
        self.assertEqual(rr.scan_text("def main():\n    return 1\n"), [])

    def test_env_files(self):
        self.assertTrue(rr.is_env_file(".env"))
        self.assertTrue(rr.is_env_file(".env.production"))
        self.assertFalse(rr.is_env_file(".env.example"))
        self.assertFalse(rr.is_env_file("env.py"))

    def test_scan_repo_reports_location_only(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "src/cfg.py", "x = 1\nTOKEN = '%s'\n" % GH_TOKEN)
            write(d, ".env", "SECRET=%s\n" % SK_KEY)
            write(d, "README.md", "hello\n")
            findings = rr.scan_repo(d, rr.collect_files(d))
        self.assertIn(("src/cfg.py", 2, "GitHub token"), findings)
        self.assertIn((".env", 1, ".env file committed"), findings)
        self.assertNotIn(GH_TOKEN, repr(findings))
        self.assertNotIn(SK_KEY, repr(findings))


class Pack(unittest.TestCase):
    def make_repo(self, d):
        write(d, "README.md", "# Demo\nUsage: run main.py\n")
        write(d, "main.py", "print('hi')\n")
        write(d, "pkg/util.py", "def f():\n    return 2\n")
        write(d, "tests/test_util.py", "def test_f():\n    assert True\n")
        write(d, "package.json", '{"name": "demo"}\n')
        write(d, "node_modules/dep/index.js", "module.exports = 1\n")
        write(d, "dist/bundle.js", "var a=1\n")
        write(d, "build/out.txt", "out\n")
        write(d, ".next/cache.txt", "c\n")
        write(d, "vendor/lib.go", "package lib\n")
        write(d, "__pycache__/m.pyc", "x")
        write(d, ".git/config", "[core]\n")
        write(d, "package-lock.json", "{}\n")
        write(d, "logo.png", "\x89PNG\x00\x01", binary=False)
        write(d, "font.woff2", "wOF2")
        write(d, "data.bin", b"\x00\x01\x02" * 10, binary=True)
        write(d, "big.txt", "a" * (rr.MAX_FILE_BYTES + 10))
        write(d, ".env", "A=1\n")

    def test_filtering(self):
        with tempfile.TemporaryDirectory() as d:
            self.make_repo(d)
            files = rr.collect_files(d)
            tree = [rel for rel, size in files if rr.packable(rel, size)]
        self.assertEqual(sorted(tree), ["README.md", "main.py", "package.json", "pkg/util.py", "tests/test_util.py"])
        paths = [rel for rel, _ in files]
        for skipped in ("node_modules/dep/index.js", "dist/bundle.js", ".git/config", "vendor/lib.go"):
            self.assertNotIn(skipped, paths)

    def test_priority_order_and_readme_first(self):
        with tempfile.TemporaryDirectory() as d:
            self.make_repo(d)
            files = rr.collect_files(d)
            pack, included = rr.build_pack(d, files)
        self.assertTrue(pack.startswith("# README (README.md)"))
        self.assertIn("Usage: run main.py", pack)
        self.assertEqual(included, ["main.py", "package.json", "tests/test_util.py", "pkg/util.py"])
        self.assertNotIn(".env", pack.split("# SOURCE FILES")[0].split("# FILE TREE")[1])

    def test_budget_respected(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "README.md", "readme\n")
            write(d, "main.py", "a" * 3000 + "\n")
            for i in range(20):
                write(d, "mod/f%02d.py" % i, ("line %d\n" % i) * 400)
            files = rr.collect_files(d)
            pack, included = rr.build_pack(d, files, budget_tokens=2000)
        self.assertLessEqual(rr.est_tokens(pack), 2000)
        self.assertEqual(included[0], "main.py")
        self.assertLess(len(included), 21)

    def test_big_budget_includes_everything(self):
        with tempfile.TemporaryDirectory() as d:
            self.make_repo(d)
            pack, included = rr.build_pack(d, rr.collect_files(d), budget_tokens=60000)
        self.assertEqual(len(included), 4)

    def test_pack_masks_secrets(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "README.md", "key %s\n" % SK_KEY)
            write(d, "app.py", "TOKEN = '%s'\n%s\n" % (GH_TOKEN, PEM))
            write(d, ".env", "S=%s\n" % AWS_KEY)
            pack, _ = rr.build_pack(d, rr.collect_files(d))
        for secret in (SK_KEY, GH_TOKEN, PEM_BODY, AWS_KEY):
            self.assertNotIn(secret, pack)
        self.assertIn("[REDACTED:", pack)

    def test_est_tokens(self):
        self.assertAlmostEqual(rr.est_tokens("a" * 350), 100)


REVIEW = (
    "DESCRIPTION: A tiny demo project\nPROBLEMS:\n1. No tests for pkg (pkg/util.py)\n"
    "2. README misses setup (README.md)\n3. Hard-coded values (main.py)\n"
    "PORTFOLIO-READY: no - too thin"
)


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    subprocess.run(["git"] + list(args), cwd=cwd, env=env, check=True, capture_output=True)


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        self.remotes = os.path.join(t, "remotes")
        self.src = os.path.join(self.remotes, "owner", "alpha.git")
        os.makedirs(self.src)
        git(self.src, "init", "-q")
        write(self.src, "README.md", "# Alpha\nRun it.\n")
        write(self.src, "main.py", "TOKEN = '%s'\nprint('alpha')\n" % GH_TOKEN)
        git(self.src, "add", ".")
        git(self.src, "commit", "-q", "-m", "init")
        self.out = os.path.join(t, "out")
        os.makedirs(self.out)
        self.home = os.path.join(t, "home")
        self.job = os.path.join(t, "job")
        os.makedirs(self.job)
        self.prompts = []

    def model(self, messages, **kw):
        self.prompts.append(messages[-1]["content"])
        return "<think>x</think>" + REVIEW + "\nleaked " + GH_TOKEN

    def api(self, url, headers=None, timeout=60, retries=2):
        self.assertIn("api.github.com/users/levimackay/repos", url)
        self.assertEqual(headers["User-Agent"], "nightshift-report")
        return [
            {"full_name": "owner/alpha", "fork": False, "archived": False},
            {"full_name": "owner/forked", "fork": True, "archived": False},
            {"full_name": "owner/old", "fork": False, "archived": True},
            {"full_name": "owner/missing", "fork": False, "archived": False},
        ]

    def env(self, **extra):
        e = {"NS_OUT": self.out, "NS_HOME": self.home, "NS_JOB_DIR": self.job,
             "NS_CLONE_BASE": "file://" + self.remotes, "NS_LLM_BASE": "http://127.0.0.1:1"}
        e.update(extra)
        return e

    def test_end_to_end(self):
        with mock.patch.dict(os.environ, self.env()), mock.patch.object(nslib, "http_get_json", self.api), \
                mock.patch.object(nslib, "chat", self.model):
            code = rr.main([])
        self.assertEqual(code, 0)
        report = open(os.path.join(self.out, "report.md")).read()
        summary = open(os.path.join(self.out, "summary.txt")).read()
        self.assertEqual(len(self.prompts), 1)  # fork, archived skipped; missing fails to clone
        self.assertIn("## owner/alpha", report)
        self.assertIn("main.py:1 — GitHub token", report)
        self.assertLess(report.index("Possible secrets"), report.index("DESCRIPTION"))
        self.assertIn("owner/missing", report)
        self.assertNotIn("owner/forked", report)
        self.assertNotIn(GH_TOKEN, report + summary + self.prompts[0])
        self.assertIn("[REDACTED:GitHub token]", self.prompts[0])
        self.assertTrue(summary.startswith("Reviewed 1 repos, 1 with possible secrets\n"))
        self.assertIn("Possible GitHub token in owner/alpha at main.py:1", summary)
        self.assertTrue(os.path.isdir(os.path.join(self.home, "cache", "repos", "alpha", ".git")))

    def test_repos_txt_override_limit_and_refresh(self):
        with open(os.path.join(self.job, "repos.txt"), "w") as f:
            f.write("# comment\nowner/alpha\nowner/other\n")
        with mock.patch.dict(os.environ, self.env(NS_REPO_LIMIT="1")), \
                mock.patch.object(nslib, "http_get_json", side_effect=AssertionError("no network")), \
                mock.patch.object(nslib, "chat", self.model):
            self.assertEqual(rr.main([]), 0)
        self.assertEqual(len(self.prompts), 1)
        # new commit upstream shows up through fetch + reset
        write(self.src, "extra.py", "added_later = True\n")
        git(self.src, "add", ".")
        git(self.src, "commit", "-q", "-m", "more")
        with mock.patch.dict(os.environ, self.env(NS_REPO_LIMIT="1")), mock.patch.object(nslib, "chat", self.model):
            self.assertEqual(rr.main([]), 0)
        self.assertIn("added_later", self.prompts[-1])

    def test_summary_without_secrets_uses_model_pick(self):
        write(self.src, "main.py", "print('clean')\n")
        git(self.src, "add", ".")
        git(self.src, "commit", "-q", "-m", "clean")
        replies = []

        def model(messages, **kw):
            text = messages[-1]["content"]
            replies.append(text)
            if "most serious" in text:
                return "1"
            return REVIEW

        with mock.patch.dict(os.environ, self.env()), mock.patch.object(nslib, "http_get_json", self.api), \
                mock.patch.object(nslib, "chat", model):
            self.assertEqual(rr.main([]), 0)
        summary = open(os.path.join(self.out, "summary.txt")).read().splitlines()
        self.assertEqual(summary[0], "Reviewed 1 repos, 0 with possible secrets")
        self.assertEqual(summary[1], "owner/alpha: No tests for pkg (pkg/util.py)")

    def test_all_fail_exits_nonzero(self):
        with open(os.path.join(self.job, "repos.txt"), "w") as f:
            f.write("owner/nope\n")
        with mock.patch.dict(os.environ, self.env()), mock.patch.object(nslib, "chat", self.model):
            self.assertEqual(rr.main([]), 1)
        self.assertIn("Reviewed 0 repos", open(os.path.join(self.out, "summary.txt")).read())


if __name__ == "__main__":
    unittest.main()
