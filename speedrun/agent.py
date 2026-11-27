"""The gift-search agent: map calls over page parts, then one select call per item, with early stop and no barriers.

All items share one closed-loop worker pool. An item's select fires the moment its own map calls are done or it
already has `enough` valid candidates; its remaining map tasks are then skipped without an API call.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Sequence, Tuple

from .catalog import BY_ID, ITEMS, Item
from .client import CerebrasClient, parse_json
from .config import RunConfig
from .log import log
from .pages import Page, PageReader
from .text import has_product, norm_link, to_float

FAST = " Answer immediately with the JSON only. Do not deliberate, plan, or explain."
SYS_MAP = ("Extract products for sale from this web page fragment. "
           "Return {\"r\":[[\"<product link>\",\"<product name>\",<price number>,\"<currency>\"]]} or {\"r\":[]}." + FAST)
_PICK_RULES = ("It MUST be the wanted item type (e.g. a sweater, not a t-shirt or costume), in USD and within budget. ")
SYS_SELECT = ("Pick up to 5 best-value products for the shopper from the candidates. Each pick MUST be the wanted item type "
              "(e.g. a sweater, not a t-shirt or costume), in USD and within budget. "
              "Return {\"top\":[[\"<id>\",\"<why, max 12 words>\"]]}." + FAST)
SYS_SELECT_ONE = ("Pick the single best-value product for the shopper from the candidates. " + _PICK_RULES +
                  "Return {\"top\":[[\"<id>\",\"<why, max 12 words>\"]]} with exactly one entry." + FAST)
USD_CODES = ("", "USD", "$", "US$")
MAP_MAX_TOKENS, MAP_EST_OUTPUT = 900, 170               # calibrated on earlier runs
SELECT_MAX_TOKENS, SELECT_EST_OUTPUT, SELECT_MAX_CANDIDATES = 900, 220, 70


@dataclass
class Candidate:
    name: str
    price: float
    url: str
    src: str                       # kimi_map | shopify_json
    available: Optional[bool] = None
    id: str = ""
    why: str = ""


@dataclass
class MapTask:
    item: str
    page: str                      # page URL (resolves relative product links)
    part: int
    text: str


def build_map_tasks(pages: Sequence[Page], reader: PageReader, part_chars: int) -> Tuple[List[MapTask], int]:
    """Parts worth a model call (they hold a price and a link). Returns (tasks, total parts)."""
    tasks, total = [], 0
    for p in pages:
        parts = reader.parts(p, part_chars)
        total += len(parts)
        tasks += [MapTask(p.item, p.url, i, text) for i, text in enumerate(parts) if has_product(text)]
    return tasks, total


def interleave(tasks: Sequence[MapTask], items: Sequence[Item] = ITEMS) -> List[MapTask]:
    """Round-robin by item so every item progresses together."""
    order, queues = [], [[t for t in tasks if t.item == it.id] for it in items]
    while any(queues):
        for q in queues:
            if q:
                order.append(q.pop(0))
    return order


def map_row_candidate(page_url: str, row) -> Optional[Candidate]:
    """A map row [link, name, price, currency] as a USD candidate, or None if it is malformed or not USD."""
    if not isinstance(row, list) or len(row) < 3:
        return None
    price = to_float(row[2])
    currency = str(row[3] if len(row) > 3 else "").upper()
    name = str(row[1] or "").strip()[:140]
    if price is None or currency not in USD_CODES or not name:
        return None
    return Candidate(name=name, price=price, url=norm_link(page_url, row[0]), src="kimi_map")


class GiftSearch:
    def __init__(self, cfg: RunConfig, client: CerebrasClient, pool, structured: Dict[str, List[Candidate]],
                 items: Sequence[Item] = ITEMS):
        self.cfg, self.client, self.pool, self.structured, self.items = cfg, client, pool, structured, items
        self.lock, self.done = threading.Lock(), threading.Event()
        self.mapped: Dict[str, List[Candidate]] = {it.id: [] for it in items}
        self.remaining = {it.id: 0 for it in items}
        self.skipped = {it.id: 0 for it in items}
        self.fired, self.picks, self.cands, self.done_at = set(), {}, {}, {}
        self.sys_select = SYS_SELECT if cfg.picks_per_item > 1 else SYS_SELECT_ONE
        self.t0 = None

    # ---- candidates
    def candidates(self, item: str) -> List[Candidate]:
        """Valid candidates: map rows plus Shopify products, de-duplicated by URL, within budget, with ids."""
        by_url: Dict[str, Candidate] = {}
        for c in self.mapped[item]:
            by_url.setdefault(c.url, c)
        for c in self.structured.get(item, []):
            by_url.setdefault(c.url.rstrip("/"), c)
        cap = BY_ID[item].max_usd
        valid = [c for c in by_url.values() if 0 < c.price <= cap]
        return [replace(c, id=f"{item}{i}") for i, c in enumerate(valid)]

    def _ready(self, item: str) -> bool:
        return self.remaining[item] == 0 or bool(self.cfg.enough and len(self.candidates(item)) >= self.cfg.enough)

    # ---- select
    def fire_select(self, item: str) -> None:
        """Submit an item's select exactly once."""
        with self.lock:
            if item in self.fired:
                return
            self.fired.add(item)
        self.pool.submit(self.select, item)

    def select(self, item: str) -> None:
        spec, cands = BY_ID[item], self.candidates(item)
        self.cands[item] = cands
        picks = []
        if cands:
            body = "\n".join(json.dumps([c.id, c.name[:90], c.price], ensure_ascii=False)
                             for c in cands[:SELECT_MAX_CANDIDATES])
            try:
                txt, _ = self.client.chat(
                    [{"role": "system", "content": self.sys_select},
                     {"role": "user", "content": f"Wanted: {spec.want} (max ${spec.max_usd:g})\n{body}"}],
                    max_tokens=SELECT_MAX_TOKENS, tag=f"{item}:select", est_output=SELECT_EST_OUTPUT)
                by_id = {c.id: c for c in cands}
                for x in (parse_json(txt) or {}).get("top", [])[:self.cfg.picks_per_item]:
                    cid, why = (x[0], x[1] if len(x) > 1 else "") if isinstance(x, list) else (x.get("id"), x.get("why"))
                    if cid in by_id:
                        picks.append(replace(by_id[cid], why=why or ""))
            except Exception as e:
                log(f"[{item}] select failed: {e!r}")
        with self.lock:
            self.picks[item] = picks
            self.done_at[item] = round(time.time() - self.t0, 1)
            log(f"[{item}] select done at +{self.done_at[item]}s: {len(cands)} candidates -> {len(picks)} picks")
            if len(self.picks) == len(self.items):
                self.done.set()

    # ---- map
    def map_part(self, t: MapTask) -> None:
        with self.lock:
            stop = t.item in self.fired
            if stop:                                         # early stop: no API call
                self.skipped[t.item] += 1
                self.remaining[t.item] -= 1
        if stop:
            return
        try:
            txt, _ = self.client.chat([{"role": "system", "content": SYS_MAP}, {"role": "user", "content": t.text}],
                                      max_tokens=MAP_MAX_TOKENS, tag=f"{t.item}:map:p{t.part}", est_output=MAP_EST_OUTPUT)
            j = parse_json(txt)
            rows = j.get("r", []) if isinstance(j, dict) else []
        except Exception as e:
            rows = []
            log(f"[{t.item}] map failed: {e!r}")
        found = [c for c in (map_row_candidate(t.page, r) for r in rows) if c]
        with self.lock:
            self.mapped[t.item] += found
            self.remaining[t.item] -= 1
            ready = self._ready(t.item)
        if ready:
            self.fire_select(t.item)

    def run(self, tasks: Sequence[MapTask]) -> float:
        """Run every map task and select; returns the LLM-phase wall time in seconds."""
        self.t0 = time.time()
        for t in tasks:
            self.remaining[t.item] += 1
        for it in self.items:                                # no map tasks, or Shopify JSON alone is enough
            if self._ready(it.id):
                self.fire_select(it.id)
        for t in interleave(tasks, self.items):
            self.pool.submit(self.map_part, t)
        self.done.wait()
        self.pool.shutdown(wait=True)
        return time.time() - self.t0
