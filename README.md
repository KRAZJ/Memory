# Memory
[README.md](https://github.com/user-attachments/files/35523374/README.md)
# dsh-biomimetic-memory

为 **DeepSeek Harness（dsh）** 提供长期记忆的插件：按**工作区**积累可跨会话复用的记忆，在每轮对话前自动召回并注入，配一套原生控制台。

> 版本 **1.6.8-dsh.577.1** · 目标 dsh **0.2.2-rc.3** · MIT（引擎署名见 [NOTICE](./NOTICE.md)）

---

## 它解决什么

dsh 的会话是一次性的：新会话不记得上次的决策、偏好、项目背景。这个插件把每个**工作区（cwd）**变成一个持续的记忆体：

- 你说过的决定、约定、偏好会被镜像、索引、巩固；
- 下一个会话（甚至明天）在同一个工作区里，模型能直接答出「上次我们定的方案」；
- 记忆按工作区隔离，换项目不会串味；
- 遗忘/重建/备份都有显式入口，不是黑盒。

## 功能

- **工作区记忆**：同一工作区的不同会话共享；不同工作区互相隔离；路径别名（junction/symlink）自动归一。
- **自动召回**：每轮 pre-step 检索当前工作区，按 token 预算裁剪后作为运行时上下文注入；实测 55–132 tokens。
- **工具**：`memory_search`、`memory_admin`、`memory_persona`（高级）、`memory_config`。
- **成长**：引擎内置人设/关系成长，控制台「成长」页展示 traits、关系维度与里程碑。
- **原生控制台**：设置页分区 + 主面板 + 侧栏入口；概览/角色/成长/记忆维护/配置；工作区重命名、备份、校验、重建、遗忘、digest。

## 工作原理（简图）

```text
dsh 会话消息
   │  session/event + mirror（只收人类文本，过滤 dsh 运行时注入）
   ▼
工作区镜像（messages/ + persona 槽位）
   │  before-context（异步摄入：主链/成长/索引）
   ▼
仿生记忆引擎（chunks / vault / growth）
   │  pre-step：search → 预算裁剪
   ▼
systemPrompt.context（refreshContext 后取文本）
   │
   ▼
本轮 LLM 上下文（【长期记忆】块）
```

## 安装

### 方式 A：Release 包（推荐）

1. 从 [Releases](https://github.com/KRAZJ/dsh-biomimetic-memory/releases) 下载 `dsh-biomimetic-memory-1.6.8-dsh.577.1.zip`；
2. 解压到任意目录；
3. dsh → **Plugins → Add plugin** → 选择解压目录；
4. 重启 dsh。

### 方式 B：源码目录

```bash
git clone https://github.com/KRAZJ/dsh-biomimetic-memory.git
```

在 dsh profile 的 `package.json` 中：

```json
{
  "dependencies": { "dsh-biomimetic-memory": "link:D:/path/to/dsh-biomimetic-memory" },
  "dsh": { "profile": { "bundles": ["...", "dsh-biomimetic-memory"] } }
}
```

并在 profile 的 `node_modules` 建同名 junction/symlink，然后重启 dsh。

> 桌面 profile 由 dsh 应用管理：升级/重装后如果 profile 被重写，需要重新把 bundle 加回去。

## 快速自检（3 分钟）

| 检查 | 期望 |
|---|---|
| 设置页 | 出现「仿生记忆」，侧栏图标带绿点 |
| 概览 | 版本 `1.6.8-dsh.577.1`、数据目录、LLM 路由正确 |
| 自动召回 | 说一个事实 → 新会话直接问它，模型能答；或 `memory_search` 命中 |
| 控制台 | 「工作区名称」可改中文；「高级 → 角色」「成长」页可打开 |

## 工具

| 工具 | 用途 |
|---|---|
| `memory_search { query, limit }` | 检索当前工作区记忆（hybrid/结构化） |
| `memory_admin { action, payload }` | `status` / `search` / `hybridSearch` / `rebuild` / `backup` / `flush` / `forget` / `digest` / `verify` / `conflicts` / `evolutionGraph` … |
| `memory_persona { action, ... }` | 工作区角色（高级）：list/current/get/set/create/update/delete |
| `memory_config { action, key, value }` | 读取/修改插件配置，写入数据目录并即时生效（定时器变更需重载） |

`memory_admin` 的写操作需要显式确认：`forget` 需要 `payload.confirm="FORGET"`，`purgeBackups` 需要 `confirm="PURGE"`。

## 配置

常用项（完整字段见控制台「配置」页）：

| 键 | 默认 | 说明 |
|---|---|---|
| `enabled` | true | 插件开关 |
| `dataDir` | `$DSH_HOME/biomimetic-memory` | 数据根目录 |
| `memoryTokenBudgetPerTurn` | 900 | 每轮注入预算（tokens，下限 200） |
| `maxInjectedMemoryItems` | 8 | 每轮最多注入条数 |
| `consolidateIntervalMin` | 10 | 后台巩固间隔（分钟） |
| `autoTopicRecall` | true | 自动话题召回 |
| `personaEvolution` | true | 人设成长 |
| `migrateLegacySessionScopes` | false | 是否把旧 QQ 会话文件并入工作区（不保证同回合可检索） |

## 数据与隐私

- 默认数据根：`$DSH_HOME/biomimetic-memory`；
- 只镜像人类输入与助手可见回复，dsh 注入的运行时上下文会被过滤；
- 记忆按工作区 key + persona 槽位隔离；
- `forget` 会 tombstone 整个工作区并删除镜像；`purgeBackups` 清理本机备份；
- 除模型调用与可选 embedding 端点外无外发请求；日志默认不回显正文。

详见 [docs/PRIVACY.md](./docs/PRIVACY.md)。

## 性能（本机实测）

| 指标 | 结果 |
|---|---|
| 召回延迟（20 次） | mean 115 ms / p50 129 ms / p95 216 ms |
| 注入量 | 55–132 tokens（默认预算 900） |
| 单测 | 引擎 300/300；BETA1 源 356/356 |

## 已知限制

- 新工作区首次检索可能有一次 `degraded / full-rebuild-pending`，插件会自动 rebuild 并重试；
- Embedding 未配置时为关键词/BM25 检索；
- 成长判定异步执行，短命 headless 进程可能在完成前退出；
- 旧 QQ Agent 会话数据默认不迁移；
- 目标 dsh 0.2.2-rc.3，升级 dsh 后需回归 slot/console 路由。

## 目录结构

```text
lib/         DSH 宿主桥、工具、控制台 API、客户端（含成长页/侧栏入口）
engine/      仿生记忆引擎（QQ Agent 1.6.8.577 + dsh 适配补丁）
docs/        PRIVACY / BETA-CHECKLIST / Release notes / M0–M5 状态
```

## 开发与测试

```bash
cd engine
node --test --test-force-exit test/*.test.js   # 300 用例
```

## License 与署名

本仓库以 **MIT** 发布（见 [LICENSE](./LICENSE)）。

- `engine/` 来自 **QQ Agent Biomimetic Memory 1.6.8.577**（build `DEV227_WT_HANGAR_REPLICA_BETA1`，作者 甘城なつきのnachoneko）；上游许可原文见 [UPSTREAM-LICENSE.txt](./UPSTREAM-LICENSE.txt)，其再分发由权利人授权。
- `lib/`（DSH 桥、工具、控制台、客户端）与移植适配为本项目新增。
