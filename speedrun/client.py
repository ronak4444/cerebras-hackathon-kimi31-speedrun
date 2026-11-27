"""Streaming Cerebras Inference client (OpenAI-compatible) built for many concurrent requests on a rate-limited key.

Why it looks like this:
  * Cerebras keeps its layer pipeline full with *different* requests, so N concurrent requests each keep about
    single-request decode speed (~450-550 tok/s). The client-side lever is aggregate throughput.
  * The trial tier allows 50k tokens/min (prompt + completion; cached prompt tokens are free) and 1,000 requests/min.
    `TokenGovernor` and `RateGate` keep the client inside both.
  * `429 queue_exceeded` means the shared queue is full, not that the account quota is used up: retry fast, keep concurrency.
    Any other 429 means the account quota is used up: wait for the reset the headers announce.
  * One keep-alive HTTPS connection per thread (`Connection`) saves a TLS handshake per request and retry.
"""
from __future__ import annotations

import http.client
import json
import random
import re
import threading
import time
from typing import Iterable, Optional

from .config import ApiConfig, TRIAL_TOKENS_PER_MIN

CHAT_PATH = "/v1/chat/completions"
MODELS_PATH = "/v1/models"
MAX_ERRORS = 6
TRANSIENT = (TimeoutError, ConnectionError, RuntimeError, http.client.HTTPException, OSError)


class HTTPStatusError(Exception):
    def __init__(self, status: int, body: str, headers):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status, self.body, self.headers = status, body[:300], headers


# ---------------------------------------------------------------- limits
class TokenGovernor:
    """Sliding 60 s token ledger: `reserve` an estimate (blocks until it fits), then `settle` it to actual usage."""

    def __init__(self, tpm: int):
        self.tpm, self.ledger, self.cv = tpm, [], threading.Condition()

    def reserve(self, est: int) -> list:
        with self.cv:
            while True:
                now = time.time()
                self.ledger = [e for e in self.ledger if now - e[0] < 60]
                if sum(e[1] for e in self.ledger) + est <= self.tpm or not self.ledger:
                    entry = [now, est]
                    self.ledger.append(entry)
                    return entry
                self.cv.wait(timeout=max(0.05, 60 - (now - self.ledger[0][0]) + 0.05))

    def settle(self, entry: list, actual: int) -> None:
        with self.cv:
            entry[1] = actual
            self.cv.notify_all()


class RateGate:
    """Spaces request attempts (retries included) evenly: at most `per_sec` per second."""

    def __init__(self, per_sec: float):
        self.interval, self.next, self.lock = 1.0 / per_sec, 0.0, threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next)
            self.next = t + self.interval
        if t > now:
            time.sleep(t - now)


# ---------------------------------------------------------------- transport
class Connection:
    """One keep-alive HTTPS connection to the API; reconnects once if the server closed it while idle."""

    def __init__(self, api: ApiConfig, timeout: float = 600):
        self.api, self.timeout, self._conn = api, timeout, None

    def headers(self, stream: bool) -> dict:
        h = {"Authorization": f"Bearer {self.api.key}", "Content-Type": "application/json",
             "User-Agent": self.api.user_agent, "Connection": "keep-alive"}
        if stream:
            h["Accept"] = "text/event-stream"
        return h

    def request(self, method: str, path: str, body: Optional[bytes] = None, stream: bool = False):
        for attempt in range(2):
            if self._conn is None:
                self._conn = http.client.HTTPSConnection(self.api.host, timeout=self.timeout)
            try:
                self._conn.request(method, path, body=body, headers=self.headers(stream))
                return self._conn.getresponse()
            except (http.client.HTTPException, OSError):
                self.close()
                if attempt:
                    raise

    def close(self) -> None:
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass
        self._conn = None


def iter_lines(resp) -> Iterable[bytes]:
    while True:
        raw = resp.readline()
        if not raw:
            return
        yield raw


def read_sse(lines: Iterable[bytes]) -> dict:
    """Parse an OpenAI-style SSE stream. Returns text, usage, time_info, finish and the times of the first and
    last streamed token (content or reasoning)."""
    first = last = None
    out, usage, ti, finish = [], None, None, None
    for raw in lines:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        ev = json.loads(data)
        if ev.get("error"):
            raise RuntimeError(json.dumps(ev["error"])[:300])
        usage = ev.get("usage") or usage
        ti = ev.get("time_info") or ti
        for ch in ev.get("choices") or []:
            d = ch.get("delta") or {}
            if d.get("content") or d.get("reasoning"):
                last = time.time()
                first = first or last
                if d.get("content"):
                    out.append(d["content"])
            finish = ch.get("finish_reason") or finish
    return {"text": "".join(out), "usage": usage or {}, "time_info": ti or {}, "finish": finish,
            "t_first": first, "t_last": last}


def reset_seconds(headers, default: float = 5.0) -> float:
    """Longest reset hint among the rate-limit headers, in seconds."""
    best = None
    for h in ("retry-after", "x-ratelimit-reset-tokens-minute", "x-ratelimit-reset-requests-minute"):
        try:
            best = max(best or 0, float(re.sub(r"[^0-9.]", "", headers.get(h))))
        except (TypeError, ValueError):
            pass
    return best or default


def is_queue_full(status: int, body) -> bool:
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
    return status == 429 and "queue" in text


def parse_json(s: str):
    """JSON from a model reply: tolerates code fences and text around one object. None if unparseable."""
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", (s or "").strip())
    try:
        return json.loads(s)
    except ValueError:
        m = re.search(r"\{.*\}", s, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except ValueError:
                return None
    return None


# ---------------------------------------------------------------- client
class CerebrasClient:
    """Thread-safe streamed chat completions with concurrency cap, token meter, attempt gate and retries.
    Every finished request is recorded as an event dict in `events` (and appended to `timeline_path`)."""

    def __init__(self, api: ApiConfig, max_inflight: int = 9, tpm: int = TRIAL_TOKENS_PER_MIN,
                 attempts_per_sec: float = 12, reasoning_effort: Optional[str] = "low", queue_delay: float = 1.0,
                 rate_limit_retries: int = 6, timeline_path: Optional[str] = None):
        self.api = api
        self.sem = threading.BoundedSemaphore(max_inflight)
        self.governor = TokenGovernor(tpm)
        self.gate = RateGate(attempts_per_sec)
        self.reasoning_effort, self.queue_delay, self.rate_limit_retries = reasoning_effort, queue_delay, rate_limit_retries
        self.attempts = {"sent": 0, "ok": 0, "queue_429": 0, "rate_429": 0, "other_err": 0}
        self.events, self.lock = [], threading.Lock()
        self._local = threading.local()
        self._timeline = open(timeline_path, "a") if timeline_path else None

    def close(self) -> None:
        if self._timeline:
            self._timeline.close()
            self._timeline = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _count(self, key: str) -> None:
        with self.lock:
            self.attempts[key] += 1

    def _conn(self) -> Connection:
        """This thread's keep-alive connection."""
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._local.conn = Connection(self.api)
        return c

    def _warm_chat_body(self) -> bytes:
        return json.dumps({"model": self.api.model, "max_completion_tokens": 16, "reasoning_effort": "low",
                           "messages": [{"role": "system", "content": "Reply OK."}, {"role": "user", "content": "OK?"}]}).encode()

    def warm(self, mode: str = "get", max_s: float = 20.0) -> dict:
        """Open this thread's connection before real work.
        get  = GET /v1/models: TLS + auth only, no tokens, never queued (recommended).
        chat = tiny chat completion: also passes the model queue, but can wait up to `max_s` when it is busy.
        Returns {"latency", "queue_retries", "billed"}."""
        t0, retries, billed = time.time(), 0, 0
        while time.time() - t0 < max_s:
            c = self._conn()
            try:
                if mode == "get":
                    r = c.request("GET", MODELS_PATH)
                else:
                    r = c.request("POST", CHAT_PATH, body=self._warm_chat_body())
                raw = r.read()
            except (http.client.HTTPException, OSError):
                c.close()
                continue
            if r.status == 200:
                if mode == "chat":
                    u = json.loads(raw).get("usage") or {}
                    billed = (u.get("prompt_tokens") or 0) + (u.get("completion_tokens") or 0)
                break
            retries += 1
            time.sleep(random.uniform(0.05, 0.2) if b"queue" in raw else 1)
        return {"latency": time.time() - t0, "queue_retries": retries, "billed": billed}

    def _stream(self, body: dict) -> dict:
        conn = self._conn()
        t_send = time.time()
        r = conn.request("POST", CHAT_PATH, body=json.dumps(body).encode(), stream=True)
        if r.status != 200:
            raise HTTPStatusError(r.status, r.read().decode("utf-8", "replace"), r.headers)
        t_accept = time.time()
        try:
            res = read_sse(iter_lines(r))
            r.read()                                         # drain the chunked trailer so the connection is reusable
        except Exception:
            conn.close()
            raise
        return {**res, "t_send": t_send, "t_accept": t_accept, "t_end": time.time()}

    def _retry_delay(self, e: HTTPStatusError, counts: dict) -> float:
        """Seconds to wait before retrying, or raise when the error is not retryable."""
        if is_queue_full(e.status, e.body):
            counts["queue"] += 1
            self._count("queue_429")
            return self.queue_delay * (0.5 + random.random())
        if e.status == 429 and counts["rate"] < self.rate_limit_retries:
            counts["rate"] += 1
            self._count("rate_429")
            return min(60, reset_seconds(e.headers)) + random.random() * 3
        self._count("other_err")
        counts["err"] += 1
        if counts["err"] > MAX_ERRORS or e.status not in (429, 500, 502, 503, 504):
            raise RuntimeError(str(e))
        return min(30, 2 ** counts["err"]) * (0.5 + random.random())

    def _attempt(self, body: dict, est: int, counts: dict):
        """One gated, metered attempt. Returns (result, ledger entry), or (None, None) after sleeping for a retry."""
        entry = self.governor.reserve(est)
        self.gate.wait()
        self._count("sent")
        try:
            return self._stream(body), entry
        except HTTPStatusError as e:
            self.governor.settle(entry, 0)
            time.sleep(self._retry_delay(e, counts))
        except TRANSIENT:
            self.governor.settle(entry, 0)
            counts["err"] += 1
            if counts["err"] > MAX_ERRORS:
                raise
            time.sleep(min(30, 2 ** counts["err"]))
        return None, None

    def chat(self, messages: list, max_tokens: int = 1500, tag: Optional[str] = None,
             est_output: int = 700, extra: Optional[dict] = None):
        """Streamed chat completion with metering and retries. Returns (text, event)."""
        body = {"model": self.api.model, "messages": messages, "stream": True,
                "stream_options": {"include_usage": True}, "max_completion_tokens": max_tokens}
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        body.update(extra or {})
        est = sum(len(m["content"]) for m in messages) // 3 + est_output
        t_submit, counts = time.time(), {"queue": 0, "rate": 0, "err": 0}
        with self.sem:
            res = entry = None
            while res is None:
                res, entry = self._attempt(body, est, counts)
            u = res["usage"]
            pt, ct = u.get("prompt_tokens") or 0, u.get("completion_tokens") or 0
            cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
            self.governor.settle(entry, (pt - cached + ct) or est)      # cached prompt tokens are not charged
            self._count("ok")
        return res["text"], self._record(res, tag, t_submit, pt, ct, cached, counts)

    def _record(self, res, tag, t_submit, pt, ct, cached, counts) -> dict:
        ti, u = res["time_info"], res["usage"]
        first, last = res["t_first"], res["t_last"]
        ev = {"tag": tag, "t_submit": t_submit, "t_send": res["t_send"], "t_first": first,
              "t_end": res["t_end"], "prompt_tokens": pt, "completion_tokens": ct, "cached_tokens": cached,
              "reasoning_tokens": (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
              "server_tps": ct / ti["completion_time"] if ti.get("completion_time") else None,
              "client_tps": ct / (last - first) if first and last and last > first else None,
              "ttft": (first - res["t_send"]) if first else None,
              "queue_time": ti.get("queue_time"), "prompt_time": ti.get("prompt_time"),
              "completion_time": ti.get("completion_time"), "queue_retries": counts["queue"],
              "rate_retries": counts["rate"], "finish": res["finish"]}
        with self.lock:
            self.events.append(ev)
            if self._timeline:
                self._timeline.write(json.dumps(ev) + "\n")
                self._timeline.flush()
        return ev
