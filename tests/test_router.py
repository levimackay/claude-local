#!/usr/bin/env python3
"""Unit tests for bin/claude-local-router.

Stdlib only. Spins up a fake upstream HTTP server on a free localhost port
for every test -- nothing here ever contacts the gaming PC. Run with:

    python3 -m unittest tests.test_router -v

or just:

    python3 tests/test_router.py
"""

import http.client
import importlib.util
import json
import os
import socket
import sys
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROUTER_PATH = Path(__file__).resolve().parent.parent / "bin" / "claude-local-router"


# --------------------------------------------------------------------------
# fake upstream: stands in for llama-server or Ollama
# --------------------------------------------------------------------------

class FakeUpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if self.path == "/health":
            self._json(200, {"status": "ok"})
        elif self.path == "/api/version":
            self._json(200, {"version": "0.0.0-test"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = {}
        self.server.received.append({
            "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": body,
        })
        if body.get("stream"):
            self._sse()
        else:
            self._json(200, {
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": body.get("model"),
                "content": [{"type": "text", "text": "ok"}],
                "usage": {"input_tokens": 12, "output_tokens": 3},
            })

    def _json(self, status, obj):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # Three SSE events, written as separate chunks with a real gap between
    # them, so a test client can tell "forwarded live" from "buffered then
    # dumped all at once."
    SSE_EVENTS = [
        b'event: message_start\ndata: {"type":"message_start"}\n\n',
        b'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"text":"hel"}}\n\n',
        b'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"text":"lo"}}\n\n',
    ]
    SSE_CHUNK_DELAY_S = 0.15

    def _sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for i, chunk in enumerate(self.SSE_EVENTS):
            if i > 0:
                time.sleep(self.SSE_CHUNK_DELAY_S)
            self.wfile.write(f"{len(chunk):x}\r\n".encode())
            self.wfile.write(chunk)
            self.wfile.write(b"\r\n")
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


def start_http_server(handler_cls):
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    server.received = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def stop_http_server(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# --------------------------------------------------------------------------
# router module loader -- fresh module instance per test, config read from
# os.environ at import time, so we set env vars, import, then restore env
# --------------------------------------------------------------------------

def load_router(env):
    saved = dict(os.environ)
    os.environ.update(env)
    try:
        # ROUTER_PATH has no .py suffix, so spec_from_file_location can't
        # infer a loader from the extension -- build one explicitly.
        mod_name = f"claude_local_router_test_{uuid.uuid4().hex}"
        loader = SourceFileLoader(mod_name, str(ROUTER_PATH))
        spec = importlib.util.spec_from_loader(mod_name, loader)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        loader.exec_module(mod)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return mod


def base_env(**overrides):
    env = {
        "ROUTER_SMALL_MODEL": "local-small",
        "ROUTER_SMALL_UPSTREAM": "http://127.0.0.1:1",  # unused unless overridden
        "ROUTER_SMALL_UPSTREAM_MODEL": "local-small",
        "ROUTER_PRIMARY": "http://127.0.0.1:1",
        "ROUTER_FALLBACK": "http://127.0.0.1:1",
        "ROUTER_FALLBACK_MODEL": "gpt-oss-cc:20b",
    }
    env.update(overrides)
    return env


class LogCapture:
    """Swaps the router module's log stream for an in-memory buffer."""

    def __init__(self, mod):
        import io
        self.buf = io.StringIO()
        mod.set_log_stream(self.buf)

    def text(self):
        return self.buf.getvalue()


# --------------------------------------------------------------------------
# base test case: manages a router instance + whatever fake upstreams a
# test needs, all torn down automatically
# --------------------------------------------------------------------------

class RouterTestCase(unittest.TestCase):
    def setUp(self):
        self._fakes = []

    def tearDown(self):
        for server, thread in self._fakes:
            stop_http_server(server, thread)

    def spawn_fake(self):
        server, thread = start_http_server(FakeUpstreamHandler)
        self._fakes.append((server, thread))
        return server

    def spawn_router(self, env):
        mod = load_router(env)
        log = LogCapture(mod)
        ThreadingHTTPServer.allow_reuse_address = True
        server = ThreadingHTTPServer(("127.0.0.1", 0), mod.ProxyHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: stop_http_server(server, thread))
        port = server.server_address[1]
        return mod, server, port, log

    def post(self, port, path, payload, headers=None, timeout=10):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            body = json.dumps(payload).encode()
            h = {"Content-Type": "application/json"}
            if headers:
                h.update(headers)
            conn.request("POST", path, body=body, headers=h)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
        finally:
            conn.close()


# --------------------------------------------------------------------------
# tests
# --------------------------------------------------------------------------

class TestRouting(RouterTestCase):
    def test_routes_to_primary_by_default(self):
        primary = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
        ))

        status, _headers, data = self.post(port, "/v1/messages", {
            "model": "qwen3.6-coder",
            "max_tokens": 100,
            "messages": [{"role": "user", "content": "hi"}],
        })

        self.assertEqual(status, 200)
        parsed = json.loads(data)
        self.assertEqual(parsed["model"], "qwen3.6-coder")
        self.assertEqual(len(primary.received), 1)
        self.assertEqual(primary.received[0]["body"]["model"], "qwen3.6-coder")

    def test_small_model_routes_to_small_upstream_and_rewrites(self):
        small = self.spawn_fake()
        primary = self.spawn_fake()  # must NOT be contacted
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_SMALL_UPSTREAM=f"http://127.0.0.1:{small.server_address[1]}",
            ROUTER_SMALL_UPSTREAM_MODEL="qwen-mac-small",
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
        ))

        status, _headers, data = self.post(port, "/v1/messages", {
            "model": "local-small",
            "max_tokens": 50,
            "messages": [{"role": "user", "content": "summarize this"}],
        })

        self.assertEqual(status, 200)
        self.assertEqual(len(small.received), 1)
        self.assertEqual(len(primary.received), 0, "small-model requests must not touch primary")
        sent_body = small.received[0]["body"]
        self.assertEqual(sent_body["model"], "qwen-mac-small")
        # thinking must be forced off, or Qwen3.5's hybrid reasoning burns
        # the whole output budget on a title/summary call (see docs/router.md)
        self.assertEqual(sent_body.get("thinking"), {"type": "disabled"})

    def test_headers_forwarded(self):
        primary = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
        ))

        status, _headers, _data = self.post(port, "/v1/messages", {
            "model": "qwen3.6-coder",
            "max_tokens": 10,
            "messages": [{"role": "user", "content": "hi"}],
        }, headers={"x-api-key": "sk-test-123", "anthropic-version": "2023-06-01"})

        self.assertEqual(status, 200)
        recv_headers = primary.received[0]["headers"]
        self.assertEqual(recv_headers.get("x-api-key"), "sk-test-123")
        self.assertEqual(recv_headers.get("anthropic-version"), "2023-06-01")


class TestFallback(RouterTestCase):
    def test_fallback_when_primary_down(self):
        dead_port = free_port()  # nothing listens here -> connection refused
        fallback = self.spawn_fake()
        mod, _server, port, log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{dead_port}",
            ROUTER_FALLBACK=f"http://127.0.0.1:{fallback.server_address[1]}",
            ROUTER_FALLBACK_MODEL="gpt-oss-cc:20b",
        ))

        status, _headers, data = self.post(port, "/v1/messages", {
            "model": "qwen3.6-coder",
            "max_tokens": 20,
            "messages": [{"role": "user", "content": "hi"}],
        })

        self.assertEqual(status, 200)
        self.assertEqual(len(fallback.received), 1)
        self.assertEqual(fallback.received[0]["body"]["model"], "gpt-oss-cc:20b")
        self.assertIn("WARN", log.text())
        self.assertIn("-> fallback", log.text())

    def test_503_when_all_down(self):
        dead1, dead2 = free_port(), free_port()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{dead1}",
            ROUTER_FALLBACK=f"http://127.0.0.1:{dead2}",
        ))

        status, _headers, data = self.post(port, "/v1/messages", {
            "model": "qwen3.6-coder",
            "max_tokens": 20,
            "messages": [{"role": "user", "content": "hi"}],
        })

        self.assertEqual(status, 503)
        parsed = json.loads(data)
        message = parsed["error"]["message"]
        self.assertIn("llama-resume.cmd", message)
        self.assertIn("LOCAL_AGENT_BACKEND=ollama", message)

    def test_router_health_endpoint_is_local_not_proxied(self):
        primary = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
        ))
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        self.assertEqual(resp.status, 200)
        self.assertEqual(json.loads(data), {"status": "ok"})
        self.assertEqual(len(primary.received), 0, "/health must not be proxied upstream")


class TestStreaming(RouterTestCase):
    def test_sse_arrives_incrementally_and_unmodified(self):
        primary = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
        ))

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        body = json.dumps({
            "model": "qwen3.6-coder",
            "max_tokens": 50,
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        }).encode()
        conn.request("POST", "/v1/messages", body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertIn("text/event-stream", resp.getheader("Content-Type", ""))

        t0 = time.monotonic()
        chunks = []
        read_times = []
        while True:
            # read1(), not read(): see the matching comment in
            # claude-local-router's _stream_response. read(n) would block
            # trying to fill n bytes across multiple upstream flushes and
            # make this test pass even if the router buffered everything.
            piece = resp.read1(65536)
            if not piece:
                break
            chunks.append(piece)
            read_times.append(time.monotonic() - t0)
        conn.close()

        received = b"".join(chunks)
        expected = b"".join(FakeUpstreamHandler.SSE_EVENTS)
        self.assertEqual(received, expected, "SSE payload must pass through byte-for-byte")

        # "no buffering of the whole response": the first byte must show up
        # well before all three upstream chunks (each 0.15s apart) could
        # have been collected -- a buffer-then-flush proxy would delay the
        # first read by roughly 3 * SSE_CHUNK_DELAY_S instead.
        self.assertGreaterEqual(len(read_times), 2, "expected more than one read, i.e. incremental delivery")
        self.assertLess(read_times[0], FakeUpstreamHandler.SSE_CHUNK_DELAY_S * 2)
        self.assertGreaterEqual(read_times[-1], FakeUpstreamHandler.SSE_CHUNK_DELAY_S * 2)


class TestEffortThinking(RouterTestCase):
    """Claude Code 2.1.235 sends thinking:{type:adaptive,...} and
    output_config:{effort:...} on every /v1/messages request. llama-server
    doesn't understand "adaptive" and has no code path for output_config,
    so the router maps effort to an explicit thinking budget on the
    primary route only. See docs/thinking.md and docs/router.md."""

    ADAPTIVE_THINKING = {"type": "adaptive", "display": "omitted"}

    def _send(self, port, path, effort=None, model="qwen3.6-coder", extra=None):
        payload = {
            "model": model,
            "max_tokens": 100,
            "thinking": dict(self.ADAPTIVE_THINKING),
            "messages": [{"role": "user", "content": "hi"}],
        }
        if effort is not None:
            payload["output_config"] = {"effort": effort}
        if extra:
            payload.update(extra)
        return self.post(port, path, payload)

    def test_low_effort_leaves_body_unchanged(self):
        primary = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
        ))
        self._send(port, "/v1/messages", effort="low")
        sent = primary.received[0]["body"]
        self.assertEqual(sent["thinking"], self.ADAPTIVE_THINKING)
        self.assertNotIn("chat_template_kwargs", sent)

    def test_absent_effort_leaves_body_unchanged(self):
        primary = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
        ))
        self._send(port, "/v1/messages", effort=None)
        sent = primary.received[0]["body"]
        self.assertEqual(sent["thinking"], self.ADAPTIVE_THINKING)
        self.assertNotIn("chat_template_kwargs", sent)

    def test_medium_effort_injects_default_budget(self):
        primary = self.spawn_fake()
        _mod, _server, port, log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
        ))
        self._send(port, "/v1/messages", effort="medium")
        sent = primary.received[0]["body"]
        self.assertEqual(sent["thinking"], {"type": "enabled", "budget_tokens": 2048})
        self.assertEqual(sent["chat_template_kwargs"], {"enable_thinking": True})
        self.assertIn("effort=medium", log.text())
        self.assertIn("thinking_budget=2048", log.text())

    def test_high_effort_injects_default_budget(self):
        primary = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
        ))
        self._send(port, "/v1/messages", effort="high")
        sent = primary.received[0]["body"]
        self.assertEqual(sent["thinking"], {"type": "enabled", "budget_tokens": 6144})
        self.assertEqual(sent["chat_template_kwargs"], {"enable_thinking": True})

    def test_max_effort_injects_default_budget(self):
        primary = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
        ))
        self._send(port, "/v1/messages", effort="max")
        sent = primary.received[0]["body"]
        self.assertEqual(sent["thinking"], {"type": "enabled", "budget_tokens": 12288})
        self.assertEqual(sent["chat_template_kwargs"], {"enable_thinking": True})

    def test_budget_env_overrides(self):
        primary = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
            ROUTER_THINKING_MEDIUM="111",
            ROUTER_THINKING_HIGH="222",
            ROUTER_THINKING_MAX="333",
        ))
        self._send(port, "/v1/messages", effort="max")
        sent = primary.received[0]["body"]
        self.assertEqual(sent["thinking"]["budget_tokens"], 333)

    def test_existing_chat_template_kwargs_merged_not_replaced(self):
        primary = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
        ))
        self._send(port, "/v1/messages", effort="high", extra={
            "chat_template_kwargs": {"some_other_kwarg": "keep-me"},
        })
        sent = primary.received[0]["body"]
        self.assertEqual(sent["chat_template_kwargs"], {
            "some_other_kwarg": "keep-me",
            "enable_thinking": True,
        })

    def test_router_effort_thinking_disabled_env_leaves_body_unchanged(self):
        primary = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
            ROUTER_EFFORT_THINKING="0",
        ))
        self._send(port, "/v1/messages", effort="max")
        sent = primary.received[0]["body"]
        self.assertEqual(sent["thinking"], self.ADAPTIVE_THINKING)
        self.assertNotIn("chat_template_kwargs", sent)

    def test_small_route_never_gets_effort_injection(self):
        small = self.spawn_fake()
        primary = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_SMALL_UPSTREAM=f"http://127.0.0.1:{small.server_address[1]}",
            ROUTER_PRIMARY=f"http://127.0.0.1:{primary.server_address[1]}",
        ))
        self._send(port, "/v1/messages", effort="max", model="local-small")
        sent = small.received[0]["body"]
        # small route still gets its own unconditional thinking:disabled,
        # never the effort-based enabled/budget mapping
        self.assertEqual(sent["thinking"], {"type": "disabled"})

    def test_fallback_route_never_gets_effort_injection(self):
        dead_port = free_port()
        fallback = self.spawn_fake()
        _mod, _server, port, _log = self.spawn_router(base_env(
            ROUTER_PRIMARY=f"http://127.0.0.1:{dead_port}",
            ROUTER_FALLBACK=f"http://127.0.0.1:{fallback.server_address[1]}",
        ))
        self._send(port, "/v1/messages", effort="max")
        sent = fallback.received[0]["body"]
        self.assertEqual(sent["thinking"], self.ADAPTIVE_THINKING)
        self.assertNotIn("chat_template_kwargs", sent)


if __name__ == "__main__":
    unittest.main()
