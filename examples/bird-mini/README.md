# BIRD Mini-Dev

[BIRD Mini-Dev](https://huggingface.co/datasets/birdsql/bird_mini_dev) is a
public text-to-SQL benchmark with 500 English natural-language questions across
11 real-world databases. This example uses BIRD's official PostgreSQL edition
and retains its PostgreSQL questions, gold SQL, table metadata, and data dump.

The data lives in a single `bird_mini` PostgreSQL database because that is the
layout assumed by BIRD's PostgreSQL gold SQL. The 11 source domains are
identified by the `db_id` field in `mini_dev_postgresql.json`:

- `california_schools`
- `card_games`
- `codebase_community`
- `debit_card_specializing`
- `european_football_2`
- `financial`
- `formula_1`
- `student_club`
- `superhero`
- `thrombosis_prediction`
- `toxicology`

## Bootstrap

```bash
bash examples/bird-mini/bootstrap.sh
```

The script downloads the official complete package, verifies its SHA-256, and
extracts these ignored local assets under `examples/bird-mini/assets/`:

- `BIRD_dev.sql` — PostgreSQL data dump (about 1 GB)
- `mini_dev_postgresql.json` — questions, evidence, difficulty, and gold SQL
- `mini_dev_postgresql_gold.sql` — one tab-separated `SQL` and `db_id` pair per line
- `dev_tables.json` — BIRD table metadata

It creates `bird_mini` in the existing `oda-pg` container by default. The
source dump contains ownership statements for its original `xiaolongli` role;
the loader omits only those statements, so loaded objects are owned by the
configured PostgreSQL user. Pass `--reset` only when recreating that database
is intended.

The [financial T-Box](./financial/tbox.yaml) models the banking domain as
customers, accounts, account authorizations, cards, historical loan contracts,
standing payment instructions, posted transactions, and district context. It
does not treat the other ten BIRD domains as one business model.

```bash
uv run oda demo --tbox examples/bird-mini/financial/tbox.yaml \
  --abox postgresql+psycopg://postgres:oda@127.0.0.1:55433/bird_mini
```

## Financial result-equivalence evaluation

The financial evaluator uses all 32 BIRD `financial` questions. It executes
gold SQL through a read-only connection, then compares its result with the
complete `query_abox` execution explicitly marked as final evidence by the Agent. It
never supplies gold SQL, BIRD evidence, or expected rows to the Agent.

```bash
# Verify benchmark alignment and the gold-result oracle without calling a model.
bash examples/bird-mini/financial/eval-results.sh --preflight-only \
  --abox postgresql+psycopg://postgres:oda@127.0.0.1:55433/bird_mini

# Run one independent Agent evaluation for each eligible in-scope question.
bash examples/bird-mini/financial/eval-results.sh \
  --abox postgresql+psycopg://postgres:oda@127.0.0.1:55433/bird_mini

# Measure best-of-three independent runs.
bash examples/bird-mini/financial/eval-results.sh --runs 3 \
  --abox postgresql+psycopg://postgres:oda@127.0.0.1:55433/bird_mini
```

The generated JSON report is ignored locally. See
[financial/evaluation.md](./financial/evaluation.md) for the comparison
contract and coverage boundary.

## Provenance

The bootstrap is pinned to BIRD's July 2025 complete package, published under
CC BY-SA 4.0. See the [official dataset card](https://huggingface.co/datasets/birdsql/bird_mini_dev)
and cite the BIRD paper when publishing benchmark results.
