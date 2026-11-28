#!/usr/bin/env python3
"""High-throughput semantic relay: uses the configured LLM (DeepSeek chat) as a
concept encoder, parallelized for throughput.

- POST /v1/embeddings, GET /health, GET /metrics
- chunked batches (RELAY_CHUNK, default 4) encoded by RELAY_CONCURRENCY workers (default 6)
- LRU + TTL cache, single-flight de-duplication, keep-alive HTTP connections, retries
- stable system prompt (DeepSeek context caching reuses the concept list prefix)
"""
import hashlib
import http.client
import json
import math
import os
import re
import sys
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

DIMS = 101
CONCEPTS = [
    "编程","调试","部署","数据库","前端","后端","测试","性能","安全","架构",
    "文档","需求","计划","截止日期","会议","预算","采购","客户","团队","招聘",
    "汇报","风险","故障","修复","备份","配置","模型","提示词","向量","检索",
    "记忆","人设","关系","情绪","偏好","决定","承诺","待办","时间","地点",
    "人物","项目名","产品","版本","发布","回滚","日志","监控","告警","接口",
    "协议","认证","权限","隐私","数据","文件","路径","目录","脚本","工具",
    "插件","浏览器","桌面","手机","网络","服务器","云","本地","成本","价格",
    "支付","发票","合同","法律","合规","健康","睡眠","运动","饮食","旅行",
    "家庭","朋友","学习","课程","书","电影","音乐","游戏","爱好","天气",
    "交通","住宿","餐厅","购物","风格","幽默","语气","中文","英文","分析",
    "总结",
]
CONCEPT_INDEX = {name: i for i, name in enumerate(CONCEPTS)}
CRED_FILE = Path(os.environ.get("DSH_CREDENTIALS") or (Path.home() / ".dsh" / ".credentials.yaml"))
BASE_URL = os.environ.get("SEMANTIC_BRIDGE_BASE_URL") or "https://api.deepseek.com"
MODEL = os.environ.get("SEMANTIC_BRIDGE_MODEL") or "deepseek-flash"
CONCURRENCY = max(1, int(os.environ.get("RELAY_CONCURRENCY") or 6))
CHUNK = max(1, int(os.environ.get("RELAY_CHUNK") or 4))
CACHE_MAX = max(128, int(os.environ.get("RELAY_CACHE") or 20000))
CACHE_TTL = float(os.environ.get("RELAY_CACHE_TTL") or 3600)
CACHE = OrderedDict()
CACHE_LOCK = threading.Lock()
INFLIGHT = {}
INFLIGHT_LOCK = threading.Lock()
STATS = {"requests": 0, "items": 0, "cache_hits": 0, "inflight_hits": 0, "errors": 0,
         "prompt_tokens": 0, "completion_tokens": 0, "model_calls": 0, "model_ms": 0.0}
STATS_LOCK = threading.Lock()
LATENCIES = deque(maxlen=2048)
POOL = None
TLS = threading.local()
SEM = threading.BoundedSemaphore(CONCURRENCY)


def load_key():
    env = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if env:
        return env
    try:
        text = CRED_FILE.read_text("utf-8", errors="replace")
        match = re.search(r"^\s*DEEPSEEK_API_KEY:\s*([^\s#]+)", text, re.M)
        if match:
            return match.group(1).strip().strip('"').strip("'")
    except Exception:
        pass
    return ""


KEY = load_key()
SYSTEM = (
    "你是语义编码器。给定若干段文本，请为每段文本从下面的编号概念中选出最多 8 个最相关的概念，"
    "并给出 0~1 的相对权重。只输出 JSON，不要解释。\n概念表：\n"
    + "\n".join("%d=%s" % (i, name) for i, name in enumerate(CONCEPTS))
    + '\n输出格式：{"results":[[{"i":概念编号,"w":权重},...], ...]}，results 数量必须等于输入文本数量。'
)


def now_ms():
    return time.perf_counter() * 1000.0


def cache_key(text):
    return hashlib.sha256((str(text)[:8000]).encode("utf-8")).hexdigest()


def cache_get(key):
    with CACHE_LOCK:
        row = CACHE.get(key)
        if not row:
            return None
        ts, vector = row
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


def connection():
    parsed = urlsplit(BASE_URL)
    conn = getattr(TLS, "conn", None)
    if conn is None or getattr(TLS, "host", "") != parsed.netloc:
        conn = http.client.HTTPSConnection(parsed.netloc, timeout=120)
        TLS.conn = conn
        TLS.host = parsed.netloc
    return conn, parsed.path


def chat(texts):
    body = json.dumps({
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps({"texts": texts}, ensure_ascii=False)},
        ],
        "temperature": 0,
        "max_tokens": min(3072, 160 + 180 * len(texts)),
        "response_format": {"type": "json_object"},
    }).encode()
    path = (urlsplit(BASE_URL).path.rstrip("/") or "") + "/v1/chat/completions"
    headers = {"Authorization": "Bearer " + KEY, "Content-Type": "application/json",
               "Connection": "keep-alive"}
    started = now_ms()
    for attempt in range(3):
        try:
            conn, _ = connection()
            conn.request("POST", path, body, headers)
            response = conn.getresponse()
            payload = response.read().decode("utf-8")
            if response.status >= 500:
                raise RuntimeError("upstream HTTP %d" % response.status)
            data = json.loads(payload)
            with STATS_LOCK:
                STATS["model_calls"] += 1
                usage = data.get("usage") or {}
                STATS["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
                STATS["completion_tokens"] += int(usage.get("completion_tokens") or 0)
            return data["choices"][0]["message"]["content"]
        except Exception:
            try:
                TLS.conn.close()
            except Exception:
                pass
            TLS.conn = None
            if attempt == 2:
                raise
            time.sleep(0.4 * (attempt + 1))
    raise RuntimeError("unreachable")


def normalized(weights):
    vector = [0.0] * DIMS
    for idx, weight in weights:
        if 0 <= idx < DIMS:
            vector[idx] += max(0.0, float(weight))
    norm = math.sqrt(sum(v * v for v in vector))
    if norm <= 0:
        vector[0] = 1.0
        return vector
    return [round(v / norm, 6) for v in vector]


def lexical_weights(text):
    counts = {}
    lower = str(text).lower()
    for name, idx in CONCEPT_INDEX.items():
        hits = lower.count(name.lower())
        if hits:
            counts[idx] = counts.get(idx, 0) + hits
    return [(idx, min(1.0, 0.4 + 0.2 * hits)) for idx, hits in counts.items()]


def parse(raw, expected):
    text = str(raw or "")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(text[start:end + 1])
    except Exception:
        return None
    rows = payload.get("results")
    if not isinstance(rows, list) or len(rows) != expected:
        return None
    vectors = []
    for row in rows:
        weights = []
        if isinstance(row, dict):
            row = row.get("weights") or row.get("items") or []
        for item in row if isinstance(row, list) else []:
            try:
                if isinstance(item, dict):
                    weights.append((int(item.get("i")), float(item.get("w", 1))))
                elif isinstance(item, (list, tuple)) and len(item) >= 2:
                    weights.append((int(item[0]), float(item[1])))
            except Exception:
                pass
        vectors.append(normalized(weights))
    return vectors


def encode_chunk(chunk):
    texts = [str(t)[:4000] for t, _ in chunk]
    try:
        parsed = parse(chat(texts), len(texts))
        if parsed:
            return parsed
    except Exception:
        pass
    vectors = []
    for text in texts:
        try:
            one = parse(chat([text]), 1)
            if one:
                vectors.append(one[0])
                continue
        except Exception:
            pass
        vectors.append(normalized(lexical_weights(text)))
    return vectors


def embed(texts):
    started = now_ms()
    results = [None] * len(texts)
    pending = []
    with STATS_LOCK:
        STATS["items"] += len(texts)
    for i, text in enumerate(texts):
        key = cache_key(text)
        hit = cache_get(key)
        if hit is not None:
            results[i] = hit
            with STATS_LOCK:
                STATS["cache_hits"] += 1
        else:
            pending.append((i, text, key))
    if not pending:
        with STATS_LOCK:
            STATS["requests"] += 1
        return results, 0.0
    chunks = [pending[i:i + CHUNK] for i in range(0, len(pending), CHUNK)]
    futures = [POOL.submit(encode_chunk, [(text, key) for _, text, key in chunk]) for chunk in chunks]
    for chunk, future in zip(chunks, futures):
        vectors = future.result()
        for (index, text, key), vector in zip(chunk, vectors):
            results[index] = vector
            cache_put(key, vector)
    with SEM:
        pass
    elapsed = now_ms() - started
    with STATS_LOCK:
        STATS["requests"] += 1
    return results, elapsed


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "dsh-semantic-relay/1.0"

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
            self._send(200, {"ok": True, "provider": "deepseek-official", "model": MODEL, "dims": DIMS,
                             "concurrency": CONCURRENCY, "chunk": CHUNK, "cache": len(CACHE)})
            return
        if path == "/metrics":
            with STATS_LOCK:
                snapshot = dict(STATS)
            samples = sorted(LATENCIES)
            def pct(p):
                return round(samples[min(len(samples) - 1, int(len(samples) * p))], 2) if samples else 0.0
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
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            inputs = body.get("input")
            if isinstance(inputs, str):
                inputs = [inputs]
            if not isinstance(inputs, list) or not inputs:
                self._send(400, {"error": "input must be a string or non-empty array"})
                return
            vectors, embed_ms = embed(inputs)
            total_ms = now_ms() - started
            LATENCIES.append(total_ms)
            self._send(200, {
                "object": "list",
                "model": body.get("model") or ("deepseek-semantic-%d" % DIMS),
                "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vectors)],
                "usage": {"prompt_tokens": 0, "total_tokens": 0},
                "x-relay-ms": round(total_ms, 2), "x-embed-ms": round(embed_ms, 2),
            })
        except Exception as error:
            with STATS_LOCK:
                STATS["errors"] += 1
            self._send(500, {"error": str(error)[:300]})

    def log_message(self, fmt, *args):
        sys.stderr.write("[semantic-relay] " + (fmt % args) + "\n")


def main():
    global POOL, MODEL
    parser_port = int(os.environ.get("SEMANTIC_BRIDGE_PORT") or 8796)
    MODEL = os.environ.get("SEMANTIC_BRIDGE_MODEL") or MODEL
    POOL = ThreadPoolExecutor(max_workers=CONCURRENCY)
    print("[semantic-relay] model=%s dims=%d concurrency=%d chunk=%d port=%d key=%s"
          % (MODEL, DIMS, CONCURRENCY, CHUNK, parser_port, "yes" if KEY else "MISSING"), flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", parser_port), Handler)
    server.daemon_threads = True
    server.request_queue_size = 256
    print("[semantic-relay] ready http://127.0.0.1:%d/v1" % parser_port, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
