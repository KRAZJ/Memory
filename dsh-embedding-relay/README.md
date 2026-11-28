# dsh-embedding-relay

两个 **OpenAI 兼容** 的本地 embedding 中继（relay），给 DeepSeek Harness / RAG / Agent 用：

| 文件 | 端口 | 维度 | 说明 |
|---|---|---|---|
| `semantic-relay.py` | 8796 | 101 | 用 **LLM（deepseek 等 chat 模型）** 做概念语义编码；并行分块、缓存、keep-alive |
| `local-relay.py` | 8797 | 512 | 本地 ONNX（`BAAI/bge-small-zh-v1.5`），毫秒级，可离线 |

两者都提供 `POST /v1/embeddings`、`GET /health`、`GET /metrics`，可直接作为 `vectorEmbeddingEndpoint` 接入 dsh-biomimetic-memory 或任意 OpenAI 兼容客户端。

## 快速开始

### 语义中继（用大模型，101 维）

```bash
# 读取 ~/.dsh/.credentials.yaml 里的 DEEPSEEK_API_KEY，或用环境变量
python semantic-relay.py
```

Windows：双击/运行 `start-semantic-relay.cmd`。

### 本地中继（512 维，毫秒级）

```bash
pip install fastembed
python local-relay.py
```

Windows：`start-local-relay.cmd`。

## 调用示例

```bash
curl -s http://127.0.0.1:8796/v1/embeddings \
  -H 'content-type: application/json' \
  -d '{"input":["项目代号蓝鲸2741","缓存目录珊瑚锚点"]}'
```

返回标准 OpenAI `data[].embedding`，附 `x-relay-ms` / `x-embed-ms`。

## 性能实测（本机）

语义中继（deepseek-flash）：

- 9 条批量：**3.2 s**；8 条并发：**5.8 s**；重复查询：**12 ms**（缓存）；
- 单条查询：1.9–4.3 s（模型自身延迟，并发/缓存只能摊薄）。

本地中继（bge-small-zh-v1.5）：

- 单条 p50 **14.5 ms**、p95 15.4 ms；批量 32 条 **55.7 ms**（575 条/s）；8×8 并发 0.8 ms/条。

## 配置（环境变量）

| 变量 | 默认 | 适用 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 读 `~/.dsh/.credentials.yaml` | 语义中继 |
| `SEMANTIC_BRIDGE_BASE_URL` | `https://api.deepseek.com` | 语义中继 |
| `SEMANTIC_BRIDGE_MODEL` | `deepseek-flash` | 语义中继 |
| `SEMANTIC_BRIDGE_PORT` | `8796` | 语义中继 |
| `RELAY_CONCURRENCY` | `6` | 两者 |
| `RELAY_CHUNK` | `4` | 语义中继（每块文本数） |
| `RELAY_CACHE` / `RELAY_CACHE_TTL` | 20000 / 3600s | 两者 |
| `RELAY_THREADS` | `min(8, CPU)` | 本地中继 |

## 接入 dsh-biomimetic-memory

```json
{
  "vectorEmbeddingEndpoint": "http://127.0.0.1:8796/v1",
  "vectorEmbeddingModel": "deepseek-semantic-101"
}
```

本地中继则用 `http://127.0.0.1:8797/v1` + `BAAI/bge-small-zh-v1.5`。远程 OpenAI 兼容端点也可把 `--backend remote --remote-url/--remote-key` 用于本地中继做转发。

## 指标

`GET /metrics`：requests/items/cache_hits/cache_hit_rate/p50_ms/p95_ms/model_calls/tokens/errors。

## 说明

- 语义中继是 **prompt-based LLM 语义编码**，不是原生 embedding API：101 维概念权重，细粒度弱于真 embedding，且每条文本一次模型调用；
- 本地中继是真正的 dense embedding，速度快、可离线；
- 两者都只监听 `127.0.0.1`，不对外暴露。

## License

MIT
