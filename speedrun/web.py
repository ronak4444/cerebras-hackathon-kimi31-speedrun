"""Keyless web data: Parallel's free MCP web search, Shopify storefront product JSON, and shop page download."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Iterable, List, Optional

from .catalog import Item
from .config import USER_AGENT
from .log import log
from .pages import Page
from .text import PRICE_RE

BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


class ParallelSearch:
    """Parallel's free MCP `web_search` (no API key). One MCP session per call."""
    URL = "https://search.parallel.ai/mcp"
    PROTOCOL = "2025-06-18"

    def __init__(self, url: str = URL, user_agent: str = USER_AGENT, retries: int = 3, timeout: float = 45):
        self.url, self.user_agent, self.retries, self.timeout = url, user_agent, retries, timeout

    def _post(self, body, sid=None):
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
             "User-Agent": self.user_agent, "MCP-Protocol-Version": self.PROTOCOL}
        if sid:
            h["Mcp-Session-Id"] = sid
        r = urllib.request.urlopen(urllib.request.Request(self.url, data=json.dumps(body).encode(), headers=h),
                                   timeout=self.timeout)
        txt = r.read().decode("utf-8", "replace")
        sid = r.headers.get("mcp-session-id") or sid
        if not txt.lstrip().startswith("{"):                 # SSE framing: take the last data line
            data = [l[5:].strip() for l in txt.splitlines() if l.startswith("data:")]
            txt = data[-1] if data else "{}"
        return json.loads(txt), sid

    @staticmethod
    def _results(envelope) -> list:
        res = envelope.get("result") or {}
        payload = res.get("structuredContent")
        if not payload:
            for block in res.get("content") or []:
                if block.get("type") == "text":
                    try:
                        payload = json.loads(block["text"])
                        break
                    except ValueError:
                        pass
        return (payload or {}).get("results") or []

    def search(self, objective: str, queries: List[str]) -> List[dict]:
        """Results as [{url, title, excerpts}]; [] after `retries` failures."""
        err = None
        for attempt in range(self.retries):
            try:
                _, sid = self._post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                    "protocolVersion": self.PROTOCOL, "capabilities": {},
                    "clientInfo": {"name": "kimi31-speedrun", "version": "1"}}})
                self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
                env, _ = self._post({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                    "name": "web_search", "arguments": {"objective": objective, "search_queries": queries,
                                                        "session_id": str(uuid.uuid4())}}}, sid)
                return self._results(env)
            except Exception as e:                           # network, HTTP or JSON error: retry
                err = e
                time.sleep(1 + attempt)
        log(f"search failed: {err!r}")
        return []


class ShopifyCatalog:
    """A Shopify store's public /search/suggest.json: products with price and availability, no LLM call.
    Domains that are not Shopify stores are remembered and skipped."""

    def __init__(self, user_agent: str = USER_AGENT, limit: int = 6, timeout: float = 6):
        self.user_agent, self.limit, self.timeout = user_agent, limit, timeout
        self._not_shopify, self._lock = set(), threading.Lock()

    def products(self, domain: str, keyword: str) -> List[dict]:
        with self._lock:
            if domain in self._not_shopify:
                return []
        url = (f"https://{domain}/search/suggest.json?q={urllib.parse.quote(keyword)}"
               f"&resources%5Btype%5D=product&resources%5Blimit%5D={self.limit}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": self.user_agent, "Accept": "application/json"})
            r = urllib.request.urlopen(req, timeout=self.timeout)
            if "json" not in (r.headers.get("content-type") or ""):
                raise ValueError("not json")
            prods = json.loads(r.read(400_000))["resources"]["results"]["products"]
        except Exception:
            with self._lock:
                self._not_shopify.add(domain)
            return []
        return [{"title": p.get("title"), "price": p.get("price"), "vendor": p.get("vendor"),
                 "available": p.get("available"), "url": f"https://{domain}{p.get('url', '').split('?')[0]}"}
                for p in prods]


class PageFetcher:
    """Finds and saves candidate shop pages per item: 2 search batches, then up to 24 results downloaded in
    parallel. A page is kept if it shows at least 2 prices; one page per domain is preferred."""
    SKIP = re.compile(r"(reddit|youtube|pinterest|facebook|instagram|tiktok|wikipedia)\.")

    def __init__(self, page_dir: str, pages_per_item: int = 8, search: Optional[ParallelSearch] = None,
                 max_candidates: int = 24, timeout: float = 12):
        self.page_dir, self.pages_per_item = page_dir, pages_per_item
        self.search = search or ParallelSearch()
        self.max_candidates, self.timeout = max_candidates, timeout

    def download(self, url: str):
        """(final url, html). Raises on non-HTML."""
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "text/html,application/xhtml+xml",
                                                   "Accept-Language": "en-US,en;q=0.9"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            if "html" not in (r.headers.get("content-type") or ""):
                raise ValueError("not html")
            raw = r.read(3_000_000)
            return r.geturl(), raw.decode(r.headers.get_content_charset() or "utf-8", "replace")

    def _candidate_urls(self, item: Item) -> List[str]:
        qsets = [[f"{item.kw} shop buy online price", item.want],
                 [f"{item.kw} collection sale", f"best {item.kw} gift 2026 under ${item.max_usd:g}"]]
        objective = f"Product or category pages to buy: {item.want}"
        with ThreadPoolExecutor(len(qsets)) as ex:
            results = [r for rs in ex.map(lambda q: self.search.search(objective, q), qsets) for r in rs]
        urls = []
        for r in results:
            u = r.get("url")
            if u and u not in urls and not self.SKIP.search(u):
                urls.append(u)
        return urls[:self.max_candidates]

    def _try(self, url):
        try:
            final, html = self.download(url)
        except Exception:
            return None
        n = len(PRICE_RE.findall(html))
        return (final, html, n) if n >= 2 else None

    def fetch_item(self, item: Item) -> List[Page]:
        with ThreadPoolExecutor(16) as ex:
            got = [g for g in ex.map(self._try, self._candidate_urls(item)) if g]
        seen, first, rest = set(), [], []
        for g in got:
            d = urllib.parse.urlparse(g[0]).netloc
            (rest if d in seen else first).append(g)
            seen.add(d)
        os.makedirs(self.page_dir, exist_ok=True)
        pages = []
        for i, (final, html, n) in enumerate((first + rest)[:self.pages_per_item]):
            path = os.path.join(self.page_dir, f"{item.id}-{i}.html")
            with open(path, "w", encoding="utf-8") as f:
                f.write(html)
            pages.append(Page(item=item.id, idx=i, url=final, file=path, bytes=len(html), price_hits=n))
        log(f"[{item.id}] {len(pages)} pages saved")
        return pages

    def fetch_all(self, items: Iterable[Item]) -> List[Page]:
        items = list(items)
        with ThreadPoolExecutor(len(items)) as ex:
            return [p for ps in ex.map(self.fetch_item, items) for p in ps]
