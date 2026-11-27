| run | wall s | LLM calls | out tok | aggregate out tok/s | per-request tok/s (p50) | mean / peak in flight | decode overlap | out tok/s while decoding | speed-up vs sequential |
|---|---|---|---|---|---|---|---|---|---|
| run-parallel | 328 | 69 | 31,745 | 96.9 | 405 | 6.1 / 20 | 1.36x | 615 | 3.75x |
| run-parallel-wide | 254 | 122 | 45,876 | 180.6 | 429 | 2.2 / 22 | 2.17x | 937 | 4.84x |
| run-sequential | 1228 | 77 | 41,412 | 33.7 | 442 | 0.4 / 1 | 1.00x | 437 | 1.00x |
