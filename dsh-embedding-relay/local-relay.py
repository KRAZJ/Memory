#!/usr/bin/env python3
"""High-performance embedding relay for dsh-biomimetic-memory.

Backends:
  local  (default): fastembed ONNX (BAAI/bge-small-zh-v1.5, 512-dim, CPU, warm at startup)
  remote: any OpenAI-compatible embeddings endpoint (baseURL + apiKey), connection reuse

Performance features: LRU+TTL cache, single-flight de-duplication, batched inference,
keep-alive HTTP/1.1, bounded worker pool, /metrics with p50/p95 and cache hit rate.
"""
import argparse
import hashlib
import json
import os
import sys
import threading
import time
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

STATE = {
    "backend": "local",
    "model": "BAAI/bge-small-zh-v1.5",
    "remote_url": "",
    "remote_key": "",
    "remote_model": "",
}
CACHE = OrderedDict()
CACHE_LOCK = threading.Lock()
INFLIGHT = {}
INFLIGHT_LOCK = threading.Lock()
CACHE_TTL = 3600.0
CACHE_MAX = 20000
STATS = {
    "requests": 0, "items": 0, "cache_hits": 0, "inflight_hits": 0,
    "errors": 0, "embed_ms": 0.0, "batches": 0,
}
LATENCIES = deque(maxlen=2048)
STATS_LOCK = threading.Lock()
MODEL = None
MODEL_LOCK = threading.Lock()
SEM = threading.BoundedSemaphore(int(os.environ.get("RELAY_CONCURRENCY") or 8))
SESSION = None


def now_ms():
    return time.perf_counter() * 1000.0


def cache_get(key):
    with CACHE_LOCK:
        hit = CACHE.get(key)
        if not hit:
            return None
        ts, vector = hit
        if time.time() - ts > CACHE_TTL:
            CACHE.pop(key, None)
            return None
        CACHE.move_to_end(key)
        return vector


def cache_put(key, vector):
    with CACHE_LOCK:
        CACHE[key] = (time.time(), vector)
        CACHE.move_to_end(key)
        while len(CACHE) > CACHE_MAX:
            CACHE.popitem(last=False)


def local_model():
    global MODEL
    if MODEL is not None:
        return MODEL
    with MODEL_LOCK:
        if MODEL is None:
            from fastembed import TextEmbedding
            threads = int(os.environ.get("RELAY_THREADS") or min(8, os.cpu_count() or 4))
            print("[relay] loading local model threads=%d" % threads, flush=True)
            MODEL = TextEmbedding(model_name=STATE["model"], threads=threads)
            list(MODEL.embed(["warmup"]))
            print("[relay] local model ready dim=%d" % dim_of(list(MODEL.embed(["probe"]))[0]), flush=True)
    return MODEL


def dim_of(vector):
    return len(vector)


def remote_embed(texts):
    import urllib.request
    global SESSION
    body = json.dumps({"model": STATE["remote_model"] or STATE["model"], "input": texts}).encode()
    headers = {"Content-Type": "application/json"}
    if STATE["remote_key"]:
        headers["Authorization"] = "Bearer " + STATE["remote_key"]
    req = urllib.request.Request(STATE["remote_url"].rstrip("/") + "/embeddings", data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=120) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    rows = sorted(payload.get("data") or [], key=lambda row: int(row.get("index") or 0))
    return [[float(x) for x in row["embedding"]] for row in rows]


def embed_texts(texts):
    started = now_ms()
    results = [None] * len(texts)
    pending = []
    with STATS_LOCK:
        STATS["items"] += len(texts)
        STATS["batches"] += 1
    for index, text in enumerate(texts):
        text = str(text)[:8000]
        key = hashlib.sha256((STATE["backend"] + "|" + STATE["model"] + "|" + text).encode("utf-8")).hexdigest()
        hit = cache_get(key)
        if hit is not None:
            results[index] = hit
            with STATS_LOCK:
                STATS["cache_hits"] += 1
            continue
        pending.append((index, text, key))
    if pending:
        with INFLIGHT_LOCK:
            waiting = []
            to_run = []
            for item in pending:
                event = INFLIGHT.get(item[2])
                if event is not None:
                    waiting.append((item, event))
                else:
                    INFLIGHT[item[2]] = threading.Event()
                    to_run.append(item)
        if to_run:
            batch = [item[1] for item in to_run]
            vectors = remote_embed(batch) if STATE["backend"] == "remote" else [list(map(float, v)) for v in local_model().embed(batch)]
            if len(vectors) != len(to_run):
                raise RuntimeError("embedding backend returned %d vectors for %d inputs" % (len(vectors), len(to_run)))
            for (index, text, key), vector in zip(to_run, vectors):
                results[index] = vector
                cache_put(key, vector)
                with INFLIGHT_LOCK:
                    event = INFLIGHT.pop(key, None)
                if event is not None:
                    event.set()
        for (index, text, key), event in waiting:
            event.wait(timeout=120)
            vector = cache_get(key)
            if vector is None:
                raise RuntimeError("single-flight embedding failed")
            results[index] = vector
            with STATS_LOCK:
                STATS["inflight_hits"] += 1
    elapsed = now_ms() - started
    with STATS_LOCK:
        STATS["embed_ms"] += elapsed
    return results, elapsed


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "dsh-embedding-relay/1.0"

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path.rstrip("/")
        if path in ("/health", "/v1/health"):
            self._send(200, {"ok": True, "backend": STATE["backend"], "model": STATE["model"], "dims": 512, "cache": len(CACHE)})
            return
        if path == "/metrics":
            with STATS_LOCK:
                snapshot = dict(STATS)
            samples = sorted(LATENCIES)
            def pct(p):
                if not samples:
                    return 0.0
                return round(samples[min(len(samples) - 1, int(len(samples) * p))], 2)
            snapshot.update({"p50_ms": pct(0.5), "p95_ms": pct(0.95), "cache_size": len(CACHE),
                             "cache_hit_rate": round(snapshot["cache_hits"] / max(1, snapshot["items"]), 4)})
            self._send(200, snapshot)
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):
        path = urlsplit(self.path).path.rstrip("/")
        if not path.endswith("/embeddings"):
            self._send(404, {"error": "not found"})
            return
        started = now_ms()
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 8 * 1024 * 1024:
                self._send(413, {"error": "body too large"})
                return
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            inputs = body.get("input")
            if isinstance(inputs, str):
                inputs = [inputs]
            if not isinstance(inputs, list) or not inputs:
                self._send(400, {"error": "input must be a string or non-empty array"})
                return
            with SEM:
                vectors, embed_ms = embed_texts(inputs)
            total_ms = now_ms() - started
            LATENCIES.append(total_ms)
            with STATS_LOCK:
                STATS["requests"] += 1
            self._send(200, {
                "object": "list",
                "model": body.get("model") or STATE["model"],
                "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vectors)],
                "usage": {"prompt_tokens": 0, "total_tokens": 0},
                "x-relay-ms": round(total_ms, 2),
                "x-embed-ms": round(embed_ms, 2),
            })
        except Exception as error:
            with STATS_LOCK:
                STATS["errors"] += 1
            self._send(500, {"error": str(error)[:300]})

    def log_message(self, fmt, *args):
        sys.stderr.write("[relay] " + (fmt % args) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8797)
    parser.add_argument("--model", default="BAAI/bge-small-zh-v1.5")
    parser.add_argument("--backend", choices=["local", "remote"], default="local")
    parser.add_argument("--remote-url", default="")
    parser.add_argument("--remote-key", default="")
    parser.add_argument("--remote-model", default="")
    args = parser.parse_args()
    STATE.update({"backend": args.backend, "model": args.model, "remote_url": args.remote_url,
                  "remote_key": args.remote_key, "remote_model": args.remote_model})
    if args.backend == "local":
        local_model()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    server.request_queue_size = 256
    print("[relay] ready http://%s:%d/v1 backend=%s model=%s" % (args.host, args.port, args.backend, args.model), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
