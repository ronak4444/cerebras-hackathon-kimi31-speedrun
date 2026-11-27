"""End-to-end: the full speedrun and burst benchmark against the fake endpoint."""
import json
import os
import tempfile
import unittest

from speedrun.burst import BurstBenchmark, BurstConfig
from speedrun.config import MAX_INFLIGHT, RunConfig
from speedrun.runner import SpeedRun
from tests.fakes import API, FakeShopify, patched_http, write_pages


class SpeedRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.manifest = write_pages(os.path.join(self.tmp.name, "data"))
        self.out = os.path.join(self.tmp.name, "out")

    def tearDown(self):
        self.tmp.cleanup()

    def run_once(self, **kw):
        with patched_http() as server:
            server.reset()
            cfg = RunConfig(src=self.manifest, out=self.out, **kw)
            return SpeedRun(cfg, API, shopify=FakeShopify()).run()

    def test_five_picks_in_budget(self):
        r = self.run_once()
        s = r["summary"]
        self.assertEqual(s["final_products"], 5)
        self.assertLessEqual(s["peak_inflight"], MAX_INFLIGHT)
        self.assertGreater(s["map_calls_skipped_early_stop"], 0)
        for item, picks in r["picks"].items():
            self.assertEqual(len(picks), 1, item)
            self.assertNotIn("eur", picks[0]["url"])
        for name in ("picks.md", "result.json", "timeline.jsonl", "pages_used.json"):
            self.assertTrue(os.path.exists(os.path.join(self.out, name)), name)
        with open(os.path.join(self.out, "picks.md")) as f:
            self.assertIn("5 of 5 items picked. Nothing was bought.", f.read())

    def test_shopify_only_items_need_no_map_call(self):
        r = self.run_once()
        self.assertTrue(all(c["src"] == "shopify_json" for c in r["candidates"]["sweater"]))

    def test_rerun_starts_fresh_timeline(self):
        self.run_once()
        r = self.run_once()
        with open(os.path.join(self.out, "timeline.jsonl")) as f:
            self.assertEqual(sum(1 for _ in f), r["summary"]["calls"])

    def test_inflight_hard_cap(self):
        self.assertEqual(RunConfig(inflight=50).inflight, MAX_INFLIGHT)


class BurstTest(unittest.TestCase):
    def test_two_bursts(self):
        with tempfile.TemporaryDirectory() as tmp, patched_http() as server:
            server.reset(queue_429=2)
            s = BurstBenchmark(BurstConfig(out=tmp, max_bursts=2, target=1e12, max_tokens=50), API).run()
            with open(os.path.join(tmp, "summary.json")) as f:
                saved = json.load(f)
        self.assertEqual(s["bursts"], 2)
        self.assertEqual(s["best_peak_decoding"], MAX_INFLIGHT)
        self.assertEqual(s["queue_retries_total"], 2)
        self.assertEqual(len(saved["bursts"]), 2)


if __name__ == "__main__":
    unittest.main()
