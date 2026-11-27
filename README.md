# cerebras-hackathon-kimi31-speedrun

How fast can a real multi-step AI agent task finish on **Kimi K3.1** (`moonshotai-kimi-k3.1-pro-trial`) on
**Cerebras Inference**, using a free trial key?

The test task is a Christmas gift search. For 5 items (sweater, advent calendar, lights, stocking, ornaments) the
agent searches the web, reads shop pages, extracts products with prices, and picks the best one within budget.
It never buys anything. It is a small Python 3.9+ package that uses only the standard library.

## Top results

All runs: 2026-11-22, Cerebras trial tier (50,000 tokens/min, 1,000 requests/min). Times are UTC.

| Finished (UTC) | Test | Result |
|---|---|---|
| **18:34** | **5-gift task, best recipe (`speedrun run`)** | **5 of 5 gifts picked in 19.95 s.** 35 LLM calls, 620 output tok/s over the LLM phase, 1,098 tok/s while decoding, 583 tok/s per request (p50) |
| 20:04 | Peak burst: 9 requests at once (`speedrun burst`) | **3,250 tok/s** best burst (9 of 9 decoding together); median 1,934 tok/s with warm connections |
| 18:37 | First burst over 1,900 tok/s (`speedrun burst`) | 2,229 tok/s, 12,600 output tokens in 5.65 s |
| 16:44 | Interleaved vs. sequential agent loops | **4.84× faster** (254 s vs. 1,228 s); 181 tok/s = 74% of the token-limit ceiling |
| 16:13 | Per-request speed under concurrency | Flat at **457–467 tok/s** from 1 to 8 requests in flight |

Raw outputs are in [`results/`](results/). The S10 run's picks are in
[`results/2026-11-22_s10-five-gifts/picks.md`](results/2026-11-22_s10-five-gifts/picks.md).

## What we learned

- **The queue is the bottleneck, not the model.** On the trial tier, requests spend 80–92% of wall time waiting in a
  shared queue. Each request decodes at ~450–550 tok/s regardless.
- **About 9 of your requests decode at once.** Sending 100 or 500 at once does not raise that. It only burns
  attempts on `429` rejections.
- **The token limit sets the ceiling:** `max output tok/s = (50,000 / 60) × output / (prompt + output)`. Cutting prompt
  tokens raises it.
- **Retry `429 queue_exceeded` fast** (~0.05–1 s with jitter). It is a queue-full signal, not your quota.
- **Cached prompt tokens are free** against the token limit (blocks of 2,048 tokens, from the 3rd identical request).
- **Warm connections matter.** Cold TLS connections tripled time to first token. A `GET /v1/models` warms a connection
  for free.

## The recipe (`speedrun run`)

1. **Data, no LLM:** take 2 saved pages per item, ranked by in-budget prices. Read Shopify's public
   `/search/suggest.json` for structured products.
2. **Filter before calling the model:** split pages into ~1,500-character parts. Only parts that have a price and a
   link go to Kimi.
3. **Map:** one short call per part returns `[link, name, price, currency]`, with `reasoning_effort: low` and an
   "answer immediately" prompt.
4. **Select per item, no barriers:** an item's final pick fires as soon as it has 6 valid candidates. Its remaining map
   calls are skipped (66 of 96 skipped in the best run).
5. **Client:** at most 9 requests in flight, keep-alive HTTPS, a 50k tokens/min meter, and fast queue retries.

## Run it

You need Python 3.9+ and a Cerebras API key. Nothing to install.

```bash
export CEREBRAS_API_KEY=...                      # never commit this

python3 -m speedrun fetch                        # 1. web search + save shop pages -> data/  (no key needed)
python3 -m speedrun run                          # 2. the 5-gift task                        -> out/s10/picks.md
python3 -m speedrun burst --target 1900          # peak tok/s: 9-request bursts              -> out/burst/
python3 -m speedrun timeline out/s10/timeline.jsonl   # queue vs. decode breakdown of any run
```

`python3 -m speedrun <command> --help` lists the options. For example, `run --warm none|get|chat` sets the connection
warmup, and `run --picks 5 --enough 0` returns a top 5 per item without early stop. `CEREBRAS_MODEL=<id>` picks
another model. To get a `speedrun` command instead of `python3 -m speedrun`, run `pip install -e .`.

Each `run` writes `result.json` (config, all metrics, picks, candidates), `timeline.jsonl` (one line per request, with
the server's `time_info`), `pages_used.json` and `picks.md`. Each `burst` writes `summary.json`, `bursts.jsonl` and
`requests.jsonl`.

Your numbers will differ. Queue load changes minute to minute, and live pages and prices change.

## Tests

```bash
python3 -m unittest discover -s tests -t .
```

The tests run offline in a few seconds. They patch `http.client` with a fake Cerebras endpoint (SSE streaming, usage,
`time_info`, queue and rate-limit `429`s) and use a canned Shopify catalog, so they spend no tokens and need no key.
They cover the text helpers, metrics, client retries and warmup, page fetching and selection, the full 5-gift run and
the burst benchmark.

## Code layout

```
speedrun/
├── cli.py        commands: fetch, run, burst, timeline
├── config.py     ApiConfig (key/model from env), RunConfig (S10 recipe as defaults), tier limits
├── catalog.py    Item and the 5 ITEMS with budgets
├── web.py        ParallelSearch (keyless MCP web search), ShopifyCatalog, PageFetcher
├── pages.py      Page, manifest load/save, PageReader (cached text), PageSelector (ranking)
├── text.py       HTML -> [anchor](link) lines, part splitting, link/price normalizers
├── client.py     CerebrasClient: keep-alive Connection, TokenGovernor, RateGate, SSE parser, 429 handling
├── agent.py      GiftSearch: map -> early stop -> select over one shared pool; Candidate, MapTask
├── runner.py     SpeedRun: data phase, warmup, search, metrics, outputs
├── report.py     result.json and picks.md
├── log.py        timestamped progress lines
├── metrics.py    timeline loading, summaries, decode overlap, queue report
└── burst.py      BurstBenchmark, BurstWorker, burst metrics
tests/            offline unit and end-to-end tests (fakes.py holds the fake endpoint)
results/          outputs of the runs in the table above
```

How a run flows: `SpeedRun` creates the `CerebrasClient` and its worker pool first and starts warming every
connection. While that happens it loads the manifest, picks pages (`PageSelector`), reads Shopify JSON and builds map
tasks. `GiftSearch` then runs all items through the same pool. `metrics` and `report` turn the request timeline into
`result.json`. Collaborators are passed in (for example `SpeedRun(cfg, api, shopify=...)`), which is how the tests
replace the network.

The 20:04 burst result used a 4-arm warmup variant of `burst` (GET warm, cold connections, chat warmups, one probe)
that is not included. `speedrun burst` is the GET-warm arm.
