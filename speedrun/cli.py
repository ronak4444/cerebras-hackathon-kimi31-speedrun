"""Command line: python3 -m speedrun {fetch,run,burst,timeline} ..."""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import fields

from .burst import BurstBenchmark, BurstConfig
from .catalog import ITEMS
from .config import MAX_INFLIGHT, ApiConfig, RunConfig
from .log import log
from .metrics import load_timeline, queue_report
from .pages import save_manifest
from .runner import SpeedRun
from .web import PageFetcher


def cmd_fetch(a):
    pages = PageFetcher(os.path.join(a.out, "pages"), pages_per_item=a.pages).fetch_all(ITEMS)
    manifest = os.path.join(a.out, "pages.json")
    save_manifest(manifest, pages)
    log(f"{len(pages)} pages -> {manifest}")


def cmd_run(a):
    if a.inflight > MAX_INFLIGHT:
        log(f"--inflight {a.inflight} clamped to {MAX_INFLIGHT} (hard cap)")
    if not os.path.exists(a.src):
        sys.exit(f"{a.src} not found: run `python3 -m speedrun fetch` first")
    cfg = RunConfig(src=a.src, out=a.out, inflight=a.inflight, warm=a.warm, pages=a.pages, page_rank=a.page_rank,
                    picks_per_item=a.picks, enough=a.enough)
    result = SpeedRun(cfg, ApiConfig.from_env()).run()
    with open(os.path.join(cfg.out, "picks.md")) as f:
        print(f.read(), end="")
    return result


def cmd_burst(a):
    cfg = BurstConfig(**{f.name: getattr(a, f.name) for f in fields(BurstConfig) if hasattr(a, f.name)})
    return BurstBenchmark(cfg, ApiConfig.from_env()).run()


def cmd_timeline(a):
    print(queue_report(load_timeline(a.files)))


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python3 -m speedrun", description="Kimi K3.1 on Cerebras: agent-task speedrun and burst benchmark.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run_d, burst_d = RunConfig(), BurstConfig()

    p = sub.add_parser("fetch", help="step 1: web search + save shop pages (no API key needed)")
    p.add_argument("--out", default="data")
    p.add_argument("--pages", type=int, default=8, help="pages to keep per item")
    p.set_defaults(fn=cmd_fetch)

    p = sub.add_parser("run", help="step 2: the 5-gift task with the best recipe (S10)")
    p.add_argument("--src", default=run_d.src, help="page manifest from `fetch`")
    p.add_argument("--out", default=run_d.out)
    p.add_argument("--inflight", type=int, default=run_d.inflight, help=f"concurrent requests (max {MAX_INFLIGHT})")
    p.add_argument("--warm", choices=["none", "get", "chat"], default=run_d.warm, help="connection warmup")
    p.add_argument("--pages", type=int, default=run_d.pages, help="pages used per item")
    p.add_argument("--page-rank", choices=["price", "relevance", "budget"], default=run_d.page_rank)
    p.add_argument("--picks", type=int, default=run_d.picks_per_item, help="picks per item")
    p.add_argument("--enough", type=int, default=run_d.enough, help="early-stop candidate count (0 = off)")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("burst", help="peak tok/s: synchronized 9-request bursts until one reaches --target")
    p.add_argument("--out", default=burst_d.out)
    p.add_argument("--target", type=float, default=burst_d.target)
    p.add_argument("--max-bursts", type=int, default=burst_d.max_bursts)
    p.add_argument("--max-minutes", type=float, default=burst_d.max_minutes)
    p.add_argument("--max-tokens", type=int, default=burst_d.max_tokens)
    p.set_defaults(fn=cmd_burst)

    p = sub.add_parser("timeline", help="queue vs. decode breakdown of one or more timeline.jsonl files")
    p.add_argument("files", nargs="+")
    p.set_defaults(fn=cmd_timeline)
    return ap


def main(argv=None):
    a = parser().parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
