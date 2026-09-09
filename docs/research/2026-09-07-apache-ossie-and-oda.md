# Apache Ossie 与 ODA：关系与组件复用评估

研究日期：2026-09-07。

研究基线：ODA 本地提交 `c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2`；Apache Ossie `main` 提交 `146d2745c7dd3e434a7a83bc4e8881cc9a2154d1`（2026-09-06）。本文依据官方仓库、规范和源码，并进行了不连接数据库的本地兼容性实验。集成路径是建议，尚未实现或部署。

## 判断

**ODA 可以复用 Ossie，主要价值在语义模型的导入、导出和校验。适合把 ODA 做成能消费和产生 Ossie 文档的 Ontology Service，同时保留自己的 T-Box、Modeled SQL 和 Action 执行契约。**

两者有建模上的交集，也有不同职责：Ossie 标准化跨平台语义元数据；ODA 为 Agent 提供概念发现、A-Box 证据查询及受控 Action。Ossie 已有 ontology 规范和模型代码，不能只把它理解成 BI 指标格式；但其 ontology 模型也不等同于 ODA T-Box。当前并不存在“ODA 是 Ossie 的实现”或“接入 Ossie 就能替换 ODA 查询引擎”的事实。[Ossie 定位][S1]、[ontology 规范][S3]、[ODA 定位与领域词汇][O1]

检查 ODA 的 `pyproject.toml`、`uv.lock`、`src/` 和已有文档，没有发现 Ossie/OSI 依赖或集成代码。这说明当前代码尚未集成，不用于推断双方组织或人员之间的关系。

## 两者分别提供什么

| 维度 | ODA 当前实现 | Ossie 当前内容 |
|---|---|---|
| 主要产品 | MCP / REST Ontology Service | JSON / YAML 交换规范，以及 SDK、校验器和转换器 |
| 核心模型 | Object Type、Property、Link、Action、Rule | core 层：Dataset、Field、Relationship、Metric；另有 ontology 层 |
| 物理映射 | T-Box 映射既有 PostgreSQL 表或视图，业务数据不迁移 | 描述 Dataset 的 source 和表达式；ontology 层另有概念到逻辑模型的映射 |
| Agent 发现 | T-Box 精确匹配和 pgvector 语义 Recall | `description`、`ai_context` 等上下文元数据；不是现成的 ODA Recall 服务 |
| 查询 | 验证 Modeled SQL，编译物理查询并执行，约束行数、响应大小等 | 规范表达式及模型转换；统一查询接口和参考编译/执行引擎列在 roadmap |
| 业务操作 | SQL / HTTP Action，准备、审批、授权、幂等和持久 Invocation | 当前 core / ontology 标准模型没有等价的 ODA Action 生命周期 |
| 本体语义 | 属性式 Key、二元 canonical Link；Rule 是可召回业务定义 | EntityType / ValueType、继承、多元关系、`identify_by`、`requires` / `derived_by` |

依据：[ODA README][O2]、[ODA A-Box backend 契约][O3]、[ODA Action 状态][O4]、[Ossie core 规范][S2]、[Ossie ontology 规范][S3]、[Ossie roadmap][S4]。

从架构关系看，ODA 可以成为 Ossie 模型的一个消费端和产出端。Ossie 的 ontology 建模范围与 ODA 部分重叠，双方并不是简单的包含关系：Ossie 的多元关系、概念继承和分析指标超出 ODA 现有原语；ODA 的业务操作契约和 Agent 服务运行时也不由 Ossie 提供。这是对上述实现的架构判断。

## 真正需要处理的模型差异

| Ossie 概念 | ODA 对应位置 | 转换边界 |
|---|---|---|
| core `SemanticModel` | 一组 Object Types 所在的 T-Box / 导出包 | Ossie 的顶层容器并不等于 ODA 的 `SemanticModel`；后者仅是一种 Object Type 的可查询关系投影 |
| `Dataset` | Object Type 及其物理 `source` | 需要明确业务粒度、Property 式 Key、Title 和命名映射；并非任何 Dataset 都适合作为 Object Type |
| `Field` / `datatype` | Property / ScalarType | 大部分基础类型可映射；Ossie 类型可缺省，ODA 类型必填；enum、uuid、json、时区及不透明类型需要补充规则 |
| `primary_key` | `key.parts` | 两者支持复合键，但 Ossie 可省略 Key；必须核实键引用是导出模型中的哪些 Fields，并映射成已声明 Properties |
| `Relationship` | canonical Link 的 direct binding | 可映射字段等值连接；ODA 还需要两侧参与数量、显式 inverse 名称与描述，不能靠外键方向补全全部语义 |
| 两个外键连接的桥接 Dataset | pure `through` Link，或有独立业务语义的 Object Type | 无属性的纯关联可以候选折叠；有状态、时间、权限或业务属性的关联应保留为 Object Type |
| `description` / `ai_context.synonyms` | 描述 / aliases / Recall 输入 | 文本可利用，但 AI instructions 不应自动成为服务策略或执行权限 |
| `Metric` | 当前没有同等原语 | 聚合表达式不是标量 Property，也不是 ODA Rule；应保留为未支持元数据，或另行设计执行语义 |
| ontology `EntityType` / 标量 ValueType 关系 | Object Type / Property | 简单子集可映射；多层 ValueType 约束和继承不是类型字段改名 |
| ontology `identify_by` | `key.parts` | Ossie 可以经由关系甚至嵌套实体标识对象，ODA Key 由本地 Properties 组成，需要明确展开策略 |
| ontology `requires` / `derived_by` | 无可直接替换的 ODA Rule | 前者声明约束/推导；ODA Rule 只为 Agent 提供业务定义，不自动约束数据或执行推导 |
| `custom_extensions` | ODA 专有元数据保存位置 | 可用 `vendor_name: ODA` 加 JSON 字符串保存 Title、visibility、Link 等信息；其他平台未必理解或保留这些扩展 |

依据：[core 规范][S2]、[ontology 规范][S3]、[ODA T-Box 模型][O5]、[ODA semantic catalog][O6]、[ODA Rule 模型][O7]。映射建议是本文推断，不是现有适配器的行为。

几个会直接影响结果的细节：

- **Source 和方言不兼容。** Ossie 允许三段式物理名，规范还描述 query source；ODA 当前编译器只接受一段或两段的表/视图标识。Field 表达式虽可声明多个方言，但不意味着能直接在 PostgreSQL 上运行。Ossie 当前 core 方言枚举也没有独立的 `POSTGRES` 值。需要显式的 source 重绑定与表达式兼容范围。[Ossie core][S2]、[ODA physical rewrite][O8]
- **关系不是只交换 join 条件。** ODA 的 `exactly_one` 与 `zero_or_one` 决定可选性；完整 Link 还包括反向导航。Ossie core 的 many-to-one 方向不能提供全部这些信息。Ontology 层关系采用集合语义且链接不含 null；也不能直接假定与 SQL 的重复行、空值和聚合行为一致。[canonical Link 决策][O9]、[ontology 关系规范][S3]
- **Metric 不可降格为 Rule 后声称等价。** 例如累计收入含时间窗口和粒度；把它转换成一段业务说明，会丢失机器可执行的指标定义。Ossie dbt converter 已明确报告这类语义损失。ODA 如要支持命名指标，需要独立设计聚合、粒度、过滤及 fan-out 行为。[dbt conversion notes][S9]、[ODA Rule 模型][O7]
- **私有扩展保存不等于标准互操作。** 可以为 ODA 自己的往返转换保留更多信息，但不能据此保证经由任意 BI 平台后仍能恢复；Action 的部署绑定、授权策略及 Invocation 状态仍由 ODA 管理。[custom extensions][S2]、[Action 状态][O4]

## 值得复用的组件

以下成本为相对判断，未进行完整适配器实现估时。

| 组件 | 可复用内容 | 建议优先级 / 接入成本 | 在 ODA 的落点 |
|---|---|---|---|
| `python/`，`apache-ossie` | Pydantic v2 类型、构造、JSON/YAML 序列化 | 高 / 低 | 新的互操作模块，处理外部文档 DTO；输出再交 ODA T-Box 校验 |
| `core-spec/ossie-schema.json` | 严格结构校验、字段和枚举契约 | 高 / 低 | 导入前、导出后校验，并固定规范版本 |
| `validation/validate.py` | 重复 YAML 键、重名、部分引用、SQL 语法检查 | 高 / 低至中 | 离线校验流程；补充 ODA 自己的语义、绑定和执行约束 |
| `converters/dbt` 等 | 厂商格式到 Ossie、以及部分反向转换 | 有实际厂商需求时高 / 中 | 建模或 CI 阶段独立转换进程，减少 ODA 逐厂商编写解析器的工作 |
| `converters/ontology` | ontology 对象模型、解析与序列化、Palantir 导出文件解析 | 探索性 / 中至高 | 有 Palantir/概念模型导入需求时做独立适配试验 |
| `examples/` 及 converter fixtures | TPC-DS 等模型、跨平台测试输入 | 中 / 低 | 扩展 ODA 互操作测试样例，检查复合键、关联、类型和信息丢失 |
| `core-spec/expression_language.md` | 分析表达式的可移植性设计参考 | 跟踪 / 不能作为现成编译器接入 | 评估 ODA 未来表达式能力时参考 |
| 统一 Go CLI、查询执行/Recall/Action | 当前没有可直接替代 ODA 对应服务的完整实现 | 暂不作为依赖目标 | 继续使用 ODA 自己的运行时 |

Python SDK 当前是 `apache-ossie 0.2.0.dev0`，要求 Python 3.11+，依赖 Pydantic 和 PyYAML；与 ODA 的 Python 3.12+ / Pydantic v2 技术栈匹配。**类型库复用便宜，建立可信的模型转换规则才是主要工作。**[SDK pyproject][S5]、[SDK models][S6]、[ODA pyproject][O10]

校验器可复用但不是完整执行安全检查：目标列覆盖 Key 不足时只是 warning；部分非 SQL 方言跳过语法校验；它不会验证 ODA 的 Title、inverse、业务源绑定、授权和查询预算。[校验器源码][S7]

转换器应逐项选择：dbt 包提供 `MSIToOssieConverter` / `OssieToMSIConverter`，但引入 MetricFlow、Jinja2 等依赖；因此适合在导入链路中单独运行。dbt 的 PRIVATE / CONVERSION metrics、NATURAL_ENTITY、累计窗口/粒度存在明确损失报告。其他厂商的支持方向和保真范围需分别验收，不能由“存在目录”推断全面支持。[dbt API 与局限][S9]、[dbt 依赖][S10]

其他几个转换器的实际边界如下，均指本次源码基线；本次没有运行这些厂商转换流程：

| 转换器 | 已实现方向 / 接口 | 对 ODA 选型有影响的限制 |
|---|---|---|
| Databricks | Metric View YAML ↔ Ossie；`convert_metric_view_to_ossie` / `convert_ossie_to_metric_view` | 轻量 Python/PyYAML；专有字段依靠扩展保留，部分 join 无法表达；原厂往返保真不能外推到 ODA |
| Omni | views/topics 文件集合 ↔ Ossie；`convert_omni_to_ossie` / `convert_ossie_to_omni` | 可减少多文件格式解析工作；保留厂商原文不代表 ODA 已能执行其中的权限、过滤器等语义 |
| GoodData | GoodData LDM ↔ Ossie | 主要处理逻辑模型；不转换 metrics、AggregatedFacts 和 workspace data filters |
| Snowflake | Ossie → Cortex Analyst YAML | 当前单向；缺少可用方言时会跳过 Field/Metric 并警告，不是完整 Snowflake 导入入口 |
| Polaris | catalog ↔ Ossie，Java REST 客户端 | 涉及目录元数据，导入路径还会创建 namespace / Iceberg table；不是 A-Box 查询执行后端 |

依据：[Databricks][S18]、[Omni][S19]、[GoodData][S20]、[Snowflake][S21]、[Polaris][S22]。这些接口首先应在离线模型转换试验中评估。

Ontology 包是独立的 `apache-ossie-ontology 0.1.0`，并非 core SDK 中的几个额外字段。它已有 `PalantirToOssieConverter`、`OssieToSpecConverter`、`SpecToOssieConverter`；默认 `FormulaFactory` 仅保存表达式字符串，没有替 ODA 实现约束求值或推导。应先用它减少外部格式解析工作，再明确限定可进入 ODA 的子集。[ontology 包][S11]、[FormulaFactory][S12]

Palantir parser 中，actions / workflows / validations 仅在 `_parse_extra` 扩展点说明中出现，默认实现是 no-op。因此读取 Palantir ontology 导出文件也不意味着能自动获得 ODA Action 定义或执行能力。[Palantir parser][S23]

## 推荐的集成方式

```mermaid
flowchart LR
    V["dbt 等平台的语义模型"] --> C["Ossie 厂商转换器"]
    C --> X["Ossie 文档"]
    X --> I["ODA 导入适配器（待实现）"]
    P["ODA 补充定义与部署映射"] --> I
    I --> T["经过校验的 T-Box 快照"]
    T --> S["ODA：Recall / Query / Action"]
    A["外部 Agent"] -->|"MCP / REST"| S
    S --> D["既有 A-Box"]
    T -.->|"受支持子集导出（待实现）"| X
```

建议先做离线导入/导出，生成一个可审查、提交 git 的 T-Box，按 ODA 现有加载与快照流程发布。Source 文件、转换器版本、Ossie 版本和补充映射应留下来源记录，生成结果具有确定性。[T-Box 快照决策][O11]

第一阶段可以明确限定：

1. **先验证导出。** 用 Chinook 中简单 Object Types 导出 Dataset / Field / Key 和简单 direct Links；标量表达式限于已验证的可移植子集。输出官方 Schema 校验结果及字段级转换报告。
2. **再实现导入。** 从 Ossie 生成 T-Box 草稿；缺少类型、Key、Title、inverse 或 source 重绑定时，报告需要补充的位置。命名转换使用显式表，避免 snake_case → PascalCase 产生碰撞。
3. **保留 ODA 补充定义。** 用独立输入配置补齐 ODA 元数据，最后合成为唯一发布的 T-Box。需要往返时，在支持扩展的位置保存 ODA 元数据；测试第三方转换器是否保留它。Action 继续由 ODA 定义并授权。
4. **再接一个有实际需求的厂商转换器。** 例如 dbt `semantic_manifest.json` → Ossie → ODA。在外部转换器产生的信息丢失报告基础上，叠加 ODA 适配报告。

一个可靠的转换结果至少应区分 `mapped`、`preserved_as_extension`、`unsupported`、`requires_mapping`；避免只输出成功的 YAML。上述状态名是建议，不是现有 ODA API。

验收重点应是语义：Key 稳定；复合键顺序正确；Link 的可选性、逆向及 fan-out 保持；internal Property 不因导入变成 public；未知字段不静默消失；不支持的 Metric/Rule 能被识别。还应让同一批 Modeled SQL 在转换前后返回相同证据。最后一点需要数据库集成实验，本次未做。

**集成入口应该在 T-Box authoring / interchange 边界。** 不建议把 Ossie 对象直接贯穿到 `OdaService` 或取代 `SemanticCatalog`，否则同一个业务模型会出现两套运行时语义。该建议符合 ODA 将 T-Box 作为唯一持久源模型、catalog 作为其派生结果的决策。[Modeled SQL 决策][O9]、[catalog 源码][O6]

也不适合新增名为 `OssieABoxBackend` 的空壳：Ossie 文档没有为 ODA 提供数据执行器。将来若某个 Ossie 兼容服务能承担物理编译和有界执行，可以再评估适配它；该适配仍须满足 ODA backend 契约和 conformance suite。支持厂商格式不等于 ODA 已支持该厂商数据库。[backend 边界决策][O12]、[backend conformance][O13]

## 补充判断：是否让 T-Box 采用 Ossie ontology schema

**采用外部 schema 与采用其运行时是两个独立决定。** Ossie 尚无参考查询引擎，不是 ODA 不能采用它的 ontology schema 的理由。ODA 完全可以读取标准形式的定义，再编译成自己的执行模型。以下是对主编写格式迁移的进一步评估，尚未形成已接受的架构决策。

| 采用层次 | 判断 |
|---|---|
| 对外交换格式 | 值得做，明确支持的 ontology 子集和转换损失 |
| T-Box 的主编写格式 | 值得进行受限迁移试验，评估标准字段覆盖和编写成本 |
| ODA 内部对象模型直接替换为 Ossie SDK 类型 | 当前不建议；不会自动消除 ODA 自己的不变量、Action、Rule 和编译职责 |

Ossie 的一个实际设计优势是把业务概念与逻辑模型映射分开：`Customer` 的概念定义可以独立于某个数据库中的客户表。ODA 当前 `ObjectType.source` 是必填，Property 和 Link 也内嵌物理映射。若未来需要在多个系统复用同一套业务概念，这种分离值得借鉴；收益来自清楚区分概念和绑定，不取决于采用特定 YAML 字段名。[ontology mappings][S3]、[ODA ObjectType][O5]

对应 ontology 层，Property 也可以表示为关系。例如 `Customer.email` 是 Customer 到 String（或专门的 ValueType）的二元关系；`Order.customer` 是 Order 到 Customer 的二元关系。`identify_by` 通过关系描述身份。这说明 ODA 的对象/属性/链接并非无法转换，但编写形式、空值处理和标量性约束需要转换规则，而非直接改名。[ontology Concepts / Relationships / Identifying relationships][S3]

适合试验的方案是：**固定 Ossie 版本的 ontology 文档与逻辑映射 + ODA 配套定义 → 严格验证 → 当前 ODA T-Box 对象 → SemanticCatalog 和运行时。** “ODA 配套定义”包含缺少标准承载位置的 Title、visibility、稳定的 inverse 名称、Action 及非执行 Rule 等；它是待设计的格式，不是现有 Ossie 标准的一部分。所谓 ODA profile，应明确支持哪些关系/标识/映射，以及哪些表达式不支持执行；不能接受 `requires` / `derived_by` 后悄悄忽略其承诺。

这里需要限定前文 `custom_extensions` 的适用范围：core Dataset / Field 等支持它，但当前 ontology JSON Schema 的根、Concept、Relationship 不提供同名扩展槽，并设置 `additionalProperties: false`。不能直接在这些位置加入 `x-oda` 或 `actions` 后宣称文档符合原版 Schema。配套文件是可行的试验方式；另一个方向是向上游提出扩展机制。[core Schema][S8]、[ontology Schema][S16]

主编写格式迁移时必须保持一个事实来源。若选择 Ossie 文档和 ODA 配套定义为源，旧 T-Box YAML 应成为生成物；不应同时手工维护两套权威定义。该变化涉及 [ADR-0010][O9] 当前“唯一持久源模型为 T-Box”的约定和 [ADR-0005][O11] 的内容哈希快照规则，需要重新记录编写源、编译过程及版本标识的决定。仅增加导入适配器则可维持现有发布流程。

是否最终迁移，建议用 Chinook 的全部对象、标量属性、direct/through Links、Actions 和 Rule 评估，并补充同一概念映射不同物理布局的场景。需要比较：是否大部分业务语义真正进入标准字段；配套定义是否重复描述标准内容；编写和阅读是否更容易；查询证据、身份、可选性及权限是否保持；是否有实际需要消费 ontology 层的外部工具。现有厂商 converter 对 core 的支持不能直接证明 ontology 层已有同等互操作收益。

如果配套文件仅补充 ODA 的服务专有语义，且标准定义能在实际场景中复用，把 Ossie 作为主编写格式就有价值；如果大部分 T-Box 仍须在配套文件重新描述，则优先维持交换适配即可。当前证据足以支持试验，尚不足以支持全面替换。

## 本地兼容性实验

使用 ODA 已有 `.venv/bin/python`，通过临时 `sys.path` 读取固定提交的 Ossie core SDK，以本地 JSON Schema 检查文档；没有安装新依赖、连接数据库、运行厂商转换流程或修改业务代码。

| 实验 | 实际结果 | 能说明什么 |
|---|---|---|
| 加载 Chinook T-Box 且 `strict=True` | 10 Object Types、65 Properties，其中 9 个 internal；10 个 canonical Links，其中 1 个 through；7 个 Actions、1 个 Rule | 有足够的简单和复杂映射样例；这些是模型清点，不是完整兼容率 |
| 将 Artist 的 source、Key、描述及两个标量 Properties 构造为 `OssieDocument` | 序列化后官方 core JSON Schema 错误数为 0；SDK JSON 往返相等 | 简单行级投影和 Python 依赖组合可用；不证明完整 T-Box 无损 |
| 构造不含 Key、Field datatype、Title 的最小 Ossie 文档 | core JSON Schema 校验通过 | 通过 Ossie 校验不等于满足 ODA 加载条件 |
| 尝试对应 ODA v4 定义，逐步补字段 | 依次遇到 Property type、`key.parts`、Title 必填校验失败 | 导入器需要明确的补充元数据策略 |
| 将 `public.customer`、`db.public.customer`、`SELECT * FROM customer` 传入 ODA 物理关系编译辅助函数 | 第一种通过；后两种被拒绝 | Ossie source 不能原样复制到 ODA |
| 在 Ossie Dataset 增加未声明的 `oda_title` | JSON Schema 报错；SDK 接受输入却在序列化时丢弃该字段 | 使用合法 `custom_extensions`，并在 SDK 构造前做严格 Schema 校验 |

依据为本次实际工具执行，以及 [ODA Chinook 模型][O14]、[ODA loader][O15]、[ODA physical rewrite][O8]、[Ossie SDK][S6]、[Ossie Schema][S8]。未运行 ODA 全量测试或跨平台转换验收；本文没有把上游测试数量当作本次测试结果。

## 成熟度与需要跟踪的变化

- 核心规范明确标记 `DRAFT` / `0.2.0.dev0`，README 标记 Apache incubating。适配代码应锁定提交或已验收版本，不能默认 `main` 向后兼容。[core 规范][S2]、[README][S1]
- 当前统一 Go CLI 的 `convert` 和 `validate` handler 仅输出 `not yet implemented`。各独立 Python converter 和 `validation/validate.py` 才是本次建议评估的可调用实现。[convert handler][S13]、[validate handler][S14]
- `core-spec/expression_language.md` 是 `Proposed Final` 的提案；其中提出的新方言尚未进入当前 core SDK 枚举。roadmap 仍将语义查询语言、参考编译/执行引擎列为后续工作，不能用它替代现有 SQLGlot 编译路径。[表达式提案][S15]、[SDK 枚举][S6]、[roadmap][S4]
- Ontology JSON Schema 引用了 raw GitHub `main` 上的 core Schema；本地固定版本时需要一起固定引用解析。Ontology converter 还维护独立的 `spec.py` 类型，当前 DatasetField / Metric 与 core SDK 的 `datatype` 字段并未同步，说明不同模块的兼容性需要单独检查。[ontology Schema][S16]、[ontology spec types][S17]
- 上游既有厂商转换器不承诺跨平台完全无损。比如 dbt 的 README 给出明确损失类型，README 中的安装命令也不能替代发布/依赖验证：其 pyproject 仍将 core SDK 指向仓库内路径，并注明尚未发布到 PyPI。本次没有执行 PyPI 安装验证。[dbt README][S9]、[dbt pyproject][S10]

建议按实际需求选择投入：若目标是接入已有 dbt/BI/Palantir 模型，Ossie 适配很有价值；若近期只维护一个 PostgreSQL T-Box，它更适合作为可选导出格式及规范跟踪对象。现阶段不宜为了使用 Ossie 而重写 ODA 的运行时。

## 固定版本的一手来源

以下外部链接固定到研究提交，避免后续 `main` 变化影响结论。

[S1]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/README.md
[S2]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/core-spec/spec.md
[S3]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/ontology/ontology.md
[S4]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/ROADMAP.md
[S5]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/python/pyproject.toml
[S6]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/python/src/ossie/models.py
[S7]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/validation/validate.py
[S8]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/core-spec/ossie-schema.json
[S9]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/converters/dbt/README.md
[S10]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/converters/dbt/pyproject.toml
[S11]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/converters/ontology/README.md
[S12]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/converters/ontology/src/ossie_ontology/model.py
[S13]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/cli/cmd/convert.go
[S14]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/cli/cmd/validate.go
[S15]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/core-spec/expression_language.md
[S16]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/ontology/ontology.json
[S17]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/converters/ontology/src/ossie_ontology/spec.py
[S18]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/converters/databricks/README.md
[S19]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/converters/omni/README.md
[S20]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/converters/gooddata/README.md
[S21]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/converters/snowflake/README.md
[S22]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/converters/polaris/README.md
[S23]: https://github.com/apache/ossie/blob/146d2745c7dd3e434a7a83bc4e8881cc9a2154d1/converters/ontology/src/ossie_ontology/external/palantir/parser/__init__.py
[O1]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/CONTEXT.md
[O2]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/README.md
[O3]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/src/oda/abox/backends/base.py
[O4]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/docs/ACTION_IMPLEMENTATION_STATUS.md
[O5]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/src/oda/tbox/model.py
[O6]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/src/oda/abox/modeled_sql/catalog.py
[O7]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/src/oda/tbox/rules.py
[O8]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/src/oda/abox/modeled_sql/rewrite.py
[O9]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/docs/adr/0010-modeled-sql-and-canonical-links.md
[O10]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/pyproject.toml
[O11]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/docs/adr/0005-versioned-tbox-snapshots.md
[O12]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/docs/adr/0012-multi-abox-backend-boundary.md
[O13]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/tests/backend_conformance.py
[O14]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/examples/chinook/tbox.yaml
[O15]: https://github.com/ryanma9629/ontology-driven-agent/blob/c1178ce61cfc6bc373e8ce9edd232dc3c1a732a2/src/oda/tbox/loader.py
