# Modeled SQL：开源能力调研与复用边界

研究日期：2026-09-26。本文只使用项目官方 GitHub 仓库或其仓库内文档；没有安装依赖、连接外部服务或修改运行时代码。

## 结论

**不需要、也不应该继续用“多加一条 prompt / guard”来逐个修补 Modeled SQL 的所有失败。** 但也没有一个开源模块能无损替换 ODA 的 T-Box 公共 Model / Property / Link 映射，或取代 ODA 的 snapshot-pinned A-Box 执行授权。

开源生态已经覆盖了其中的大部分低层或相邻能力：语义层建模和 join 规划（Wren、Cube、MetricFlow、Malloy），SQL AST 解析、规范化和静态列验证（SQLGlot），以及受约束生成（PICARD、Guidance / llguidance）。ODA 已直接依赖 SQLGlot。真正仍需由 ODA 保有的是把这些能力组合为一个可审计的契约：**什么是公开业务语义、哪些 Link 可以导航、某次静态预检究竟授权哪次有界执行，以及 T-Box 快照变化时如何失效。**

因此，下一次优化不应是再找一个“更聪明的 SQL parser”，而应将预检的产物从 Agent 重复提交的参数，升级为服务端签发、不可伪造的执行授权；再把多实体分析从自由 SQL 写作尽可能前移成结构化计划。这两项是 ODA 自己的小而深的边界，不存在合理的一键替代品。

## 与 ODA 问题的对应关系

| ODA 需要的能力 | 可借鉴项目 | 已有 / 可复用的部分 | 不能外包的部分 |
| --- | --- | --- | --- |
| 公共语义模型、关系、指标 | Wren、Cube、MetricFlow、Malloy | 声明式模型、join / 指标编译、语义查询语言设计 | ODA 的 Object Type / public Property / canonical Link / Action / Rule、绑定 PostgreSQL A-Box 的 T-Box 快照 |
| Modeled SQL 的语法、作用域、规范化 | SQLGlot；Calcite | AST、标识符规范化、表列资格化、类型 / scope 验证的设计 | 业务可见性、Link 合法性、T-Box 到物理关系的重写、执行预算 |
| LLM 只产出合法形状 | PICARD、Guidance / llguidance | token 级 CFG / JSON Schema 约束、结构化计划输出 | 基于当前 T-Box 的动态可见 Model / Property / Link 集合，以及问题语义正确性 |
| “预检后只执行同一查询” | 没有发现可直接嵌入的开源产品 | 各项目普遍先编译 / dry-plan 再运行的思路 | ODA 的 schema_ver、参数、预算、租户和审计边界；这是应用级 capability，不是 SQL parser 功能 |

当前 ODA 已使用 SQLGlot，并且已有 `SemanticCatalog`、严格的 Modeled SQL 验证和物理重写。因此，引入另一个 SQL parser 基本只会叠加两套 AST 语义；SQLGlot 更适合作为持续复用的底层。

## 值得认真评估的项目

### 1. WrenAI：最接近的“受治理 Text-to-SQL”参考实现

Wren 将模型、指标和关系放在 MDL 中；模型显式声明物理表或 `ref_sql`、暴露列、主键和关系，未暴露列对客户端不可见。其 README 还明确描述了“先按语义层规划、dry-plan 验证、再执行”的 Text-to-SQL 路径，并将确认过的自然语言 / SQL 对作为版本控制的知识输入。[Wren README][wren-readme] [MDL reference][wren-mdl]

这与 ODA 的 public Property、Link、recipe、预检流程最相似，尤其适合做两件事：

1. **作为产品与评估参照。** 选 Berka / BIRD financial 的一个小子集，平行建一个 MDL，比较多实体问题的可执行率、错误类型和 authoring 成本。
2. **借鉴其模型与上下文分层。** 将“确认过的问题—计划—查询”作为可审查资产，而不是把全部成功归因于临时 prompt。

不建议直接替换 ODA：MDL 只有模型、列、关系和指标，不能表达 ODA 的 Action 生命周期、T-Box snapshot、canonical inverse Link、Rule 的现有含义或 ODA 的 API 契约。接入其引擎也会把 ODA 的查询执行边界改成另一个服务和另一套建模源，属于架构迁移，而非修复 #119 一类问题。

### 2. dbt MetricFlow：多跳指标 / 维度规划的设计参照

MetricFlow 把 metric 请求编译为 dataflow query plan，再优化并翻译为引擎 SQL；官方 README 明确列出 multi-hop joins、ratio / expression / cumulative metric 与时间粒度等能力。[MetricFlow README][metricflow]

它最有价值的是“先构造可检查的计划，再生成 SQL”的方向，可为 ODA 的 `get_modeled_sql_recipe` 后续演进提供测试语料和 planner 设计参考。它的中心抽象是**命名指标**，不是让 Agent 查询任意公共 Property 的通用 Modeled SQL；因此不应把它当作 ODA compiler 的替代品。当前版本许可为 Apache-2.0，但仍需在任何代码复用前固定版本和核对依赖边界。[MetricFlow license history][metricflow]

### 3. Cube 与 Malloy：成熟语义查询面，但属于替换式产品选择

Cube 把 metrics、dimensions、joins 和 access rules 一次定义后经 SQL / REST / GraphQL 提供给 BI 和 Agent。[Cube README][cube] Malloy 则定义语义模型和查询语言并编译到现有仓库 SQL；其开源 Publisher 可经 REST / MCP 服务模型。[Malloy README][malloy]

二者都可以减少“从物理表临时猜 join”的问题，但代价是将 ODA 的 Modeled SQL / T-Box authoring 改成 Cube schema 或 Malloy DSL，并额外运行其服务器或 Node 运行时。它们适合在 ODA 的目标转为“通用 BI semantic layer”时评估，不适合为了改善某个 Agent retry 直接嵌入。

### 4. SQLGlot：应继续作为 ODA 唯一的 SQL AST 基础

SQLGlot 的 `qualify` 可用给定 schema 规范化表和列、展开别名 / 星号并验证列资格；其输出可稳定地生成规范 SQL。[SQLGlot qualify][sqlglot]

ODA 已有此依赖，因而最有性价比的复用不是新增库，而是把**服务端验证后的 canonical AST / canonical SQL**作为预检记录的输入。这里需注意：SQLGlot 的 `schema` 只是表列与类型；将 T-Box 的公开 Model / Property 投影给它可以帮助发现名称和 scope 错误，却不能让它知道 Link 是否是 canonical、某个 Property 是否 internal，或是否允许该分析路径。

Apache Calcite 的 `SqlValidator` 则展示了更重型的 namespace / scope / catalog 验证架构。[Calcite SqlValidator][calcite] 它是 Java 生态的一套规划器；为 Python ODA 引入 JVM、RelNode 和 adapter 层的成本远大于收益，适合阅读设计而非近期开源依赖。

### 5. PICARD、Guidance / llguidance：只能约束形状，不能保证业务正确

PICARD 是对 token 自回归解码进行增量 SQL 解析约束的研究实现，面向经过训练的 text-to-SQL 模型。[PICARD README][picard] Guidance 和 llguidance 支持从 CFG / JSON Schema 产生结构化输出约束；llguidance 计算 token mask 来保留可通向合法语句的 token。[Guidance README][guidance] [llguidance README][llguidance]

对当前以远程 chat tool-call 驱动的 ODA Agent，通常拿不到逐 token logits，不能直接把 PICARD / llguidance 插进模型调用链。即使能接入，它们也只保证 SQL 或 JSON 的结构合法，不能保证 `Client.region` 是 public、`loan` 到 `district` 使用了合法 Link，或问题所需的分母没有遗漏。

可复用的模式是：让模型生成一个严格 JSON `AnalyticalPlan`（根 Model、所需公共 Properties、Link 路径、过滤、聚合、分组、排序、限制），由 ODA 根据 catalog 编译 Modeled SQL。JSON Schema 负责字段形状；catalog validator 负责候选值和 join；问题语义仍由 Agent 和评估集检验。这个方向需要产品设计，不应在没有 spec 的情况下直接引入 constrained-decoding 依赖。

## 对当前“修到无止境”的判断

近期 BIRD 的现象至少有三类，不能混成“Modeled SQL 引擎不够好”：

| 类别 | 例子 | 应对面 |
| --- | --- | --- |
| Agent 回合 / 状态机问题 | 最后一轮才完成预检，或 #119 中预检和 execute 的 schema 版本字段不一致 | Demo Agent 的 capability 状态机和 telemetry |
| 结构生成问题 | 使用 internal Property、无 alias 投影、缺少公开 Link 路径 | 结构化计划、catalog 校验、recipe 和小范围作者指导 |
| 业务语义问题 | SQL 能跑，但分母、时间口径、客户粒度或排序口径与 gold 不同 | BIRD 结果等价评估、问题澄清、领域 Rule / 指标定义 |

前两类可以工程化地缩小，第三类不可能由 SQL parser 或语法约束自动消除。若每一种失败都在 Agent runner 新增一个特殊 guard，会产生与数据集样本强耦合的状态机；这正是应停止的方向。

## 建议的投入顺序

1. **先把预检改为 capability token，而非继续比较 Agent 重发的原始 arguments。** `query_abox(mode=validate)` 应由服务返回短期、snapshot / canonical AST / bound parameters / query budget 绑定的 `preflight_id`；`execute` 只能携带该 ID。服务端再核验 TTL、租户、schema_ver 与预算。#119 的“同一 SQL 两次 validate，版本字段省略方式不同”将自然变为第二次预检覆盖或产生新 token，而不是由 runner 猜测哪一份参数才是权威。这个 token 仍由 ODA 实现，因为它是运行时授权和审计边界。
2. **为评估报告补 state-machine telemetry。** 至少记录 `preflight_validated`、`preflight_extension_offered`、`execute_authorized`、`execute_guarded`、`backend_execution_failed` 和终态。没有这些字段，单次 Agent 波动无法区分守卫收益与模型策略变化。
3. **用 Wren / MetricFlow 做一周以内的可抛弃比较实验，不做生产接入。** 只取 BIRD financial 的一组多实体题，固定模型、prompt、数据和运行次数。若其语义模型显著降低结构错误，再决定是否设计 ODA 的 `AnalyticalPlan` / metric 原语；否则不迁移架构。
4. **在有明确问题集后，再为复杂分析设计 `AnalyticalPlan`。** 先限定 aggregate、segment、top-N、time comparison 的子集；保留自由 Modeled SQL 作为可验证的低层 escape hatch。成功标准应是跨多次 BIRD 运行的候选执行率、等价率、每题 token / tool-call 预算和 guard-rejection 率，而不是新增了多少 prompt 规则。

第 1、2 项是小范围 ODA 工程；第 3 项是选型证据；第 4 项才是需要走 `/grill-with-docs` → `/to-spec` 的产品演进。它们能让后续修复有清晰落点，而不是无止境地修 Modeled SQL 文本。

## 官方来源

[wren-readme]: https://github.com/Canner/WrenAI
[wren-mdl]: https://github.com/Canner/WrenAI/blob/main/docs/core/reference/mdl.md
[metricflow]: https://github.com/dbt-labs/metricflow
[cube]: https://github.com/cube-js/cube
[malloy]: https://github.com/malloydata/malloy
[sqlglot]: https://github.com/tobymao/sqlglot/blob/main/sqlglot/optimizer/qualify.py
[calcite]: https://github.com/apache/calcite/blob/main/core/src/main/java/org/apache/calcite/sql/validate/SqlValidator.java
[picard]: https://github.com/ServiceNow/picard
[guidance]: https://github.com/guidance-ai/guidance
[llguidance]: https://github.com/guidance-ai/llguidance
