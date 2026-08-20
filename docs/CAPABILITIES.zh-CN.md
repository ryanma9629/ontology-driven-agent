# Ontoda — 能力与技术路径（中文版）

> 本体驱动的 Agent 服务。本文档与 [`CAPABILITIES.md`](CAPABILITIES.md) 内容一致，采用中文叙述（技术术语括注英文原名）。配套文档：[`SPEC.md`](SPEC.md)（产品规格）、[`adr/`](adr/)（决策记录）、[`CONTEXT.md`](../CONTEXT.md)（术语表）。

---

## 1. 一句话定位

把领域知识建模为**本体（T-Box）**，在运行时由 Agent 动态查询、按需注入上下文；T-Box 通过**投影式虚拟映射**绑定到既有 PostgreSQL 数据（A-Box）。Agent 以工具调用的方式发现概念、规划查询、执行数据访问与动作。产品形态是**与具体 Agent 无关的服务**（REST + MCP 双通道），另附一个参考 Demo Agent（命令行 / 全屏 TUI）。

---

## 2. 核心能力总览

| 能力域 | 能力 | 状态 |
|---|---|---|
| 本体建模 | T-Box YAML 定义（对象/属性/链接/动作）、结构校验器 | ✅ 已完成 |
| 数据映射 | 投影式虚拟映射（对象→表/视图/查询、属性→列/表达式、链接→外键/连接表/条件） | ✅ 已完成 |
| 查询 | JSON 查询 DSL：过滤、投影、遍历、聚合、每组前 N（top-N）、排序、分页 | ✅ 已完成 |
| 可信归因 | 答案级归因（行级引用 + 查询指纹 + schema 版本）、回答自检（✓/✗/~） | ✅ 已完成 |
| 交互质量 | 主动澄清（`[clarify]` 回合，意图不明时反问而非猜）、自动依据段（概念/查询/引用/自检） | ✅ 已完成 |
| 规划与执行 | `plan_task` 步骤骨架 + 同回合多个独立工具调用**并行执行**（≤4 并发，结果按序回填） | ✅ 已完成 |
| 动作完整化 | HTTP 动作执行（auth/headers/body 模板，复用审批/审计/幂等）+ dry-run 预览（SQL 回滚预览、HTTP 请求预览） | ✅ 已完成 |
| 自我进化 | 失败自愈（失败重试规则 + 错误模式报告 tool×error_code）；边界 ADR-0009：会话/用户记忆属 Agent，服务只保留语义质量记忆 | ✅ 已完成 |
| 语义召回 | 混合召回：精确匹配（名称+别名）优先，辅以向量余弦相似度 | ✅ 已完成 |
| Agent 工具 | 11 个工具契约（发现/规划/查询/验证/动作） | ✅ 已完成 |
| 动作安全 | 写动作审批流、审计记录、幂等键、权限策略 | ✅ 已完成 |
| 传输通道 | REST API（FastAPI）+ MCP（stdio / streamable-http） | ✅ 已完成 |
| 交互界面 | 参考 Demo Agent：Textual 全屏 TUI / 行式 REPL / 一次性问答 | ✅ 已完成 |
| 多租户 | API 密钥 → 租户隔离（各自的本体/数据源/策略） | ✅ 已完成 |
| 可观测性 | Prometheus 指标、OpenTelemetry 链路、结构化日志、分级追踪 | ✅ 已完成 |
| 反馈闭环 | 召回点赞/踩 → 别名建议；问题反复失败 → 补充只读动作建议 | ✅ 已完成 |
| 评测 | 召回黄金集评测（precision@k / recall@k，可挂 CI 门禁） | ✅ 已完成 |
| 版本化 | T-Box 快照 + 回收、schema 漂移检查 | ✅ 已完成 |

Chinook 示例本体：10 个对象类型、46 个属性、19 条链接、10 个动作、3 个域（覆盖全部 11 张表、43 个标量列，含自引用 `employee.reports_to` 与多对多连接表 `playlist_track`）。

---

## 3. 技术路径

### 3.1 总体架构（分层）

```
┌─ 交互层 ──────────────────────────────────────────────────┐
│  命令行 (ontoda) │ REST (FastAPI) │ MCP (stdio/http)       │
│  Textual 全屏 TUI / 行式 REPL（参考 Demo Agent）            │
├─ 服务编排层 ──────────────────────────────────────────────┤
│  OntodaService —— 统一实现并编排 11 个工具契约              │
├─ 查询层 ──────────────────────────────────────────────────┤
│  查询 DSL 校验 → SQL 重写（以 SQLAlchemy Core 作 SQL 语法树）│
│  → 执行器（分页/聚合/遍历）                                 │
├─ 召回层 ──────────────────────────────────────────────────┤
│  混合召回索引（精确 + 语义）＋ 可插拔嵌入器                   │
├─ 本体层 ──────────────────────────────────────────────────┤
│  T-Box 模型 / 加载 / 校验 ＋ 投影映射解析                    │
├─ 数据层 ──────────────────────────────────────────────────┤
│  PostgreSQL（A-Box 实例数据）＋ pgvector（语义向量索引）      │
└───────────────────────────────────────────────────────────┘
横切能力：多租户 / 安全与审计 / 可观测性 / 反馈闭环 / 评测 / 快照
```

核心不变量：**Agent 只能通过工具契约与本体交互；召回是唯一的发现原语（决策记录 0007），不做自动注入**——由模型自己决定何时检索本体。

### 3.2 本体层：T-Box 与虚拟映射

- **模型**（`tbox/model.py`）：对象类型（Object Type，帕斯卡命名）、属性/链接/动作（下划线命名），支持表达式属性（如 `full_name`、`is_free`）与别名。
- **校验**（`tbox/loader.py` + `ontoda validate` 命令）：结构校验、引用完整性（链接两端概念必须存在）、命名规范检查。
- **映射模型**（决策记录 0001 / 0004）：对象 → 表/视图/原生查询；属性 → 列/JSON 路径/表达式；链接 → 外键（一对多/多对一）/ 连接表（多对多）/ 条件；`key` 定义实例标识（默认 `id`）。A-Box 保持原样，**零迁移**——映射是"虚"的，不改动用户表结构。

### 3.3 查询层：DSL → SQL 重写 → 执行

- **DSL**（`query/dsl.py`，规格 §6）：`select / where / traverse / project / group_by / aggregate / having / top_n / order_by / limit / offset`；聚合函数 `sum/avg/count/min/max/median`（支持 `distinct` 去重）；`top_n` 语义为"每组前 N 条"。
- **SQL 重写**（`query/rewrite.py`）：以 **SQLAlchemy Core 作为 SQL 语法树**（不手拼 SQL 字符串），`sa.table()` + `literal_column`，显式别名命名（`{来源}_{序号}`）规避自动别名的占位符缺陷；`resolve_path` 负责点路径（如 `customer.country`）解析；遍历深度上限 `MAX_DEPTH=4`。
- **执行**（`query/executor.py`）：`limit+1` 截断检测、游标分页（`next_cursor`）、扁平/嵌套结果整形、一对多/多对多遍历以 N+1 后续查询返回列表、聚合 `top_n` 用 ROW_NUMBER 双层查询、`median` 实现。
- **防护**：语句超时（默认 5000 毫秒 → `timeout` 错误）、行数/代价防护（`query_too_expensive`）、结果摘要（形状/预览/分布）。
- **SQLSTATE 映射**：`42P01/42703 → schema_drift`（结构漂移）、`57014 → timeout`（超时）。

### 3.4 召回层：混合召回（仅本体，决策记录 0002）

- **精确匹配**（名称 + 别名，仅此词汇表）排名**高于**语义结果——防止查询词恰好是链接名时抢占首位。
- **语义匹配**：pgvector 余弦相似度；阈值 0.4、上下文预算 2000 token、结果硬上限 16 条。
- **嵌入器可插拔**（`recall/factory.py`）：默认 OpenAI 兼容 HTTP 嵌入器（`qwen3.7-text-embedding`，向量维度自动探测）；`hash` 模式为确定性本地嵌入器（用于离线测试）。
- **索引管理**（`recall/index.py`）：快照化索引表；切换嵌入器或维度不匹配时自动重建。

### 3.5 服务编排层：11 个工具契约

`OntodaService` 统一实现（`service.py`），REST / MCP / Demo 共用同一套语义：

| # | 工具 | 作用 | 关键实现 |
|---|---|---|---|
| 1 | `recall_ontology` | 概念发现（精确 + 语义） | §3.4 混合召回，返回概念卡（名称/分数/描述） |
| 2 | `expand` | 完整定义（属性/链接/入链/行数） | 遍历本体 + 行数统计 |
| 3 | `relate` | 两概念间最短链接链 | 双向深度优先搜索，路径深度 ≤4、最多 20 条 |
| 4 | `property_values` | 属性值域（带计数） | SQL 分组取值域查询 |
| 5 | `sample` | 实例数据形状窥探 | 取前 N 行抽样 |
| 6 | `plan_query` | 意图 → 校验过的候选 DSL | 关键词/词法分类 + 候选生成，全部须通过 `Query.model_validate` 校验 |
| 7 | `query_ontology` | 执行查询（可带摘要、行级归因引用） | §3.3 全链路；`include_refs` 时每行附 `{row_key, fingerprint, schema_ver}` |
| 8 | `verify` | 断言验证（等于/不等/大于/小于/约等于） | 独立重跑查询再比对（Decimal 精度、容差） |
| 9 | `plan_task` | 目标 → 任务计划（分析/断言/查询/未知） | 词边界正则分类 + 步骤骨架 |
| 10 | `invoke_action` | 执行有权限的动作 | §3.6 |
| 11 | `ontology_domains` | 域索引 | 按域聚合概念清单 |

**错误信封**：`{ok, data}` 成功 / `{ok:false, error:{code, message, hint, details}}` 失败；错误码：参数校验错误（validation_error）、未知概念（unknown_concept）、结构漂移（schema_drift）、权限拒绝（permission_denied）、动作待审批（action_needs_approval）、查询代价过高（query_too_expensive）、未找到（not_found）、数据库错误（db_error）、超时（timeout）、内部错误（internal_error）。

### 3.6 动作与安全（决策记录 0006）

- **动作类型**：SQL 写（插入/更新/删除）+ 表达式动作；HTTP 动作仅保留接口定义（调用时拒绝，属规格 §14 范围外）。
- **审批流**：写动作默认进入审批（`ontoda approvals list|approve|deny` 管理），未批准返回 `action_needs_approval`。
- **审计**：每次执行经 savepoint 记录结果与失败原因（审计表持久化，可追溯）。
- **幂等**：客户端携带幂等键，重复提交不重复执行。
- **权限**：租户级写策略（允许 / 拒绝 / 需审批）。

### 3.7 传输与交互层

- **REST**（`api/app.py`）：FastAPI；API 密钥认证（多租户时按租户校验）；`GET /metrics`（Prometheus 文本格式）；结构化 JSON 请求日志；统一错误信封（`api/envelope.py`）。
- **MCP**（`api/mcp.py`）：FastMCP（`mcp<2`），支持 stdio 与 streamable-http 两种传输；stdio 信任本地进程，HTTP 传输继承 REST API 密钥。
- **参考 Demo Agent**（`demo.py` + `tui.py`）：
  - 拉取式（pull-based）循环：系统提示词规定工作流（召回 → 展开 → 规划 → 查询 → 回答），11 个工具全量注册，多轮上下文保持（`Conversation`），带收敛收尾、失败重试记录。
  - 聊天后端：任意 OpenAI 兼容 `/chat/completions` 接口（默认阿里云 MaaS，`qwen3.7-plus`）。
  - **Textual 全屏 TUI**（交互式终端下自动启用）：Markdown 对话区 + 彩色追踪面板（工具调用/查询/LLM 消息结构化渲染、JSON 语法高亮）+ 底部输入框；非交互终端退化为行式 REPL；`--question` 一次性问答。
  - 中文输入兼容：在 iTerm2 上自动禁用 kitty 键盘协议（规避 iTerm2 对输入法上屏的 CSI-u 编码缺陷，避免中文变成"空格和数字"）。

### 3.8 横切能力

- **多租户**（`tenants.py`）：`ONTODA_TENANTS=tenants.yaml`，每租户独立本体 / 数据源 / API 密钥 / 写策略；`TenantRegistry` 按密钥解析租户服务实例。
- **可观测性**：Prometheus 指标（每工具计数/耗时）、OpenTelemetry 链路（`ONTODA_OTEL_ENDPOINT`，OTLP/HTTP）、结构化 JSON 日志；命令行分级追踪 `-v / -vv / -vvv`（摘要 / 完整结果 / 原始 LLM 报文与字面 SQL）。
- **反馈闭环**（`feedback.py`）：`POST /feedback/recall` 点赞/踩 → 报告生成候选别名；问题反复失败 → 建议补充只读动作 / SQL 视图。
- **评测**（`eval.py`）：`ontoda eval-recall` 命令，黄金集 precision@k / recall@k，可设 CI 门禁。
- **快照与漂移**：`ontoda index` 建立快照索引、`ontoda snapshots list|gc` 按年龄回收；`ontoda drift-check` 比对映射与 `information_schema`，查询期以 `schema_drift` 兜底。

---

## 4. 关键技术决策（ADR）

| 决策记录 | 决策 | 一句话理由 |
|---|---|---|
| 0001 | 虚拟映射到既有库，不迁移 A-Box | 零侵入接入真实数据 |
| 0002 | 召回只检索本体（T-Box），查询才触达实例数据（A-Box） | 上下文注入可控、成本可控 |
| 0003 | 不用 RDF / 图数据库 / 推理机 | 自定义类型模型贴合关系库，避免推理膨胀 |
| 0004 | 投影式映射（对象→表/视图/查询） | 一张业务表可投影出多个对象视角 |
| 0005 | 版本化 T-Box 快照 | 映射/索引与数据版本解耦 |
| 0006 | 动作安全三件套：审批 + 审计 + 幂等 | 写操作可治理、可追溯 |
| 0007 | 召回是唯一发现原语，不做自动注入 | Agent 自主决定上下文，保持可解释 |
| 0008 | 产品形态为 Agent 无关的服务 | 一套能力同时服务 REST / MCP / 任意 Agent |

---

## 5. 技术栈

| 层 | 选型 |
|---|---|
| 语言 / 构建 | Python ≥ 3.12，uv（`pyproject.toml` + `uv.lock`） |
| 数据 | PostgreSQL（psycopg 3）+ pgvector |
| 查询 | SQLAlchemy Core（作为 SQL 语法树） |
| REST | FastAPI + uvicorn |
| MCP | FastMCP（`mcp<2`，1.29） |
| 校验 | pydantic v2 |
| TUI | Textual 8.2.8 + Rich（语法高亮、彩色日志） |
| 配置 | pydantic 模型 + `ontoda.config.yaml`（引擎/服务/Agent/TUI 全参数化），`ONTODA_<SECTION>_<KEY>` 环境变量覆盖 |
| 嵌入 / 聊天 | OpenAI 兼容 HTTP 客户端（httpx） |
| 可观测性 | Prometheus（指标）、OpenTelemetry OTLP/HTTP（链路） |
| 测试 | pytest（300 项） |

---

## 6. 代码模块地图

```
src/ontoda/
├── tbox/            本体模型 + YAML 加载/校验
├── query/           查询 DSL（dsl.py）→ SQL 重写（rewrite.py）→ 执行器（executor.py）
├── recall/          嵌入器协议（embed.py）/ HTTP 嵌入器（http_embedder.py）
│                    / 混合索引（index.py）/ 工厂（factory.py）
├── service.py       服务编排：11 个工具契约 + 动作/审批/审计/反馈
├── api/             REST（app.py）/ MCP（mcp.py）/ 错误信封（envelope.py）
├── cli.py           全部子命令入口
├── demo.py          参考 Demo Agent（工具循环、ChatClient、TracePrinter）
├── tui.py           Textual TUI（对话区 + 彩色追踪面板）
├── relate.py / plan.py / verify.py / digest.py / actions.py
├── snapshots.py / drift.py / tenants.py / feedback.py / eval.py
├── metrics.py / tracing.py / errors.py
```

---

## 7. 开发方法论与测试

- **严格测试驱动开发（TDD）**：先写失败测试，再实现；按功能点逐项推进（当前 300 项测试全绿）。
- **两类测试**：
  - 隔离测试（无需外部依赖）：httpx `MockTransport` 模拟 LLM/嵌入 HTTP；`HashEmbedder`（128 维）做确定性语义召回；Textual `AppTest` 驱动 TUI 断言。
  - 数据库集成测试：真实执行器/动作/快照测试打到 `ontoda-pg` 容器（Chinook 数据），容器不在线时自动跳过。
- **回归守护**：`test_consistency.py` 校验 Demo 工具参数与 MCP 工具 schema 一致，防止契约漂移。

---

## 8. 部署形态

- **Docker**：`Dockerfile` + `compose.yaml`；A-Box Postgres 保持外部（`docker compose up` 拉起服务与 API）。
- **本机**：`uv run ontoda demo|serve|mcp|...`。
- 测试数据库容器：`ontoda-pg`（`pgvector/pgvector:pg18`，端口 `127.0.0.1:55433`，库 `chinook`）。

---

## 9. 边界与后续方向

- **明确不在 v1 范围**（规格 §14）：HTTP 动作实际执行、RDF/图存储、自动上下文注入、流式输出（TUI 当前为等待提示，非流式）。
- **待办 / 候选**：SDK 兼容层（用户暂缓）、Docker 镜像的 `docker build` 实测、多租户会话态（快照回收目前按年龄）。

---

*基于当前实现状态生成（最近提交：TUI 中文输入修复、追踪面板格式化与着色）。*
