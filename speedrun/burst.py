"""Peak aggregate tok/s: synchronized bursts of exactly 9 long-output requests until one reaches the target.

Headline metric (burst window):
    burst completion tokens / (last token of the burst - first ACCEPTED send of the burst)
It excludes client waiting and queue-429 retries before acceptance; it includes server queue_time, prompt time
and TTFT after acceptance. Also recorded per burst:
    decode-window aggregate = tokens / union of [t_end - completion_time, t_end]   (excludes all waiting)
    wall aggregate          = tokens / (barrier release -> last token)             (includes all waiting)
Never more than 9 requests at once: 9 threads, one request each per burst.
"""
from __future__ import annotations

import http.client
import json
import os
import random
import statistics
import threading
import time
from dataclasses import asdict, dataclass
from typing import List, Optional

from .client import CHAT_PATH, MODELS_PATH, Connection, TokenGovernor, is_queue_full, iter_lines, read_sse, reset_seconds
from .config import ApiConfig, MAX_INFLIGHT, TRIAL_TOKENS_PER_MIN
from .log import log
from .metrics import peak_overlap, union_len

WHO = ["dads", "moms", "teens", "coworkers", "grandparents", "kids", "teachers", "neighbors", "best friends"]
SYS = "You write compact JSON lines. Answer immediately with the lines only. Do not deliberate, plan, or explain."


@dataclass
class BurstConfig:
    out: str = "out/burst"
    target: float = 1900           # stop once a burst reaches this many tok/s
    max_bursts: int = 25
    max_minutes: float = 15
    max_tokens: int = 1400         # long outputs amortize queue/TTFT stagger
    items: int = 55                # gift ideas asked for per request (enough to hit max_tokens)
    tpm: int = TRIAL_TOKENS_PER_MIN
    reserve: int = 13500           # token-window room required before each burst
    retry_lo: float = 0.05         # queue-429 retry delay range, seconds
    retry_hi: float = 0.2
    size: int = MAX_INFLIGHT


def user_prompt(i: int, n_items: int) -> str:
    return (f"List {n_items} different Christmas gift ideas for {WHO[i % len(WHO)]} under $40. "
            "One JSON object per line, no other text: {\"name\":\"...\",\"category\":\"...\",\"est_price\":12.99,"
            "\"why\":\"under 10 words\"}")


class BurstWorker:
    """One thread's keep-alive connection; sends one request per burst and retries until accepted."""
    MAX_ERRORS = 5

    def __init__(self, i: int, api: ApiConfig):
        self.i, self.conn = i, Connection(api, timeout=120)

    def warm(self) -> None:
        """Authenticated GET so the burst's POST skips the TLS handshake."""
        try:
            self.conn.request("GET", MODELS_PATH).read()
        except (http.client.HTTPException, OSError):
            self.conn.close()

    def run(self, body: dict, barrier: threading.Barrier, cfg: BurstConfig) -> dict:
        payload = json.dumps(body).encode()
        queue_retries = rate_retries = errors = 0
        barrier.wait()
        t_release = time.time()
        while True:
            t_send = time.time()
            try:
                r = self.conn.request("POST", CHAT_PATH, body=payload, stream=True)
            except (http.client.HTTPException, OSError):
                errors += 1
                if errors > self.MAX_ERRORS:
                    return {"error": "connection"}
                continue
            if r.status != 200:
                msg = r.read().decode("utf-8", "replace")[:300]
                if is_queue_full(r.status, msg):
                    queue_retries += 1
                    time.sleep(random.uniform(cfg.retry_lo, cfg.retry_hi))
                elif r.status == 429:
                    rate_retries += 1
                    time.sleep(min(60, reset_seconds(r.headers)) + random.random())
                else:
                    errors += 1
                    if errors > self.MAX_ERRORS:
                        return {"error": f"HTTP {r.status}: {msg}"}
                    time.sleep(1)
                continue
            try:
                res = read_sse(iter_lines(r))
                r.read()
            except Exception as e:
                self.conn.close()
                return {"error": repr(e)[:200]}
            t_end, u, ti = time.time(), res["usage"], res["time_info"]
            ct = u.get("completion_tokens") or 0
            first, last = res["t_first"], res["t_last"]
            return {"thread": self.i, "t_release": t_release, "t_send": t_send, "t_first": first, "t_last": last,
                    "t_end": t_end, "prompt_tokens": u.get("prompt_tokens") or 0, "completion_tokens": ct,
                    "cached_tokens": (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
                    "reasoning_tokens": (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
                    "queue_time": ti.get("queue_time"), "prompt_time": ti.get("prompt_time"),
                    "completion_time": ti.get("completion_time"),
                    "server_tps": ct / ti["completion_time"] if ti.get("completion_time") else None,
                    "client_tps": ct / (last - first) if first and last and last > first else None,
                    "queue_retries": queue_retries, "rate_retries": rate_retries, "finish": res["finish"]}


def burst_metrics(k: int, rows: List[Optional[dict]]) -> dict:
    ok = [r for r in rows if r and "error" not in r and r["completion_time"]]
    if not ok:
        return {"burst": k, "ok": 0, "errors": [r.get("error") if r else None for r in rows],
                "completion_tokens": 0, "billed_tokens": 0, "agg_tps_s0_window": 0.0,
                "agg_tps_decode_union": 0.0, "agg_tps_wall": 0.0, "peak_decoding": 0,
                "queue_retries": 0, "rate_retries": 0, "accepted_send_spread_s": None, "s0_window_s": None}
    tok = sum(r["completion_tokens"] for r in ok)
    t_rel = min(r["t_release"] for r in ok)
    window = max(r["t_end"] for r in ok) - min(r["t_send"] for r in ok)
    dec = [(r["t_end"] - r["completion_time"], r["t_end"]) for r in ok]
    dec_u = union_len(dec)
    wall = max(r["t_end"] for r in ok) - t_rel
    sends = sorted(r["t_send"] - t_rel for r in ok)
    st = [r["server_tps"] for r in ok if r["server_tps"]]
    return {"burst": k, "ok": len(ok), "errors": [r.get("error") if r else None for r in rows if not r or "error" in r],
            "completion_tokens": tok, "prompt_tokens": sum(r["prompt_tokens"] for r in ok),
            "reasoning_tokens": sum(r["reasoning_tokens"] for r in ok),
            "billed_tokens": sum(r["prompt_tokens"] - r["cached_tokens"] + r["completion_tokens"] for r in ok),
            "agg_tps_s0_window": round(tok / window, 1), "s0_window_s": round(window, 3),
            "agg_tps_decode_union": round(tok / dec_u, 1) if dec_u else None, "decode_union_s": round(dec_u, 3),
            "agg_tps_wall": round(tok / wall, 1), "wall_incl_queue_s": round(wall, 3),
            "peak_decoding": peak_overlap(dec), "peak_in_service": peak_overlap([(r["t_send"], r["t_end"]) for r in ok]),
            "decode_overlap": round(sum(r["completion_time"] for r in ok) / dec_u, 2) if dec_u else None,
            "accepted_send_spread_s": round(sends[-1] - sends[0], 3),
            "server_tps_mean": round(statistics.mean(st), 1) if st else None,
            "server_tps_min": round(min(st), 1) if st else None, "server_tps_max": round(max(st), 1) if st else None,
            "server_queue_time_max": round(max(r["queue_time"] or 0 for r in ok), 3),
            "queue_retries": sum(r["queue_retries"] for r in ok), "rate_retries": sum(r["rate_retries"] for r in ok),
            "finish": [r["finish"] for r in ok]}


class BurstBenchmark:
    def __init__(self, cfg: BurstConfig, api: ApiConfig):
        self.cfg, self.api = cfg, api
        self.workers = [BurstWorker(i, api) for i in range(cfg.size)]
        self.governor = TokenGovernor(cfg.tpm)               # keeps every burst inside the per-minute token window

    def _bodies(self) -> List[dict]:
        return [{"model": self.api.model, "stream": True, "stream_options": {"include_usage": True},
                 "max_completion_tokens": self.cfg.max_tokens, "reasoning_effort": "low",
                 "messages": [{"role": "system", "content": SYS},
                              {"role": "user", "content": user_prompt(i, self.cfg.items)}]}
                for i in range(self.cfg.size)]

    def _parallel(self, fn, args_list):
        threads = [threading.Thread(target=fn, args=a) for a in args_list]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def burst(self, k: int):
        """Warm every connection, release all requests at once, return (metrics, request rows)."""
        self._parallel(lambda w: w.warm(), [(w,) for w in self.workers])
        barrier, rows = threading.Barrier(self.cfg.size), [None] * self.cfg.size

        def go(i, body):
            rows[i] = self.workers[i].run(body, barrier, self.cfg)
        self._parallel(go, list(enumerate(self._bodies())))
        for r in rows:
            if r:
                r["burst"] = k
        return burst_metrics(k, rows), rows

    def run(self) -> dict:
        cfg = self.cfg
        os.makedirs(cfg.out, exist_ok=True)
        t_start, bursts, hit = time.time(), [], False
        with open(os.path.join(cfg.out, "bursts.jsonl"), "a") as bf, open(os.path.join(cfg.out, "requests.jsonl"), "a") as rf:
            for k in range(1, cfg.max_bursts + 1):
                if time.time() - t_start > cfg.max_minutes * 60:
                    log("time limit reached")
                    break
                entry = self.governor.reserve(cfg.reserve)
                m, rows = self.burst(k)
                self.governor.settle(entry, m["billed_tokens"])
                rf.writelines(json.dumps(r) + "\n" for r in rows if r)
                bf.write(json.dumps(m) + "\n")
                rf.flush(); bf.flush()
                bursts.append(m)
                log(f"burst {k}: {m['agg_tps_s0_window']} tok/s (window {m['s0_window_s']}s) | "
                    f"decode-union {m['agg_tps_decode_union']} | wall {m['agg_tps_wall']} | "
                    f"peak decoding {m['peak_decoding']}/{cfg.size} | tokens {m['completion_tokens']} | "
                    f"send spread {m['accepted_send_spread_s']}s | q429 {m['queue_retries']}")
                if m["agg_tps_s0_window"] >= cfg.target:
                    hit = True
                    log(f"TARGET HIT in burst {k}")
                    break
        summary = self._summary(bursts, hit, time.time() - t_start)
        with open(os.path.join(cfg.out, "summary.json"), "w") as f:
            json.dump({"config": asdict(cfg), "summary": summary, "bursts": bursts}, f, indent=2)
        log("SUMMARY " + json.dumps(summary))
        return summary

    def _summary(self, bursts: List[dict], hit: bool, wall: float) -> dict:
        if not bursts:
            return {"bursts": 0, "target": self.cfg.target, "target_hit": False}
        best = max(bursts, key=lambda m: m["agg_tps_s0_window"])
        med = lambda key: round(statistics.median(m[key] or 0 for m in bursts), 1)
        tok = sum(m["completion_tokens"] for m in bursts)
        return {"bursts": len(bursts), "target": self.cfg.target, "target_hit": hit,
                "best_burst": best["burst"], "best_agg_tps_s0_window": best["agg_tps_s0_window"],
                "best_peak_decoding": best["peak_decoding"], "best_agg_tps_decode_union": best["agg_tps_decode_union"],
                "best_agg_tps_wall": best["agg_tps_wall"],
                "median_agg_tps_s0_window": med("agg_tps_s0_window"),
                "median_agg_tps_decode_union": med("agg_tps_decode_union"),
                "median_agg_tps_wall": med("agg_tps_wall"),
                "median_peak_decoding": statistics.median(m["peak_decoding"] for m in bursts),
                "loop_wall_s": round(wall, 1), "completion_tokens_total": tok,
                "loop_agg_tps_over_loop_wall": round(tok / wall, 1) if wall else None,
                "queue_retries_total": sum(m["queue_retries"] for m in bursts),
                "rate_retries_total": sum(m["rate_retries"] for m in bursts)}
