import io
import json
import os
import unittest
import urllib.error
from unittest import mock

import support
from support import nslib


class FakeResp:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code):
    return urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(b""))


class ExtractJson(unittest.TestCase):
    def test_plain_and_fenced(self):
        self.assertEqual(nslib.extract_json('[{"a": 1}]'), [{"a": 1}])
        self.assertEqual(nslib.extract_json('```json\n{"a": 1}\n```'), {"a": 1})

    def test_prose_around(self):
        text = 'Sure! Here you go: [{"q": "x [y]"}] hope that helps {not json'
        self.assertEqual(nslib.extract_json(text), [{"q": "x [y]"}])

    def test_skips_broken_first_candidate(self):
        self.assertEqual(nslib.extract_json('see [1, 2 and then {"ok": true}'), {"ok": True})

    def test_kind_filter(self):
        text = '{"a": [1, 2]}'
        self.assertEqual(nslib.extract_json(text, "array"), [1, 2])
        self.assertEqual(nslib.extract_json(text, "object"), {"a": [1, 2]})

    def test_none_when_absent(self):
        self.assertIsNone(nslib.extract_json("no json here"))
        self.assertIsNone(nslib.extract_json(""))
        self.assertIsNone(nslib.extract_json(None))

    def test_think_block_removed(self):
        self.assertEqual(nslib.extract_json('<think>maybe [9]</think>[1]'), [1])

    def test_items_wrapper_and_salvage(self):
        self.assertEqual(nslib.extract_items('{"questions": [{"question": "a"}, 3]}', "question"),
                         [{"question": "a"}])
        cut = '[{"question": "a"}, {"question": "b"}, {"question": "c", "answer_'
        self.assertEqual([i["question"] for i in nslib.extract_items(cut, "question")], ["a", "b"])
        self.assertEqual(nslib.extract_items("nothing", "question"), [])


class Http(unittest.TestCase):
    def test_retries_then_succeeds(self):
        calls = []

        def fake(req, timeout):
            calls.append(timeout)
            if len(calls) < 3:
                raise http_error(503)
            return FakeResp({"ok": 1})

        with mock.patch.object(nslib, "urlopen", fake), mock.patch.object(nslib, "sleep", lambda s: None):
            self.assertEqual(nslib.http_json("http://x", {"a": 1}, timeout=600), {"ok": 1})
        self.assertEqual(calls, [600, 600, 600])

    def test_client_error_not_retried(self):
        calls = []

        def fake(req, timeout):
            calls.append(1)
            raise http_error(404)

        with mock.patch.object(nslib, "urlopen", fake), mock.patch.object(nslib, "sleep", lambda s: None):
            with self.assertRaises(urllib.error.HTTPError):
                nslib.http_json("http://x")
        self.assertEqual(len(calls), 1)

    def test_gives_up(self):
        def fake(req, timeout):
            raise TimeoutError("slow")

        with mock.patch.object(nslib, "urlopen", fake), mock.patch.object(nslib, "sleep", lambda s: None):
            with self.assertRaises(RuntimeError):
                nslib.http_json("http://x", retries=1)

    def test_chat_shape_and_think(self):
        seen = {}

        def fake(req, timeout):
            seen["url"] = req.full_url
            seen["body"] = json.loads(req.data)
            return FakeResp({"choices": [{"message": {"content": "<think>hm</think> hello "}}]})

        env = {"NS_LLM_BASE": "http://127.0.0.1:18080/", "NS_MODEL": "m"}
        with mock.patch.dict(os.environ, env), mock.patch.object(nslib, "urlopen", fake):
            out = nslib.chat([{"role": "user", "content": "hi"}], temperature=0.3, max_tokens=5)
        self.assertEqual(out, "hello")
        self.assertEqual(seen["url"], "http://127.0.0.1:18080/v1/chat/completions")
        self.assertEqual(seen["body"]["model"], "m")
        self.assertEqual(seen["body"]["max_tokens"], 5)
        self.assertEqual(seen["body"]["temperature"], 0.3)


if __name__ == "__main__":
    unittest.main()
