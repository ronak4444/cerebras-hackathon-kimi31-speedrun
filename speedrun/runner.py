"""One full speedrun: data phase (no LLM) -> connection warmup -> map/select -> metrics -> outputs."""
from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from typing import Dict, List, Optional, Sequence

from .agent import Candidate, GiftSearch, build_map_tasks
from .catalog import BY_ID, ITEMS, Item
from .client import CerebrasClient
from .config import ApiConfig, RunConfig
from .log import log
from .metrics import decode_stats, load_timeline, summarize
from .pages import Page, PageReader, PageSelector, load_manifest
from .report import write_outputs
from .web import ShopifyCatalog

US_TLDS = (".com", ".us", ".net", ".org", ".shop", ".store", ".co")


class SpeedRun:
    """Runs the gift search once and writes pages_used.json, timeline.jsonl, result.json and picks.md to cfg.out.
    `shopify` can be replaced (tests use a canned catalog)."""

    def __init__(self, cfg: RunConfig, api: ApiConfig, shopify: Optional[ShopifyCatalog] = None,
                 items: Sequence[Item] = ITEMS):
        self.cfg, self.api, self.items = cfg, api, items
        self.shopify = shopify or ShopifyCatalog()
        self.reader = PageReader()

    # ---- data phase
    def structured_products(self, pages: Sequence[Page]) -> Dict[str, List[Candidate]]:
        """Shopify storefront JSON for every US page domain."""
        def shop(p):
            if not p.domain.endswith(US_TLDS):
                return p.item, []
            return p.item, self.shopify.products(p.domain, BY_ID[p.item].kw)

        found = {it.id: [] for it in self.items}
        with ThreadPoolExecutor(16) as ex:
            for item, prods in ex.map(shop, pages):
                for q in prods:
                    try:
                        price = float(q["price"])
                    except (TypeError, ValueError):
                        continue
                    found[item].append(Candidate(name=q["title"], price=price, url=q["url"].split("?")[0].lower(),
                                                 src="shopify_json", available=q.get("available")))
        return found

    # ---- warmup
    @staticmethod
    def _warm(client: CerebrasClient, pool, n: int, mode: str):
        """One warm job per pool thread (the barrier keeps every job on a different thread)."""
        if mode == "none":
            return [], []
        barrier, stats = threading.Barrier(n), []

        def job():
            barrier.wait(timeout=30)
            w = client.warm(mode)
            with client.lock:
                stats.append(w)
        return [pool.submit(job) for _ in range(n)], stats

    # ---- metrics
    def _metrics(self, client, search, tasks, parts_total, pages, wall, llm_wall, t_data, warm_stats, warm_wait):
        cfg = self.cfg
        s = summarize(client.events, wall=llm_wall)
        d = decode_stats(load_timeline([os.path.join(cfg.out, "timeline.jsonl")]))
        ct, rt = s["completion_tokens"], s["reasoning_tokens"]
        billed = s["billed_tokens"] or (s["prompt_tokens"] + ct)
        ceiling = cfg.tpm / 60 * ct / billed if billed else 0     # max output tok/s the token limit allows
        n_found = sum(len(v) for v in search.cands.values())
        s.update({
            "wall_s": round(wall, 2), "llm_wall_s": round(llm_wall, 2), "data_s": round(t_data, 2),
            "pages": len(pages), "parts_total": parts_total, "map_calls": len(tasks),
            "content_tps": round((ct - rt) / llm_wall, 1),
            "reasoning_tokens_per_call": round(rt / max(1, s["calls"]), 1),
            "output_ceiling_tps": round(ceiling, 1),
            "ceiling_share": f"{s['aggregate_output_tps'] / ceiling * 100:.0f}%" if ceiling else None,
            "decode_overlap": d["decode_overlap"], "out_tps_while_decoding": d["out_tps_while_decoding"],
            "queue_share": f"{(llm_wall - d['service_union_s']) / llm_wall * 100:.0f}%",
            "billed_tokens_per_call": round(billed / max(1, s["calls"]), 1),
            "attempts_per_min": round(client.attempts["sent"] / (llm_wall / 60), 1),
            "products_found": n_found, "products_per_min": round(n_found / (wall / 60), 1),
            "item_done_at_s": search.done_at, "attempts": dict(client.attempts),
            "warm": cfg.warm, "warm_connections": len(warm_stats),
            "warm_max_latency_s": round(max((w["latency"] for w in warm_stats), default=0), 3),
            "warm_extra_wait_s": round(warm_wait, 3), "warm_billed_tokens": sum(w["billed"] for w in warm_stats),
            "map_calls_skipped_early_stop": sum(search.skipped.values()),
            "final_products": sum(len(v) for v in search.picks.values())})
        return s

    # ---- run
    def run(self) -> dict:
        cfg = self.cfg
        os.makedirs(cfg.out, exist_ok=True)
        timeline = os.path.join(cfg.out, "timeline.jsonl")
        if os.path.exists(timeline):
            os.remove(timeline)                              # a rerun must not mix old events into its metrics
        t0 = time.time()

        # client and pool first, so their connections warm up while the data phase runs
        with CerebrasClient(self.api, max_inflight=cfg.inflight, tpm=cfg.tpm, attempts_per_sec=cfg.attempts_per_sec,
                            timeline_path=timeline) as client:
            pool = ThreadPoolExecutor(cfg.inflight)
            warm_futs, warm_stats = self._warm(client, pool, cfg.inflight, cfg.warm)

            pages = PageSelector(self.reader).choose(load_manifest(cfg.src), cfg.pages, cfg.page_rank)
            with open(os.path.join(cfg.out, "pages_used.json"), "w") as f:
                json.dump([{**asdict(p), "file": os.path.basename(p.file)} for p in pages], f, indent=2)
            structured = self.structured_products(pages)
            tasks, parts_total = build_map_tasks(pages, self.reader, cfg.part_chars)
            t_data = time.time() - t0
            log(f"data: {len(pages)} pages, {parts_total} parts -> {len(tasks)} with a price and a link; "
                f"shopify products: { {k: len(v) for k, v in structured.items()} } ({t_data:.1f}s)")

            t_w = time.time()
            for f in warm_futs:
                f.result()
            warm_wait = time.time() - t_w
            if warm_futs:
                log(f"warm={cfg.warm}: {len(warm_stats)} connections, max {max(w['latency'] for w in warm_stats):.2f}s, "
                    f"extra wait after data phase {warm_wait:.2f}s")

            search = GiftSearch(cfg, client, pool, structured, self.items)
            llm_wall = search.run(tasks)
            summary = self._metrics(client, search, tasks, parts_total, pages, time.time() - t0, llm_wall, t_data,
                                    warm_stats, warm_wait)

        result = write_outputs(cfg, summary, search.picks, search.cands, time.strftime("%Y-%m-%d"))
        log("SUMMARY " + json.dumps(summary))
        return result
