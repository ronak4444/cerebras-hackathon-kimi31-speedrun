"""Run outputs: result.json (metrics, picks, candidates) and picks.md."""
from __future__ import annotations

import json
import os
from dataclasses import asdict
from typing import Dict, List, Sequence

from .catalog import ITEMS, Item
from .config import RunConfig


def picks_markdown(cfg: RunConfig, picks: Dict[str, list], seen: str, items: Sequence[Item] = ITEMS) -> str:
    if cfg.picks_per_item == 1:
        md = [f"# {len(items)} Christmas picks ({cfg.label}, max {cfg.inflight} in flight, warm={cfg.warm})", ""]
        for k, it in enumerate(items, 1):
            p = (picks.get(it.id) or [None])[0]
            md.append(f"{k}. **{p.name}** ({it.id}): ${p.price:.2f} (seen {seen}, may change). {p.why}  \n   {p.url}"
                      if p else f"{k}. _{it.id}: no pick_")
        n = sum(1 for it in items if picks.get(it.id))
        md += ["", f"{n} of {len(items)} items picked. Nothing was bought."]
    else:
        md = [f"# Christmas picks: {cfg.label} (prices seen {seen}, may change)", ""]
        for it in items:
            md += [f"## {it.want}", ""]
            md += [f"{k}. **{p.name}**: ${p.price:.2f}. {p.why}  \n   {p.url}"
                   for k, p in enumerate(picks.get(it.id) or [], 1)] or ["_no picks_"]
            md.append("")
        md.append("Nothing was bought.")
    return "\n".join(md) + "\n"


def _plain(groups: Dict[str, List]) -> Dict[str, List[dict]]:
    return {k: [asdict(c) for c in v] for k, v in groups.items()}


def write_outputs(cfg: RunConfig, summary: dict, picks: Dict[str, list], candidates: Dict[str, list], seen: str) -> dict:
    result = {"strategy": cfg.label, "config": asdict(cfg), "summary": summary, "seen": seen,
              "picks": _plain(picks), "candidates": _plain(candidates)}
    with open(os.path.join(cfg.out, "result.json"), "w") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
    with open(os.path.join(cfg.out, "picks.md"), "w") as f:
        f.write(picks_markdown(cfg, picks, seen))
    return result
