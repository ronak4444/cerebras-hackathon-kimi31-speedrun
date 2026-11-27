"""Saved shop pages: the manifest, parsed text (cached) and per-item page selection."""
from __future__ import annotations

import json
import os
import re
import urllib.parse
from dataclasses import asdict, dataclass
from typing import Dict, Iterable, List, Tuple

from .catalog import BY_ID, ITEMS
from .text import html_to_lines, price_values, split_parts


@dataclass
class Page:
    item: str
    idx: int
    url: str
    file: str           # path to the saved HTML (relative to the manifest in the JSON file)
    bytes: int
    price_hits: int

    @property
    def domain(self) -> str:
        return urllib.parse.urlparse(self.url).netloc


def load_manifest(path: str) -> List[Page]:
    base = os.path.dirname(os.path.abspath(path))
    with open(path) as f:
        return [Page(**{**d, "file": os.path.join(base, d["file"])}) for d in json.load(f)]


def save_manifest(path: str, pages: Iterable[Page]) -> None:
    base = os.path.dirname(os.path.abspath(path))
    rows = [{**asdict(p), "file": os.path.relpath(p.file, base)} for p in pages]
    with open(path, "w") as f:
        json.dump(rows, f, indent=2)


class PageReader:
    """Parsed text lines of saved pages, cached (ranking and splitting both need them)."""

    def __init__(self):
        self._lines: Dict[str, Tuple[str, ...]] = {}

    def lines(self, page: Page) -> Tuple[str, ...]:
        if page.file not in self._lines:
            with open(page.file, encoding="utf-8") as f:
                self._lines[page.file] = tuple(html_to_lines(f.read(), page.url))
        return self._lines[page.file]

    def text(self, page: Page) -> str:
        return "\n".join(self.lines(page))

    def parts(self, page: Page, part_chars: int) -> List[str]:
        return split_parts(list(self.lines(page)), part_chars)

    def relevance(self, page: Page) -> int:
        """Number of link anchors whose text contains the item noun."""
        noun = BY_ID[page.item].noun
        return sum(1 for a in re.findall(r"\[([^\]]+)\]\(", self.text(page)) if noun in a.lower())

    def in_budget_prices(self, page: Page) -> int:
        cap = BY_ID[page.item].max_usd
        return sum(1 for v in price_values(self.text(page)) if 0 < v <= cap)


class PageSelector:
    """Best `per_item` pages for every item, one per domain.

    rank=price      most price hits
    rank=relevance  most item anchors, then price hits
    rank=budget     relevant pages (>= 3 item anchors) with the most in-budget prices (S9; the default)
    """

    def __init__(self, reader: PageReader):
        self.reader = reader

    def _key(self, rank):
        r = self.reader
        if rank == "price":
            return lambda p: -p.price_hits
        if rank == "relevance":
            return lambda p: (-r.relevance(p), -p.price_hits)
        return lambda p: (-(r.relevance(p) >= 3), -r.in_budget_prices(p), -r.relevance(p))

    def choose(self, pages: List[Page], per_item: int, rank: str = "budget") -> List[Page]:
        key, out = self._key(rank), []
        for item in ITEMS:
            seen, pick = set(), []
            for p in sorted((p for p in pages if p.item == item.id), key=key):
                if p.domain not in seen:
                    pick.append(p)
                    seen.add(p.domain)
                if len(pick) == per_item:
                    break
            out += pick
        return out
