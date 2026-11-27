import unittest

from speedrun.metrics import concurrency_profile, peak_overlap, queue_report, summarize, union_len


def ev(t0, t1, ct=100, completion_time=None):
    return {"t_submit": t0, "t_send": t0, "t_end": t1, "prompt_tokens": 50, "completion_tokens": ct,
            "cached_tokens": 0, "reasoning_tokens": 0, "server_tps": 500.0, "ttft": 0.1, "queue_retries": 0,
            "completion_time": completion_time or (t1 - t0), "prompt_time": 0.0, "queue_time": 0.0,
            "dec_start": t1 - (completion_time or (t1 - t0)), "svc_start": t1 - (completion_time or (t1 - t0))}


class MetricsTest(unittest.TestCase):
    def test_union_and_peak(self):
        self.assertAlmostEqual(union_len([(0, 2), (1, 3), (5, 6)]), 4.0)
        self.assertEqual(peak_overlap([(0, 2), (1, 3), (5, 6)]), 2)
        self.assertEqual(union_len([]), 0)

    def test_concurrency_profile(self):
        mean, peak = concurrency_profile([ev(0, 2), ev(0, 2)])
        self.assertEqual((mean, peak), (2.0, 2))

    def test_summarize(self):
        s = summarize([ev(0, 1), ev(0, 1)], wall=1.0)
        self.assertEqual(s["completion_tokens"], 200)
        self.assertEqual(s["aggregate_output_tps"], 200.0)
        self.assertEqual(s["billed_tokens"], 300)

    def test_queue_report(self):
        self.assertIn("time lost to queue", queue_report([ev(0, 1), ev(0.5, 1.5)]))


if __name__ == "__main__":
    unittest.main()
