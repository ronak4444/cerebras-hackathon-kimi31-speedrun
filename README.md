# cerebras-hackathon-kimi31-speedrun

How fast can a real multi-step AI agent task finish on **[Kimi K3.1 Pro](https://www.kimi.com/en/blog/kimi-k3-1-pro)**
(`moonshotai-kimi-k3.1-pro-trial`) on **[Cerebras Inference](https://www.cerebras.ai/inference)**, using a trial key?

The test task is a Christmas gift search. For 5 items (sweater, advent calendar, lights, stocking, ornaments) the
agent searches the web, reads shop pages, extracts products with prices, and picks the best one within budget.
It never buys anything. It is a small Python 3.9+ package that uses only the standard library.

## The event

Built for the **🎅 Speed Bounty: "Santa's Speedy Shopper"** (fastest run, in tokens per second, of the holiday
shopping challenge), one of the sub-events of the
**[Cerebras, Moonshot AI Kimi K3.1 Pro and OpenClaw Weekend Hackathon](https://luma.com/cerebras-kimi-hackathon)**.
It ran online for 24 hours, from Saturday Nov 21, 2026, 10:00 AM PT to Sunday Nov 22, 10:00 AM PT, presented by
[Cerebras](https://www.cerebras.ai) with [Moonshot AI](https://www.moonshot.ai) and [OpenClaw](https://openclaw.ai).
The other sub-events were Audience Choice on X and Audience Choice on Reddit ([r/cerebras](https://www.reddit.com/r/cerebras)).

Hackathon projects had to use the OpenClaw harness with Kimi K3.1 Pro on Cerebras, and were submitted as a demo
video of up to 60 seconds on X, tagging @Cerebras and @Kimi_Moonshot with `#KimiOnCerebras`.

## Top results

All runs: Sunday 2026-11-22, Cerebras trial tier (50,000 tokens/min, 1,000 requests/min). Times are UTC (PT = UTC − 8).

| Finished (UTC) | Test | Result |
|---|---|---|
| **18:34** | **5-gift task, best recipe (`speedrun run`)** | **5 of 5 gifts picked in 19.95 s.** 35 LLM calls, 620 output tok/s over the LLM phase, 1,098 tok/s while decoding, 583 tok/s per request (p50) |
| 20:04 | Peak burst: 9 requests at once (`speedrun burst`) | **3,250 tok/s** best burst (9 of 9 decoding together); median 1,934 tok/s with warm connections |
| 18:37 | First burst over 1,900 tok/s (`speedrun burst`) | 2,229 tok/s, 12,600 output tokens in 5.65 s |
| 16:44 | Interleaved vs. sequential agent loops | **4.84× faster** (254 s vs. 1,228 s); 181 tok/s = 74% of the token-limit ceiling |
| 16:13 | Per-request speed under concurrency | Flat at **457–467 tok/s** from 1 to 8 requests in flight |

Raw outputs are in [`results/`](results/). The S10 run's picks are in
[`results/2026-11-22_s10-five-gifts/picks.md`](results/2026-11-22_s10-five-gifts/picks.md).

## Findings

![Cerebras splits a large model's layers across several wafers](https://cdn.sanity.io/images/e4qjo92p/production/1796e3cccda1454e97d262833fb0bb0d6015032f-2786x1567.png?rect=0,53,2786,1463&w=1200&h=630&fit=max&auto=format)

*Image: Cerebras, [How Cerebras Deploys Trillion-Parameter AI Models](https://www.cerebras.ai/blog/how-we-deploy-trillion-parameter-frontier-models-on-cerebras).
A model this size is split into layer groups across wafers, and the pipeline stays full with different requests at
the same time. That is why many concurrent requests each keep near single-request speed, and why the client in this
repo is built around concurrency.*

- **The queue is the bottleneck, not the model.** On the trial tier, requests spend 80–92% of wall time waiting in a
  shared queue. Each request still decodes at ~450–550 tok/s.
- **About 9 requests per key decode at once.** Sending 100 or 500 at once does not raise that number; it only wastes
  attempts on `429` rejections.
- **The token limit sets the ceiling:** `max output tok/s = (50,000 / 60) × output / (prompt + output)`. Fewer prompt
  tokens raise it.
- **Retry `429 queue_exceeded` fast** (~0.05–1 s with jitter). It signals a full queue, not an exhausted quota.
- **Cached prompt tokens are free** against the token limit (blocks of 2,048 tokens, from the 3rd identical request).
- **Warm connections matter.** Cold TLS connections tripled time to first token. A `GET /v1/models` warms a connection
  for free.

## The recipe (`speedrun run`)

1. **Data, no LLM:** 2 saved pages per item, ranked by in-budget prices, plus structured products from Shopify's
   public `/search/suggest.json`.
2. **Filter before calling the model:** pages are split into ~1,500-character parts, and only parts with a price and
   a link go to Kimi.
3. **Map:** one short call per part returns `[link, name, price, currency]`, with `reasoning_effort: low` and an
   "answer immediately" prompt.
4. **Select per item, no barriers:** an item's final pick fires as soon as it has 6 valid candidates. Its remaining map
   calls are skipped (66 of 96 skipped in the best run).
5. **Client:** at most 9 requests in flight, keep-alive HTTPS, a 50k tokens/min meter, and fast queue retries.

## Run it

Requirements: Python 3.9+ and a Cerebras API key. No installation is needed.

```bash
export CEREBRAS_API_KEY=...                      # never commit this

python3 -m speedrun fetch                        # 1. web search + save shop pages -> data/  (no key needed)
python3 -m speedrun run                          # 2. the 5-gift task                        -> out/s10/picks.md
python3 -m speedrun burst --target 1900          # peak tok/s: 9-request bursts              -> out/burst/
python3 -m speedrun timeline out/s10/timeline.jsonl   # queue vs. decode breakdown of any run
```

`python3 -m speedrun <command> --help` lists the options. For example, `run --warm none|get|chat` sets the connection
warmup, and `run --picks 5 --enough 0` returns a top 5 per item without early stop. `CEREBRAS_MODEL=<id>` selects
another model. `pip install -e .` adds a `speedrun` command as an alternative to `python3 -m speedrun`.

Each `run` writes `result.json` (config, all metrics, picks, candidates), `timeline.jsonl` (one line per request, with
the server's `time_info`), `pages_used.json` and `picks.md`. Each `burst` writes `summary.json`, `bursts.jsonl` and
`requests.jsonl`.

New runs will give different numbers: queue load changes from minute to minute, and live pages and prices change.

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

How a run flows: `SpeedRun` first creates the `CerebrasClient` and its worker pool and starts warming every
connection. Meanwhile, it loads the manifest, picks pages (`PageSelector`), reads Shopify JSON and builds map
tasks. `GiftSearch` then runs all items through the same pool. `metrics` and `report` turn the request timeline into
`result.json`. Collaborators are passed in (for example `SpeedRun(cfg, api, shopify=...)`), which lets the tests
replace the network.

The 20:04 burst result used a 4-arm warmup variant of `burst` (GET warm, cold connections, chat warmups, one probe)
that is not included. `speedrun burst` is the GET-warm arm.

## References

- Event: [Cerebras, Moonshot AI Kimi K3.1 Pro and OpenClaw Weekend Hackathon](https://luma.com/cerebras-kimi-hackathon) (Luma) · `#KimiOnCerebras`
- Model: [Kimi K3.1 Pro Tech Blog](https://www.kimi.com/en/blog/kimi-k3-1-pro) (Moonshot AI) · [Moonshot AI](https://www.moonshot.ai)
- Inference: [Cerebras Inference](https://www.cerebras.ai/inference) · [API docs](https://inference-docs.cerebras.ai/api-reference/chat-completions) · [Reasoning](https://inference-docs.cerebras.ai/capabilities/reasoning) · [Change log](https://inference-docs.cerebras.ai/support/change-log)
- Architecture: [How Cerebras Deploys Trillion-Parameter AI Models](https://www.cerebras.ai/blog/how-we-deploy-trillion-parameter-frontier-models-on-cerebras)
- Harness: [OpenClaw](https://openclaw.ai)
- Web search: [Parallel](https://parallel.ai) free MCP endpoint (`search.parallel.ai/mcp`)

The diagram image is linked from Cerebras, not stored in this repo, and belongs to its owner.
