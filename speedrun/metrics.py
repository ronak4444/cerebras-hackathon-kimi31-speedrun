"""Timeline metrics: separate Cerebras decode time from time spent waiting in the shared trial queue.

Each event carries client wall times plus the server's `time_info`. The server service window
(prompt processing + decode) is approximated as [t_end - prompt_time - completion_time, t_end],
which excludes the time a request sat in the admission queue.
"""
from __future__ import annotations

import collections
import json
import statistics
from typing import Iterable, List, Sequence, Tuple

Interval = Tuple[float, float]


def load_timeline(paths: Iterable[str]) -> List[dict]:
    """Events with server timing, each extended with `svc_start` and `dec_start`."""
    events = []
    for path in paths:
        with open(path) as f:
            for line in f:
                if not line.strip():
                    continue
                e = json.loads(line)
                if e.get("completion_time"):
                    e["dec_start"] = e["t_end"] - e["completion_time"]
                    e["svc_start"] = e["dec_start"] - (e.get("prompt_time") or 0)
                    events.append(e)
    return events


def union_len(intervals: Iterable[Interval]) -> float:
    """Total length covered by the intervals (overlaps counted once)."""
    total, cs, ce = 0.0, None, None
    for a, b in sorted(intervals):
        if cs is None or a > ce:
            if cs is not None:
                total += ce - cs
            cs, ce = a, b
        else:
            ce = max(ce, b)
    return total + (ce - cs if cs is not None else 0)


def peak_overlap(intervals: Sequence[Interval]) -> int:
    """Most intervals open at the same moment."""
    cur = peak = 0
    for _, d in sorted([(a, 1) for a, _ in intervals] + [(b, -1) for _, b in intervals]):
        cur += d
        peak = max(peak, cur)
    return peak


def concurrency_profile(events: Sequence[dict], start: str = "t_send", end: str = "t_end") -> Tuple[float, int]:
    """Time-weighted mean and peak number of requests in flight."""
    pts = sorted([(e[start], 1) for e in events] + [(e[end], -1) for e in events])
    if not pts:
        return 0.0, 0
    cur = peak = 0
    area, prev = 0.0, pts[0][0]
    for t, d in pts:
        area += cur * (t - prev)
        prev = t
        cur += d
        peak = max(peak, cur)
    span = pts[-1][0] - pts[0][0]
    return (area / span if span else 0.0), peak


def _median(xs):
    return xs[len(xs) // 2] if xs else None


def summarize(events: Sequence[dict], wall: float = None) -> dict:
    """Token totals, aggregate and per-request speed, TTFT and concurrency of a set of request events."""
    if not events:
        return {}
    wall = wall or (max(e["t_end"] for e in events) - min(e["t_submit"] for e in events))
    ct = sum(e["completion_tokens"] for e in events)
    pt = sum(e["prompt_tokens"] for e in events)
    cached = sum(e["cached_tokens"] for e in events)
    st = sorted(e["server_tps"] for e in events if e["server_tps"])
    tt = sorted(e["ttft"] for e in events if e["ttft"] is not None)
    mean_c, peak_c = concurrency_profile(events)
    return {"calls": len(events), "wall_s": round(wall, 2), "prompt_tokens": pt, "completion_tokens": ct,
            "reasoning_tokens": sum(e["reasoning_tokens"] for e in events), "cached_tokens": cached,
            "billed_tokens": pt + ct - cached,
            "aggregate_output_tps": round(ct / wall, 1) if wall else None,
            "aggregate_total_tpm": round((pt + ct) / wall * 60) if wall else None,
            "per_request_server_tps_mean": round(statistics.mean(st), 1) if st else None,
            "per_request_server_tps_p50": round(_median(st), 1) if st else None,
            "ttft_p50": round(_median(tt), 3) if tt else None,
            "mean_inflight": round(mean_c, 2), "peak_inflight": peak_c,
            "queue_retries": sum(e["queue_retries"] for e in events)}


def decode_stats(events: Sequence[dict]) -> dict:
    """Decode-window figures: overlap factor and output tok/s while at least one request was decoding."""
    dec = union_len((e["dec_start"], e["t_end"]) for e in events)
    ct = sum(e["completion_tokens"] for e in events)
    return {"decode_union_s": dec,
            "service_union_s": union_len((e["svc_start"], e["t_end"]) for e in events),
            "decode_overlap": round(sum(e["completion_time"] for e in events) / dec, 2) if dec else None,
            "out_tps_while_decoding": round(ct / dec) if dec else None}


def queue_report(events: Sequence[dict]) -> str:
    """Human-readable breakdown: per-request speed by concurrency, and how much wall time the queue took."""
    if not events:
        return "no events"
    buckets = collections.defaultdict(list)
    for e in events:
        mid = (e["dec_start"] + e["t_end"]) / 2
        k = sum(1 for o in events if o["dec_start"] <= mid <= o["t_end"])
        b = next((b for b in (1, 2, 4, 8, 16) if k <= b), 32)
        if e.get("server_tps"):
            buckets[b].append(e["server_tps"])
    out = ["per-request decode tok/s vs. this client's requests decoding at once (bucket = upper bound)",
           f"{'conc<=':>7} {'n':>4} {'mean':>7} {'p50':>7} {'min':>6} {'max':>6}"]
    for b in sorted(buckets):
        xs = sorted(buckets[b])
        out.append(f"{b:>7} {len(xs):>4} {statistics.mean(xs):7.0f} {_median(xs):7.0f} {xs[0]:6.0f} {xs[-1]:6.0f}")
    ct = sum(e["completion_tokens"] for e in events)
    wall = max(e["t_end"] for e in events) - min(e["t_submit"] for e in events)
    d = decode_stats(events)
    svc, dec = d["service_union_s"], d["decode_union_s"]
    q = [e.get("queue_time") or 0 for e in events]
    out += ["",
            f"calls={len(events)} prompt_tokens={sum(e['prompt_tokens'] for e in events)} completion_tokens={ct}",
            f"wall={wall:.1f}s  time with >=1 request in service={svc:.1f}s  decoding={dec:.1f}s",
            f"aggregate output tok/s over wall        = {ct / wall:8.1f}",
            f"aggregate output tok/s while in service = {ct / svc:8.1f}",
            f"aggregate output tok/s while decoding   = {ct / dec:8.1f}",
            f"pipeline overlap factor (sum decode / decode union) = {d['decode_overlap']:.2f}x",
            f"server queue_time: mean {statistics.mean(q):.1f}s, max {max(q):.1f}s; client queue-429 retries: "
            f"{sum(e.get('queue_retries') or 0 for e in events)}",
            f"time lost to queue (wall - in service) = {wall - svc:.1f}s ({(wall - svc) / wall * 100:.0f}%)"]
    return "\n".join(out)
