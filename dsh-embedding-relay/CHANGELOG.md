# Changelog

## 1.0.0

- `semantic-relay.py`: prompt-based LLM semantic encoder (101 dims), parallel chunks (4/6), single-flight, LRU+TTL cache, keep-alive, retries, /metrics.
- `local-relay.py`: fastembed ONNX relay (BAAI/bge-small-zh-v1.5, 512 dims), warm start, batch inference, cache, remote-backend proxy option.
- Benchmarks (this machine): semantic 9-item batch 3.2 s, 8 concurrent 5.8 s, cache 12 ms; local single p50 14.5 ms, 32-batch 575 items/s.
