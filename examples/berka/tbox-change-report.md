# Berka T-Box 变更与待修报告

本轮工作范围：**只改 `examples/berka/tbox.yaml`**。A-Box 预计算与 Oda 框架缺陷不在本轮实施范围，本文第 3、4 节给出可直接执行的方案与行号级定位。

所有命令都在 `/Users/ryanma/work/ontology-driven-agent` 下执行，A-Box DSN 为
`postgresql+psycopg://postgres:oda@127.0.0.1:55433/berka`（docker 容器 `oda-pg`）。

---

## 1. 已实施的变更（`examples/berka/tbox.yaml`）

`288` 行 → `357` 行（`git show HEAD:examples/berka/tbox.yaml | wc -l` = 288；+137 / −68）。对象类型 9、Link 9 未变；属性 46 → 49；规则 1 → 5。

| # | 对应评审项 | 变更 | 依据 |
|---|---|---|---|
| 1 | P0-1 | 新增 `Loan.loan_lifecycle_stage`（completed / active）与 `Loan.recorded_payment_problem`（none / nonpayment / outstanding_debt），旧四值 `recorded_performance_status` 原样保留 | 旧枚举把生命周期与还款问题压平，"只看已完成""只看活跃"类 CQ 只能手写 4 值 IN 列表 |
| 2 | P0-2 | 新增规则 `BERKA-R002 historical_problem_loan_rate`、`BERKA-R003 minimum_group_sample_size`、`BERKA-R004 berka_snapshot_evidence_scope`、`BERKA-R005 payment_purpose_scope` | 15+ 题共用"问题贷款率"，分子有定义（R001）但分母/精度/最小样本量全缺 |
| 3 | P0-3 | 新增 `Loan.amount_band` 五档枚举；**未给** `duration_months` 加分档 | `duration_months` 只有 12/24/36/48/60 五个取值（n=131/138/130/138/145），已是天然类别；`amount` 是连续值 |
| 4 | P1-1 | `Loan` / `PaymentOrder` / `AccountTransaction` 的 internal `account_key` 替换为公开 `account_id`，并作为 Link `account` 的 direct binding 源 | agent 反复把 Link 当列用（`Modeled SQL references unknown property t.account.`），internal key 不可投影迫使每次"按账户聚合"都跨模型 join |
| 5 | P1-2（T-Box 侧可做的部分） | 两处 `payment_purpose` 的 description 互相划清总体并引用 R005；**46 个枚举值全部补齐英文 aliases（脚本核对：无遗漏）**；20 个内联业务属性补 aliases；9 个 `object_type` description 写入中文业务词 | 召回 blob 只含 name + description + 属性名 + Link 名，精确匹配只按 `[a-z0-9_]+` 切词，中文只能靠 description |

`amount_band` 的五档边界与快照实际分布逐档对齐（实测 n）：

```
under_50k 126 | 50k_to_100k 179 | 100k_to_200k 192 | 200k_to_500k 180 | 500k_and_above 5
```

末档 n=5，已在枚举值描述里标注"低于 BERKA-R003 的最小分组规模，只支持计数"，避免 agent 拿 5 笔样本宣布"高额贷款风险最高"。

`district_key` 仍为 internal（地区类题目本来就要 join 取 `name`）；`AccountAuthorization` 的 `account_key` 未在本次范围内，保持原状。

---

## 2. 静态验证结果

```bash
uv run oda validate examples/berka/tbox.yaml --strict
# ✓ examples/berka/tbox.yaml: valid T-Box
#   strict contract checks passed
#   object types: 9, properties: 49, links: 9, actions: 0

uv run oda tbox-lint examples/berka/tbox.yaml
# ✓ examples/berka/tbox.yaml: no lint findings

uv run oda drift-check --tbox examples/berka/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/berka"
# ✓ examples/berka/tbox.yaml: mappings match the database

uv run pytest -q
# 1036 passed, 297 skipped, 2 warnings in 10.94s
```

`drift-check` **会跳过表达式 source**（`src/oda/tbox/drift.py:7`：`Expression sources are skipped — they are the author's SQL`），它确认的是对象表、普通列映射与三个替换后的 `account_id` binding；三个新增派生属性（`loan_lifecycle_stage`、`recorded_payment_problem`、`amount_band`）的 CASE 表达式另以只读 SQL 对库核对，见下方「语义核对」。

### 覆盖度核对（枚举值 alias 无遗漏）

```bash
uv run python - <<'EOF'
import yaml
d = yaml.safe_load(open('examples/berka/tbox.yaml'))
missing, total = [], 0
for ot, spec in d['object_types'].items():
    for pname, pspec in (spec.get('properties') or {}).items():
        for vname, vspec in (pspec.get('values') or {}).items():
            total += 1
            if not (isinstance(vspec, dict) and vspec.get('aliases')):
                missing.append(f"{ot}.{pname}.{vname}")
print("total enum values:", total, "| missing aliases:", missing or "none")
EOF
# total enum values: 46 | missing aliases: none
```

### 语义核对（直接对库）

```
A → completed / none              n=203
B → completed / nonpayment        n=31
C → active    / none              n=403
D → active    / outstanding_debt  n=45
```

与评审要求的两维度映射逐行一致。

### 建模 SQL 冒烟（`compile_semantic_catalog` + `execute_modeled_sql`）

| 尝试 | 结果 |
|---|---|
| `GROUP BY t.account_id` on AccountTransaction | OK（此前报 `unknown property t.account`） |
| `COUNT(DISTINCT t.account_id)` | OK，4500 个账户有流水 |
| `GROUP BY po.account_id` on PaymentOrder | OK（此前报 `po.account`） |
| `GROUP BY loan.amount_band` + `recorded_payment_problem IN (...)` + `loan_lifecycle_stage = ...` | OK，五档计数 192/180/5/179/126 与库一致 |
| `GROUP BY loan.account_id` | OK，每账户 count 恒为 1 |

---

## 3. 待实施（本轮范围外）：A-Box 预计算

三类 CQ 的失败根因是**框架限制**：`property.source` 只支持单行表达式，跨行/跨表派生（`EXISTS`、窗口、两年对比、账户均值）在 T-Box 里写不出来，只能让 agent 每次现写透视 SQL。以下三条预计算把跨行工作前移到 A-Box，T-Box 只暴露单行可读列。

### 3.1 `berka.account_profile`（一行一账户）

用于 `accounts_without_payment_orders` / `accounts_without_payment_card` / `low_balance_account_profile` / 借贷活跃度对比等题。

```sql
CREATE OR REPLACE VIEW berka.account_profile AS
SELECT a.account_id,
       EXISTS (SELECT 1
                 FROM berka.account_authorization aa
                 JOIN berka.payment_card pc ON pc.authorization_id = aa.authorization_id
                WHERE aa.account_id = a.account_id) AS has_payment_card,
       EXISTS (SELECT 1 FROM berka.payment_order po
                WHERE po.account_id = a.account_id) AS has_payment_order,
       EXISTS (SELECT 1 FROM berka.loan l
                WHERE l.account_id = a.account_id) AS has_loan,
       (SELECT count(*) FROM berka.account_transaction t
         WHERE t.account_id = a.account_id) AS transaction_count,
       (SELECT avg(t.balance) FROM berka.account_transaction t
         WHERE t.account_id = a.account_id) AS average_recorded_balance,
       (SELECT max(t.posted_on) FROM berka.account_transaction t
         WHERE t.account_id = a.account_id) AS last_transaction_on
  FROM berka.account AS a;
```

已在库上跑过等价的只读 `SELECT`：`accounts=4500, with_loan=682, with_card=892, with_order=3758, avg_txn=234.7`，与前次评审的口径一致（有付款指令账户 3758 → 无付款指令账户 742）。

判据提醒：`has_payment_card`、`has_loan` 在任何口径下都是稳定原子事实，适合预计算；"活跃度高/低""余额长期偏低"依赖阈值，**不得**预计算成列，必须留在 Rule 里定义（见 R002/R003 的写法）。

### 3.2 `berka.district_economic_change`（两年对比落成列）

用于 `regional_unemployment_change_1995_1996` / `regional_crime_comparison` 等题，避免 agent 写 `MAX(CASE WHEN observed_year=1995 ...)` 透视。

```sql
CREATE OR REPLACE VIEW berka.district_economic_change AS
SELECT d.district_id,
       s95.unemployment_rate AS unemployment_rate_1995,
       s96.unemployment_rate AS unemployment_rate_1996,
       s96.unemployment_rate - s95.unemployment_rate AS unemployment_rate_change,
       s95.crime_count AS crime_count_1995,
       s96.crime_count AS crime_count_1996,
       s96.crime_count - s95.crime_count AS crime_count_change
  FROM berka.district AS d
  JOIN berka.district_economic_snapshot AS s95
    ON s95.district_id = d.district_id AND s95.observed_year = 1995
  JOIN berka.district_economic_snapshot AS s96
    ON s96.district_id = d.district_id AND s96.observed_year = 1996;
```

只读验证：该 join 返回 77 行（快照 154 行 = 77 区 × 2 年），证明两个年份对每个区都齐备，不存在半边缺失。

### 3.3 `district_economic_snapshot` 物化

该对象现在是视图。建议物化为带主键的表，让 `drift-check` 与 ref 解析有稳定主键：

```sql
CREATE TABLE berka.district_economic_snapshot_table AS
SELECT * FROM berka.district_economic_snapshot;
ALTER TABLE berka.district_economic_snapshot_table
  ADD PRIMARY KEY (district_id, observed_year);
-- 视图改名为 *_view 保留兼容，或直接用新表替换 T-Box 的 source
```

以上三条都需要同步修改 `examples/berka/import.sql`、`bootstrap.sh` 与 README 的 A-Box 说明，故本轮未执行。

---

## 4. 待修复（本轮范围外）：Oda 框架缺陷四条

### 4.1 任何整数 `CAST` 必然失败

* 现象：`Modeled SQL does not allow CAST type 'INT'.`，即使 agent 写的是 `CAST(x AS INTEGER)`。
* 根因：`src/oda/abox/modeled_sql/profile.py:156` 的 `_PORTABLE_CAST_TYPES` 只列了 `"INTEGER"`（第 160 行），没有 `"INT"`；而 sqlglot 通用方言把 `INTEGER` 归一化成 `INT`，于是 `profile.py:231-235` 的白名单判断必然拒绝。
* 复现：

  ```bash
  uv run python -c "import sqlglot as sg; print(sg.parse_one('CAST(x AS INTEGER)').args['to'].sql(dialect=''))"
  # INT
  ```

* 修法：`_PORTABLE_CAST_TYPES` 增加 `"INT"`，或在检查前用 `data_type.this` 归一化后再比对。

### 4.2 `ROUND(<double precision>, 1)` 触发 database error

* 现象：`regional_crime_comparison` 的 `query_abox` 返回 `db_error`。
* 根因：不是 Oda 自己插的 cast，而是 **sqlglot 的 postgres generator 在 transpile 除法时给分子补了 `CAST(... AS DOUBLE PRECISION)`**。Oda 用通用方言解析、用 `dialect="postgres"` 渲染（渲染语句在 `src/oda/abox/modeled_sql/rewrite.py:592`：`rendered = statement.sql(dialect=dialect, identify=True)`），于是 `100.0 * (a - b) / c` 被渲染成 `CAST(100.0 * (a - b) AS DOUBLE PRECISION) / c`，PostgreSQL 没有 `round(double precision, integer)` 这个签名。
* 复现：

  ```bash
  uv run python -c "import sqlglot as sg; a=sg.parse_one('SELECT ROUND(100.0*(a-b)/c,1)'); print(sg.parse_one(a.sql()).sql(dialect='postgres'))"
  # SELECT ROUND(CAST(100.0 * (a - b) AS DOUBLE PRECISION) / c, 1)

  docker exec -e PGPASSWORD=oda oda-pg psql -U postgres -d berka -c "select round(cast(100.0 as double precision)/3, 1);"
  # ERROR:  function round(double precision, integer) does not exist
  ```

* 唯一触发因子已隔离：同一 CTE 下 `plain`、`plus_delta`、`cast_varchar`、去掉视图 join 全部 OK，只有带 `ROUND(... / ..., 1)` 的变体报错。
* 修法：渲染物理 SQL 时不要让 sqlglot 插隐式浮点 cast（例如按解析时方言渲染，或把 `Div` 分子重写为 `NUMERIC`）。
* 当前可用绕过（已验证可跑通）：`ROUND(CAST(100.0 * (...) AS DECIMAL) / c, 1)` 或 `ROUND(CAST(ratio AS DECIMAL), 1)` 均返回正确结果（15.7 / 23.9 …）。在 4.2 修好之前，`BERKA-R002` 的"百分比四舍五入到一位小数"建议实现成显式 `DECIMAL` cast 的写法。

### 4.3 `not_exists` recipe 模板强制附带目标侧过滤条件

* 现象：评测里 `accounts_without_payment_orders` 拿到 `get_modeled_sql_recipe recipe=not_exists root_model=Account link_path=["account"]` → `unknown_concept: unknown semantic Link Account.account`。
* 真缺陷（唯一站得住的一条）：`src/oda/abox/modeled_sql/authoring.py:363-367`（多跳，强制行在 `:367`）与 `:394-397`（单跳回退，强制行在 `:397`）的模板**恒注入** `AND <target>.<filter_property> = :filter_value`。也就是说这个 recipe 只能表达"没有任何满足某条件的关联行"，表达不出"完全没有关联行"，而后者正是本题要的。
* 最小复现（回显模板即可看到强制行，无需数据库）：

  ```bash
  uv run python - <<'EOF'
  from oda.tbox.loader import load_tbox
  from oda.abox.modeled_sql.catalog import compile_semantic_catalog
  from oda.abox.modeled_sql.authoring import ModeledSqlAuthoring

  tbox = load_tbox("examples/berka/tbox.yaml", strict=True)
  cat = compile_semantic_catalog(tbox, "probe")
  print(ModeledSqlAuthoring(cat).recipe("not_exists", "Account", ["payment_orders"])["template"])
  EOF
  # SELECT account.<root_property> AS root_value
  # FROM Account AS account
  # WHERE NOT EXISTS (
  #   SELECT 1
  #   FROM PaymentOrder AS payment_order
  #   WHERE account.payment_orders = payment_order
  #     AND payment_order.<filter_property> = :filter_value   <-- 无法省略
  # )
  # LIMIT 20
  ```

* 与本题无关、但值得一并修的可用性瑕疵（**不是**根因）：`Account` 侧只有 `account_authorizations` / `loan_contract` / `payment_orders` / `servicing_district` / `transactions` 五个 Link，没有名为 `account` 的 Link，所以传 `["account"]` 才会得到 `unknown semantic Link Account.account`。inverse 名本身是**可解析**的：`src/oda/abox/modeled_sql/catalog.py:458-473` 在编译 catalog 时为每个 Link 同时登记正向与 inverse 两条 navigation（`inverse = _navigation(name=link.inverse.name, …, is_inverse=True)`），`recipe("not_exists", "Account", ["payment_orders"])` 正常返回模板。建议把这个报错改成列出该模型可用的 Link 名，避免 agent 在链接名上反复试错。
* 修法：把 `not_exists` 模板里的 `AND <target>.<filter_property> = :filter_value` 改成可选子句（无过滤条件时就是纯粹的 `NOT EXISTS`）。
* 缓解：**不需要**动 A-Box。手写 Modeled SQL 的 `NOT EXISTS` 与 `LEFT JOIN … HAVING COUNT(…) = 0` 两条路都实测可执行并返回正确答案：

  ```sql
  SELECT account.account_id AS account_id
  FROM Account AS account
  WHERE NOT EXISTS (
    SELECT 1 FROM PaymentOrder AS po WHERE account.payment_orders = po
  )
  LIMIT 3
  -- OK → account_id 9, 16, …
  ```

  这也与评测轨迹一致：该题原轨迹在误传 `["account"]` 失败后，重试 `link_path=["payment_orders"]` 并手写无过滤条件的 `NOT EXISTS` 即成功。因此第 3.1 节的 `has_payment_order` 预计算对该题是**便利**（省掉每次手写反连接），不是绕开缺陷的必需品。

### 4.4 `inspect_abox mode=values` 不支持表达式派生枚举

* 现象：`cannot enumerate values of an expression property 'cash_flow_direction'`，hint 为 `Use inspect_abox mode stats or sample`。
* 根因：`src/oda/abox/exploration.py:289` 在枚举值之前先做了一个"只接受纯标识符列引用"的门禁——`src/oda/abox/exploration.py:20` 的 `_VALUE_SOURCE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)*$")`，任何 `CASE … END` 之类表达式列都不匹配，于是直接抛错，`SELECT DISTINCT` 根本没机会执行。
* 最小复现（不需要数据库，因为在拼 SQL 之前就抛错）：

  ```bash
  uv run python - <<'PY'
  from oda.tbox.loader import load_tbox
  from oda.abox.modeled_sql.catalog import compile_semantic_catalog
  from oda.abox.modeled_sql.authoring import ModeledSqlAuthoring
  from oda.abox.exploration import ExplorationOperations

  tbox = load_tbox("examples/berka/tbox.yaml", strict=True)
  cat = compile_semantic_catalog(tbox, "probe")
  ops = ExplorationOperations(
      tbox=tbox, catalog=cat, authoring=ModeledSqlAuthoring(cat),
      query_modeled_sql=lambda sql, params: (_ for _ in ()).throw(AssertionError("should not reach SQL")),
      config=None, emit=lambda *a, **k: None,
  )
  try:
      ops.profile_property_values("AccountTransaction", "cash_flow_direction", limit=10)
  except Exception as exc:
      print(type(exc).__name__, getattr(exc, "code", ""), "|", exc)
  PY
  # OdaError validation_error | cannot enumerate values of an expression property 'cash_flow_direction'
  ```

  同一个 entry point 对 `AccountTransaction.transaction_channel` 报同样错误，证明与具体表达式无关，是门禁本身。
* 修法：把门禁从"字面量标识符"放宽到"校验通过的只读表达式"（表达式列已由 catalog 生成，本来就有引号与限定），或对枚举型 expression property 用 `SELECT DISTINCT <expr>` 实现 values 枚举（受 `LIMIT` 保护）；也可在 T-Box 声明静态 `values` 时直接回显声明的全集并标注来源。
* 缓解：`BERKA-R004` 已声明 `cash_flow_direction` / `transaction_channel` / `payment_purpose` 是记录口径而非业务事实，agent 可用 `mode=stats` 或直接 `GROUP BY` 该属性（`GROUP BY` 这条路是通的，见第 2 节冒烟表）。

### 4.5 相关（agent 侧，可缓解但不算框架缺陷）

`Modeled SQL requires every projection to use an explicit AS alias` 与 `does not allow unqualified column 'bucket'` 是 agent 写法问题；`GROUP BY loan.amount_band` 这类需求在本轮改造后已不必现写 `CASE ... AS bucket`，因此这两类失败率会随第 1 节变更下降。

---

## 5. `demo_questions.yaml` 两处修正建议（未实施）

1. **`accounts_with_multiple_loans` 在本快照必然空集**：682 笔贷款落在 682 个不同账户上（`max loans per account = 1`），因此 `Loan.account` 的 `sources_per_target: zero_or_one` 是**正确**的，agent 答"没有任何账户关联多笔贷款"也是对的。建议把该题替换为"有贷款账户 vs 无贷款账户的画像对比"，并在 README 的 60 题说明里同步口径。
2. **"贷款持有人"需要显式定义**：客户只能经由账户授权角色触达贷款。建议在题面或 Rule 里明确 `贷款持有人 = 该账户上 authorization_role = OWNER 的客户`。实测支撑：每个账户恰有 1 个 OWNER（无账户有多于 1 个 OWNER，也无无-OWNER 账户），但 **869 个账户有多于 1 个被授权客户**，若不区分 OWNER / DISPONENT，"客户的贷款"类题会把被授权人也算进去。

另需注意：`examples/berka/README.md` 在工作区中已处于修改状态，本轮未触碰该文件。

---

## 7. 完成标准逐条自查（1–7）

| 标准 | 交付物 | 证据指针 |
|---|---|---|
| (1) 两个正交枚举 + 旧枚举保留 | `Loan.loan_lifecycle_stage`、`Loan.recorded_payment_problem`、`Loan.recorded_performance_status`（保留） | §1 第 1 行；映射对库核对 A/B/C/D = 203/31/403/45，见 §2「语义核对」 |
| (2) R001–R005 规则族 | `historically_recorded_problem_loan` + `historical_problem_loan_rate` / `minimum_group_sample_size` / `berka_snapshot_evidence_scope` / `payment_purpose_scope` | §1 第 2 行；`grep -c '^    code: BERKA' examples/berka/tbox.yaml` → `5`；规则文本无 SQL（纯散文） |
| (3) `amount_band` 五档 + 末档标注 + 不加期限分档 | `Loan.amount_band`（under_50k / 50k_to_100k / 100k_to_200k / 200k_to_500k / 500k_and_above） | §1 第 3 行；库内实测 n=126/179/192/180/5，末档描述引用 BERKA-R003 |
| (4) 公开 `account_id` 作 direct binding 源 | Loan / PaymentOrder / AccountTransaction | §1 第 4 行；binding 为 `{source_property: account_id, target_property: account_id}`；§2 冒烟表证明 `GROUP BY t.account_id` / `po.account_id` 不再报 unknown property |
| (5) 两处 payment_purpose 划清 + aliases + 中文业务词 | 两处 `payment_purpose` description、46 个枚举值、20 个属性、9 个 object_type | §1 第 5 行；§2「覆盖度核对」脚本输出 `total enum values: 46 \| missing aliases: none` |
| (6) 静态四件套全绿 | validate --strict / tbox-lint / drift-check / pytest | §2 开头四条命令及实际输出（49 properties、no lint findings、mappings match、1036 passed / 297 skipped / 0 failed） |
| (7) 报告：A-Box 三条 + Oda 四条（行号级定位 + 复现）+ demo_questions 两处建议 | 本文件 | §3（三条预计算 DDL，含已验证行数）、§4.1–§4.4（每条均带 `文件:行号` 与可执行复现片段）、§5（两处题集建议） |

---

## 6. 建议的验收路径

1. 先修第 4 节的框架缺陷（4.1、4.2 各一行改动即可解锁大量整数 cast 与百分比计算），再评估 T-Box 改动的收益；否则工具缺陷与本体缺口混在一起无法归因。
2. 落第 3 节的 A-Box 预计算，并把 `account_profile` / `district_economic_change` 作为新对象类型或扁平属性暴露。
3. 重跑 `examples/berka/eval-demo.sh --suite objective` 与 `--suite analysis`，对照基线（objective 30 题 3 次失败、analysis 3 题 7 次失败）观察 `failed_tool_calls` 与 `answer_after_turn_budget` 是否下降。
4. 用 `uv run oda eval-recall` 补一批中文 CQ 原句作为金标准，验证第 1 节第 5 条（description 写入中文业务词）是否真的提升了中文召回。
