"""The test workload: five Christmas items, each with a budget."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    id: str
    want: str          # what the shopper wants, as given to the model
    kw: str            # short search keyword
    max_usd: float     # budget
    noun: str          # word a matching product name contains (page relevance)


ITEMS = (
    Item("sweater", "Ugly Christmas sweater, adult unisex, under $50", "christmas sweater", 50, "sweater"),
    Item("advent", "Advent calendar 2026 (chocolate, beauty or toy), under $40", "advent calendar", 40, "advent"),
    Item("lights", "Warm-white LED Christmas string lights, 100+ bulbs, indoor/outdoor, under $30", "christmas lights", 30, "light"),
    Item("stocking", "Personalized Christmas stocking, under $35", "christmas stocking", 35, "stocking"),
    Item("ornaments", "Christmas tree ornament set, 24+ pieces (glass or shatterproof), under $40", "ornament set", 40, "ornament"),
)
BY_ID = {item.id: item for item in ITEMS}
