"""Shared helpers for night shift jobs. Standard library only."""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

urlopen = urllib.request.urlopen
sleep = time.sleep

DEFAULT_TIMEOUT = 600


def log(*parts):
    print(*parts, file=sys.stderr, flush=True)


def http_json(url, body=None, headers=None, timeout=DEFAULT_TIMEOUT, retries=2, backoff=2.0):
    """GET (no body) or POST (JSON body) and return parsed JSON.

    Retries on network errors, timeouts, 429 and 5xx. Other 4xx raise at once.
    """
    data = None
    hdrs = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url, data=data, headers=hdrs, method="POST" if data is not None else "GET"
            )
            with urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            return json.loads(raw.decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                raise
            last = e
        except (urllib.error.URLError, OSError, ValueError) as e:
            last = e
        if attempt < retries:
            sleep(backoff * (2 ** attempt))
    raise RuntimeError("request failed after %d attempts: %s: %s" % (retries + 1, url, last))


def http_get_json(url, headers=None, timeout=60, retries=2):
    return http_json(url, None, headers=headers, timeout=timeout, retries=retries)


_THINK = re.compile(r"<think>.*?</think>", re.S)


def strip_think(text):
    """Drop reasoning blocks some servers put in the reply."""
    text = text or ""
    text = _THINK.sub("", text)
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    if "<think>" in text:
        text = text.split("<think>", 1)[0]
    return text.strip()


def chat(messages, temperature=0.2, max_tokens=800, timeout=DEFAULT_TIMEOUT):
    """One chat completion against the local server. Returns the reply text."""
    base = os.environ["NS_LLM_BASE"].rstrip("/")
    body = {
        "model": os.environ.get("NS_MODEL", ""),
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    resp = http_json(base + "/v1/chat/completions", body, timeout=timeout, retries=1)
    try:
        content = resp["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError("unexpected response shape from the server")
    return strip_think(content or "")


_FENCE = re.compile(r"```[A-Za-z0-9_+-]*")


def extract_json(text, kind=None):
    """First JSON array/object found in text, or None.

    Tolerates code fences and prose around the JSON. kind: "array", "object" or None.
    """
    text = _FENCE.sub(" ", strip_think(text))
    dec = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch not in "[{":
            continue
        if kind == "array" and ch != "[":
            continue
        if kind == "object" and ch != "{":
            continue
        try:
            obj, _ = dec.raw_decode(text, i)
            return obj
        except ValueError:
            continue
    return None


def extract_objects(text):
    """Every JSON object that parses, skipping broken ones. Salvages cut-off arrays."""
    text = _FENCE.sub(" ", strip_think(text))
    dec = json.JSONDecoder()
    found = []
    i = 0
    while i < len(text):
        if text[i] == "{":
            try:
                obj, end = dec.raw_decode(text, i)
                found.append(obj)
                i = end
                continue
            except ValueError:
                pass
        i += 1
    return found


def extract_items(text, key):
    """List of dicts that carry `key`, from an array, a wrapper object, or loose objects."""

    def good(lst):
        return [x for x in lst if isinstance(x, dict) and key in x]

    obj = extract_json(text, "array")
    if isinstance(obj, list):
        items = good(obj)
        if items:
            return items
    obj = extract_json(text, "object")
    if isinstance(obj, dict):
        for v in obj.values():
            if isinstance(v, list):
                items = good(v)
                if items:
                    return items
    return good(extract_objects(text))


def soft_deadline(job_dir, fraction=0.9, default_min=60):
    """Monotonic time after which a job should stop starting new work."""
    try:
        with open(os.path.join(job_dir, "timeout_min")) as f:
            mins = float(f.read().strip())
    except (OSError, ValueError):
        mins = default_min
    return time.monotonic() + mins * 60 * fraction


def write_summary(out_dir, lines):
    with open(os.path.join(out_dir, "summary.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines[:3]).strip() + "\n")
