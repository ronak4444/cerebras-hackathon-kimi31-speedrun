"""Configuration: API access (from the environment) and run settings (the S10 recipe as defaults)."""
from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_MODEL = "moonshotai-kimi-k3.1-pro-trial"
USER_AGENT = "kimi31-speedrun/1.0"
TRIAL_TOKENS_PER_MIN = 50_000          # x-ratelimit-limit-tokens-minute on the trial tier
TRIAL_REQUESTS_PER_MIN = 1_000         # x-ratelimit-limit-requests-minute
MAX_INFLIGHT = 9                       # Cerebras decodes ~9 of one key's requests at once; more only adds 429s


@dataclass(frozen=True)
class ApiConfig:
    """Where and how to reach Cerebras Inference."""
    key: str
    model: str = DEFAULT_MODEL
    host: str = "api.cerebras.ai"
    user_agent: str = USER_AGENT

    @classmethod
    def from_env(cls) -> "ApiConfig":
        key = os.environ.get("CEREBRAS_API_KEY")
        if not key:
            raise SystemExit("CEREBRAS_API_KEY is not set (export CEREBRAS_API_KEY=...)")
        return cls(key=key, model=os.environ.get("CEREBRAS_MODEL", DEFAULT_MODEL))


@dataclass
class RunConfig:
    """Settings for one gift-search run. The defaults are the best recipe found (S10)."""
    src: str = "data/pages.json"       # page manifest written by `speedrun fetch`
    out: str = "out/s10"
    label: str = "S10"                 # shown in picks.md and result.json
    pages: int = 2                     # saved pages per item
    page_rank: str = "budget"          # price | relevance | budget
    part_chars: int = 1500             # page part size for one map call
    inflight: int = MAX_INFLIGHT       # concurrent requests, hard-capped at MAX_INFLIGHT
    tpm: int = TRIAL_TOKENS_PER_MIN    # client-side token meter
    attempts_per_sec: float = 15       # attempt gate (429 retries included), well under 1,000/min
    picks_per_item: int = 1
    enough: int = 6                    # early stop: select once an item has this many valid candidates (0 = off)
    warm: str = "get"                  # none | get | chat

    def __post_init__(self):
        self.inflight = max(1, min(MAX_INFLIGHT, self.inflight))
        if self.page_rank not in ("price", "relevance", "budget"):
            raise ValueError(f"page_rank must be price, relevance or budget, not {self.page_rank!r}")
        if self.warm not in ("none", "get", "chat"):
            raise ValueError(f"warm must be none, get or chat, not {self.warm!r}")
