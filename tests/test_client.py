import unittest

from speedrun.client import CerebrasClient, parse_json, read_sse
from tests.fakes import API, patched_http


class ClientTest(unittest.TestCase):
    def test_parse_json(self):
        self.assertEqual(parse_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(parse_json('sure: {"a": 2} done'), {"a": 2})
        self.assertIsNone(parse_json("nope"))

    def test_read_sse(self):
        lines = [b'data: {"choices":[{"delta":{"content":"he"}}]}\n', b'data: {"choices":[{"delta":{"content":"y"},'
                 b'"finish_reason":"stop"}],"usage":{"completion_tokens":2}}\n', b"data: [DONE]\n"]
        r = read_sse(lines)
        self.assertEqual((r["text"], r["finish"], r["usage"]["completion_tokens"]), ("hey", "stop", 2))

    def test_retries_queue_and_rate_429(self):
        with patched_http() as server:
            server.reset(queue_429=3, rate_429=1)
            with CerebrasClient(API, attempts_per_sec=1000, queue_delay=0.001) as c:
                text, ev = c.chat([{"role": "system", "content": "Extract products"},
                                   {"role": "user", "content": "[Gift A](/a) $5.00"}], tag="t")
        self.assertEqual(parse_json(text)["r"][0][2], 5.0)
        self.assertEqual(c.attempts["queue_429"], 3)
        self.assertEqual(c.attempts["rate_429"], 1)
        self.assertEqual(c.attempts["ok"], 1)
        self.assertEqual(ev["queue_retries"], 3)

    def test_warm_get_spends_no_tokens(self):
        with patched_http() as server:
            server.reset()
            w = CerebrasClient(API).warm("get")
        self.assertEqual(w["billed"], 0)
        self.assertEqual(server.requests, [("GET", "/v1/models")])


if __name__ == "__main__":
    unittest.main()
