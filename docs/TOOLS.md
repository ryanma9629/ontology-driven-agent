# ontology-driven-agent — Agent 工具参考（13 个工具契约）

> Agent 与本体交互的全部能力。三通道一致：REST（`POST /tools/<name>`）、
> MCP（同名工具）、Demo Agent（`TOOL_SPECS`）。错误统一走信封
> `{ok, data}` / `{ok:false, error:{code, message, hint, details}}`。
> 示例均取自 Chinook 示例库的真实输出。

---

## 总览

| # | 工具 | 一句话功能 | 分类 |
|---|---|---|---|
| 1 | `recall_ontology` | 概念发现（精确 + 语义混合召回） | 发现 |
| 2 | `ontology_domains` | 域索引 | 发现 |
| 3 | `expand` | 概念完整定义 | 理解 |
| 4 | `relate` | 两概念间链接路径 | 理解 |
| 5 | `property_values` | 属性取值分布 | 数据窥探 |
| 6 | `sample` | 实例抽样 | 数据窥探 |
| 7 | `plan_query` | 意图 → 校验过的候选 DSL | 规划 |
| 8 | `query_ontology` | 执行 DSL 查询 | 执行 |
| 9 | `verify` | 断言独立验证 | 验证 |
| 10 | `property_lookup` | 属性反查（哪个概念含该字段） | 探索 |
| 11 | `list_concepts` | 域下概念全览 | 探索 |
| 12 | `column_stats` | 数据形状统计（空值/唯一/极值/均值） | 探索 |
| 13 | `invoke_action` | 执行动作（审批/审计/幂等/dry-run） | 动作 |

---

## 1. recall_ontology — 概念发现

**功能**：给定一段自然语言，返回相关对象类型（概念卡）。混合召回：
精确匹配（名称 + 别名，排名最高）＋ pgvector 语义相似。这是 Agent 的
**唯一发现原语**（ADR-0007）。

**输入**：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `query` | string | ✅ | 查找的内容 |
| `top_k` | integer | — | 候选数（默认 8，上限 16） |
| `domain` | string | — | 按域过滤 |
| `threshold` | number | — | 语义相似度阈值（默认 0.4） |
| `token_budget` | integer | — | 结果 token 预算（默认 2000） |

**输出**：`{cards: [{name, domain, description, properties, links, actions, score}], exact_matches}`

```jsonc
// 请求
{"query": "billing documents", "top_k": 2}
// 响应
{
  "cards": [{
    "name": "Invoice", "domain": "sales",
    "description": "A bill for a customer's purchases.",
    "properties": {"invoice_date": "datetime", "total": "decimal", "..."},
    "links": {"customer": {"target": "Customer", "cardinality": "N:1"}, "..."},
    "actions": {"apply_percent_discount": "...", "top_countries_by_spend": "..."},
    "score": 0.459
  }],
  "exact_matches": 0
}
```

---

## 2. ontology_domains — 域索引

**功能**：列出本体的域（名称 + 描述），让 Agent 快速了解本体覆盖的业务范围。

**输入**：无。

**输出**：`{domains: [{name, description}]}`

```jsonc
{"domains": [
  {"name": "catalog", "description": "The music catalog: artists, albums, tracks, genres, formats."},
  {"name": "sales",   "description": "Customers, invoices, and line items."},
  {"name": "support", "description": "Employees and the customer support hierarchy."}
]}
```

---

## 3. expand — 概念完整定义

**功能**：返回对象类型的完整定义：属性（类型/来源/描述/取值约束）、
出链/入链、可用动作、实例行数。写查询前先 expand 拿细节。

**输入**：`concept`（string，对象类型名）。

**输出**：`{concept: {description, domain, aliases, source, key, properties: {...}, links: {...}, incoming_links, actions, row_count}}`

```jsonc
// 请求
{"concept": "Invoice"}
// 响应（节选）
{
  "concept": {
    "description": "A bill for a customer's purchases.",
    "domain": "sales", "aliases": ["bill", "statement"],
    "source": "invoice", "key": "invoice_id",
    "properties": {
      "total": {"type": "decimal", "source": null, "description": "Total billed.", "aliases": [], "values": null},
      "...": {}
    },
    "links": {...}, "incoming_links": {...}, "actions": {...},
    "row_count": 412
  }
}
```

---

## 4. relate — 链接路径

**功能**：发现两个概念之间如何通过对象类型连接（最短路径，最多 20 条、
深度 ≤4），每条含逐跳链接、方向、基数与行数。

**输入**：`concept_a`、`concept_b`（string）。

**输出**：`{paths: [{concepts: [..], hops: [{link, from, to, direction, cardinality, count}], summary}]}`

```jsonc
// 请求
{"concept_a": "Customer", "concept_b": "Genre"}
// 响应（节选）
{
  "paths": [{
    "concepts": ["Customer", "Invoice", "InvoiceLine", "Track", "Genre"],
    "hops": [
      {"link": "invoices", "from": "Customer", "to": "Invoice", "direction": "forward", "cardinality": "1:N", "count": 412},
      {"link": "genre", "from": "Track", "to": "Genre", "direction": "forward", "cardinality": "N:1", "count": 25}
    ],
    "summary": "Customer -[invoices]--> Invoice -[lines]--> InvoiceLine -[invoice_lines]-<- Track -[genre]--> Genre"
  }]
}
```

---

## 5. property_values — 属性值域

**功能**：属性的实际取值（带计数）；省略 `property` 时列出全部标量属性
的取值。写 `where`/`group_by` 前先看真实值，绝不猜枚举。

**输入**：`concept`（✅）、`property`（string，可选）、`limit`（integer，可选）。

**输出**：`{values: [{value, count}]}`

```jsonc
// 请求
{"concept": "Genre", "property": "name", "limit": 3}
// 响应
{"values": [
  {"value": "TV Shows", "count": 1},
  {"value": "Latin", "count": 1},
  {"value": "Heavy Metal", "count": 1}
]}
```

---

## 6. sample — 实例抽样

**功能**：返回概念的几条真实实例（默认投影），查看数据形状与示例值。

**输入**：`concept`（✅）、`limit`（integer，可选）。

**输出**：`{items: [row...]}`

```jsonc
// 请求
{"concept": "Track", "limit": 2}
// 响应（节选）
{"items": [
  {"track_id": 4, "name": "Restless and Wild", "composer": "...", "milliseconds": 252051, "unit_price": "0.99", "is_free": false},
  {"track_id": 5, "name": "Princess of the Dawn", "...": ""}
]}
```

---

## 7. plan_query — 意图编译

**功能**：把自然语言意图编译成**校验过**的候选 DSL 查询（服务端解析概念/
路径/属性并校验语法，保证可解析、通常可执行）。审阅候选后执行，而非
手写 DSL。无法编译时返回 `cannot_plan: {reason, suggestion}`。

**输入**：`intent`（✅，string）、`hints`（object，可选：
`{concepts, path, group_by, aggregate, filter, top_n, order_by, limit}`）。

**输出**：`{candidates: [{dsl, rationale, confidence}]}`

```jsonc
// 请求
{"intent": "total sales per country",
 "hints": {"concepts": ["Invoice"], "group_by": ["billing_country"]}}
// 响应（节选）
{"candidates": [
  {"dsl": {"select": "Invoice", "group_by": ["billing_country"],
           "aggregate": [{"function": "count"}], "limit": 20},
   "rationale": "concepts=['Invoice']; path=['Invoice']; measure=count",
   "confidence": 0.6},
  {"dsl": { /* 同查询，order_by count desc */ }, "confidence": 0.6}
]}
```

---

## 8. query_ontology — 执行查询

**功能**：执行 DSL 查询取实例：过滤、排序、分页（`cursor`）、单层遍历、
聚合（`group_by` + sum/avg/count/min/max/median + `having`）、top-N；
`digest` 给结果摘要；`include_refs` 给行级归因引用。

**DSL 字段**：`select` / `where` / `traverse` / `project` / `group_by` /
`aggregate` / `having` / `top_n` / `order_by` / `limit` / `offset`。

**输入**：`query`（✅，DSL 对象）、`cursor`（string）、`digest`（bool，默认 true）、
`include_refs`（bool，默认 false）。

**输出**：`{items, truncated, next_cursor, digest?}`；`include_refs` 时行级
带 `ref: {row_key, fingerprint, schema_ver}`，聚合退化为结果级 `ref`。

```jsonc
// 请求（普通查询）
{"query": {"select": "Invoice", "limit": 2, "project": ["total", "billing_country"]}}
// 响应
{
  "items": [
    {"total": "1.98", "billing_country": "Germany"},
    {"total": "3.96", "billing_country": "Norway"}
  ],
  "truncated": true, "next_cursor": "2",
  "digest": {"shape": {"rows": 2, "columns": 2, "truncated": true}, "preview": [...], "distributions": {}}
}

// 请求（聚合 + 排序）
{"query": {"select": "InvoiceLine", "group_by": ["track.genre.name"],
           "aggregate": [{"function": "sum", "property": "quantity", "alias": "sold"}],
           "order_by": [{"property": "sold", "direction": "desc"}], "limit": 2}}
// 响应 items
[{"track.genre.name": "Rock", "sold": 835}, {"track.genre.name": "Latin", "sold": 386}]

// 请求（归因引用）
{"query": {"select": "Track", "limit": 1, "project": ["name"]}, "include_refs": true}
// 响应 items
[{"name": "Restless and Wild",
  "ref": {"fingerprint": "4b422f1d8fa378cc",
          "schema_ver": "6ec5e18a12b841b30b5a9ae23f3966175...",
          "row_key": 4}}]
```

---

## 9. verify — 断言验证

**功能**：**独立重跑**一条查询，逐条核对断言（`= ≠ > < ≥ ≤ ≈`，可带容差、
按行锚定），返回逐条判定——防止 Agent 对自己的读数自证。

**输入**：`query`（DSL 对象）、`claims`（数组，每条
`{path, op, value, tolerance?, where?}`）。

**输出**：`{claims: [{path, verdict, claimed, actual, reason, diff}], all_true}`

```jsonc
// 请求
{"query": {"select": "Invoice", "limit": 1, "project": ["total"]},
 "claims": [{"path": "total", "op": "=", "value": 1.98}]}
// 响应
{"claims": [{"path": "total", "verdict": "true", "claimed": 1.98,
             "actual": "1.98", "reason": "= 1.98", "diff": 0.0}],
 "all_true": true}
```

---

## 10. invoke_action — 执行动作

**功能**：对实例执行动作：
- **SQL 读**：直接执行，返回行。
- **SQL 写**：审批门控（ADR-0006）+ savepoint 审计 + 幂等键去重。
- **HTTP**：按 T-Box 配置调用 URL（auth/headers/body），写类同样审批。
- **`dry_run`**：SQL 写事务回滚预览（行数/预览行，零副作用）；HTTP 返回
  将发出的请求，不发真实请求；不创建审批/审计。

**输入**：`concept`（✅）、`action`（✅）、`key`（✅ 实例主键）、`args`（object）、
`idempotency_key`（string）、`dry_run`（bool）。

**输出**：
- 读/写成功：`{rows: [...]}` 或 `{rowcount, idempotency_key}`
- HTTP：`{status, body, idempotency_key}`
- dry-run：`{dry_run: true, would_change, rowcount?, preview_rows?, request?}`

```jsonc
// 请求（只读动作）
{"concept": "Customer", "action": "lookup_invoices", "key": 1}
// 响应（节选）
{"rows": [{"invoice_id": 382, "invoice_date": "2025-08-07 00:00:00", "total": "8.91"}, "..."]}

// 请求（写动作 dry-run 预览）
{"concept": "Track", "action": "set_unit_price", "key": 1,
 "args": {"unit_price": 1.29}, "dry_run": true}
// 响应
{"dry_run": true, "would_change": true, "rowcount": 1,
 "preview_rows": [], "summary": {"rows": "0", "rowcount": "1"}}
```

---

## 11. property_lookup — 属性反查

**功能**：T-Box 反向索引——给定属性名，返回所有声明该属性的对象类型（含类型与描述）。回答"哪个概念有 `total` 字段"无需逐个 expand。

**输入**：`property`（✅ string）。

**输出**：`{concepts: [{concept, domain, type, description}]}`

```jsonc
// 请求
{"property": "total"}
// 响应
{"concepts": [
  {"concept": "Invoice", "domain": "sales", "type": "decimal",
   "description": "Total amount billed."}
]}
```

---

## 12. list_concepts — 概念全览

**功能**：列出全部对象类型（可按域过滤），每个带一句话描述。补充 `ontology_domains`（域清单 → 域内概念）。

**输入**：`domain`（string，可选）。

**输出**：`{concepts: [{name, domain, description}]}`

```jsonc
// 请求
{"domain": "sales"}
// 响应
{"concepts": [
  {"name": "Customer", "domain": "sales", "description": "A person or company that buys music."},
  {"name": "Invoice", "domain": "sales", "description": "A bill for a customer's purchases."}
]}
```

---

## 13. column_stats — 数据形状统计

**功能**：概念属性的形状统计：行数、非空数、唯一值数、空值率，数值列另给 min/max/avg。写过滤/分组前先看字段覆盖与取值范围。

**输入**：`concept`（✅）、`property`（string，可选——省略则统计全部直接属性 + 实例 key）。

**输出**：单属性 `{concept, property, type, rows, non_null, distinct, null_rate, min?, max?, avg?}`；全量 `{concept, rows, columns: [...]}`

```jsonc
// 请求
{"concept": "Track", "property": "unit_price"}
// 响应
{"concept": "Track", "property": "unit_price", "type": "decimal",
 "rows": 3503, "non_null": 3503, "distinct": 3, "null_rate": 0.0,
 "min": 0.99, "max": 1.99, "avg": 1.051}
```

---

## 附：常见错误码

| code | 含义 |
|---|---|
| `unknown_concept` | 概念/属性/动作不存在（查 recall_ontology / expand） |
| `validation_error` | 参数/DSL 非法（含缺失必填项） |
| `action_needs_approval` | 写动作待审批（`oda approvals approve <id>` 后带 approval_id 重试） |
| `query_too_expensive` | 查询超深/超限（简化或拆开） |
| `schema_drift` | 映射与数据库结构不一致（跑 `oda drift-check`） |
| `timeout` / `http_error` / `db_error` / `internal_error` / `not_found` | 超时 / HTTP 失败 / 数据库错误 / 内部错误 / 未找到 |

---

*基于当前实现（`TOOL_SPECS` + `OdaService`，13 个工具），示例为 Chinook 真实输出。*
