"""Offline doubles: a fake Cerebras endpoint (SSE streaming, usage, time_info, 429s) installed in place of
http.client.HTTPSConnection, a canned Shopify catalog, and synthetic shop pages. No network, no tokens."""
import http.client
import json
import os
import random
import re
import threading
import time

from speedrun.catalog import ITEMS
from speedrun.config import ApiConfig
from speedrun.pages import Page, save_manifest

API = ApiConfig(key="offline-test")
LINK = re.compile(r"\[([^\]]{3,300})\]\(([^)\s]+)\)")
PRICE = re.compile(r"(?:US\$|\$|USD\s?)\s?(\d{1,4}(?:[.,]\d{2})?)")


def fake_extract(text):
    """Stand-in for the model's map step: each link with a price in its anchor or the next 200 chars."""
    rows = []
    for m in LINK.finditer(text):
        tail = text[m.end():m.end() + 200].split("[")[0]
        pm = PRICE.search(m.group(1)) or PRICE.search(tail)
        if pm:
            rows.append([m.group(2), m.group(1)[:100], float(pm.group(1).replace(",", ".")), "USD"])
    return rows[:8]


class FakeServer:
    def __init__(self):
        self.reset()

    def reset(self, queue_429=0, rate_429=0, decode_s=(0.01, 0.03), seed=7):
        self.lock = threading.Lock()
        self.rng = random.Random(seed)
        self.queue_429, self.rate_429, self.decode_s = queue_429, rate_429, decode_s
        self.requests = []

    def content(self, body):
        system, user = body["messages"][0]["content"], body["messages"][-1]["content"]
        if "Extract products" in system:
            rows = fake_extract(user)
            if rows:                                         # junk rows the candidate filter must drop
                rows += [[rows[0][0] + "-eur", "EUR item", 9.0, "EUR"], [rows[0][0] + "-big", "Over budget", 999.0, "USD"]]
            return json.dumps({"r": rows})
        if "Pick" in system:
            ids = [json.loads(l)[0] for l in user.splitlines()[1:] if l.startswith("[")]
            return json.dumps({"top": [[ids[0], "first valid candidate"]]} if ids else {"top": []})
        return "\n".join(json.dumps({"name": f"idea {i}"}) for i in range(20))


SERVER = FakeServer()


class FakeResponse:
    def __init__(self, status, payload=b"", lines=None, headers=None, per_line=0.0):
        self.status, self.reason = status, "OK" if status == 200 else "ERR"
        self.headers = headers or {}
        self._payload, self._lines, self._per_line = payload, list(lines or []), per_line

    def getheader(self, k, d=None):
        return self.headers.get(k, d)

    def read(self, *a):
        p, self._payload = self._payload, b""
        return p

    def readline(self):
        if self._lines:
            time.sleep(self._per_line)
            return self._lines.pop(0)
        return b""


class FakeHTTPSConnection:
    def __init__(self, host, timeout=None, **kw):
        self._req = None

    def request(self, method, path, body=None, headers=None):
        self._req = (method, path, json.loads(body) if body else None)

    def close(self):
        pass

    def getresponse(self):
        method, path, body = self._req
        with SERVER.lock:
            SERVER.requests.append((method, path))
            if method == "GET":
                return FakeResponse(200, b'{"data":[]}')
            if SERVER.queue_429:
                SERVER.queue_429 -= 1
                return FakeResponse(429, b'{"message":"queue_exceeded: too many requests in queue"}')
            if SERVER.rate_429:
                SERVER.rate_429 -= 1
                return FakeResponse(429, b'{"message":"tokens per minute exceeded"}', headers={"retry-after": "0.01"})
            dec = SERVER.rng.uniform(*SERVER.decode_s)
        content = SERVER.content(body)
        pt, ct = len(json.dumps(body["messages"])) // 4, len(content) // 4 + 20
        usage = {"prompt_tokens": pt, "completion_tokens": ct, "prompt_tokens_details": {"cached_tokens": 0},
                 "completion_tokens_details": {"reasoning_tokens": 20}}
        ti = {"queue_time": 0.001, "prompt_time": 0.001, "completion_time": dec}
        if not body.get("stream"):
            return FakeResponse(200, json.dumps({"choices": [{"message": {"content": content}}], "usage": usage}).encode())
        ev = lambda d: b"data: " + json.dumps(d).encode() + b"\n"
        lines = [ev({"choices": [{"delta": {"reasoning": "thinking"}}]})]
        lines += [ev({"choices": [{"delta": {"content": content[i:i + 40]}}]}) for i in range(0, len(content), 40)]
        lines += [ev({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": usage, "time_info": ti}), b"data: [DONE]\n"]
        return FakeResponse(200, lines=lines, per_line=dec / len(lines))


class FakeShopify:
    """Sweater and stocking get 7 in-budget products each, so they are decided without map calls."""
    SHOP = {"sweater": [("Classic Ugly Christmas Sweater", 24.99 + i) for i in range(7)],
            "stocking": [("Personalized Knit Stocking", 14.0 + i) for i in range(7)]}

    def products(self, domain, keyword):
        item = next(it.id for it in ITEMS if it.kw == keyword)
        return [{"title": f"{n} {i}", "price": str(p), "available": True, "url": f"https://{domain}/products/{item}-{i}"}
                for i, (n, p) in enumerate(self.SHOP.get(item, []))]


class patched_http:
    """Context manager: route http.client.HTTPSConnection to the fake server."""

    def __enter__(self):
        self._real = http.client.HTTPSConnection
        http.client.HTTPSConnection = FakeHTTPSConnection
        return SERVER

    def __exit__(self, *exc):
        http.client.HTTPSConnection = self._real


def write_pages(data_dir, per_item=3, products=40):
    """Synthetic shop pages for every item plus their manifest; returns the manifest path."""
    os.makedirs(os.path.join(data_dir, "pages"), exist_ok=True)
    pages = []
    for it in ITEMS:
        for i in range(per_item):
            path = os.path.join(data_dir, "pages", f"{it.id}-{i}.html")
            slug = it.kw.replace(" ", "-")
            rows = "".join(f'<li><a href="/products/{slug}-{i}-{k}">{it.kw} model {k}</a> <span>${10 + k}.99</span></li>'
                           for k in range(products))
            with open(path, "w") as f:
                f.write(f"<html><body><script>var x=1;</script><ul>{rows}</ul></body></html>")
            pages.append(Page(it.id, i, f"https://shop{i}-{it.id}.com/c", path, 1, products))
    manifest = os.path.join(data_dir, "pages.json")
    save_manifest(manifest, pages)
    return manifest
