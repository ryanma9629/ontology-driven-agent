# Berka credit and lending example

This example maps the PKDD'99/Berka anonymized Czech financial dataset to an
Oda T-Box. It has eight related A-Box tables: districts, clients, accounts,
account authorization roles, payment cards, loans, payment orders, and posted
account transactions. Historical loan outcomes are evidence, not a credit
decision policy; this example intentionally declares no Actions.

The bootstrap script downloads a checksum-pinned public source archive. The
raw source is not committed to this repository. It creates a dedicated `berka`
database in the local PostgreSQL instance and imports all business tables into
the `berka` schema.

## Bootstrap the A-Box

```bash
bash examples/berka/bootstrap.sh
```

The default A-Box DSN is:

```text
postgresql+psycopg://postgres:oda@127.0.0.1:55433/berka
```

To use an existing PostgreSQL instance instead of Docker, set `PGHOST`,
`PGPORT`, `PGUSER`, and `PGPASSWORD`, then run:

```bash
bash examples/berka/bootstrap.sh --skip-docker
```

Validate the ontology and its mapping:

```bash
uv run oda validate examples/berka/tbox.yaml --strict
uv run oda tbox-lint examples/berka/tbox.yaml
uv run oda drift-check \
  --tbox examples/berka/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/berka"
```

Start the reference Web demo:

```bash
uv run oda demo \
  --tbox examples/berka/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/berka"
```

The demo exposes 60 Chinese, read-only questions in a dropdown next to the
question input: 30 objective questions and 30 analysis questions. When starting
a general Web demo with scenario selection, choose **Berka credit and lending**
to load this ontology and its question set.

## Collect evaluation traces

Batch-run either Berka question suite and write a JSON report containing
per-question outcomes, tool failures and repairs, latency, and provider token
usage. It does not judge the factual correctness of the final answer.

```bash
bash examples/berka/eval-demo.sh \
  --suite objective \
  --tbox examples/berka/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/berka" \
  --json examples/berka/eval-report.json
```

Use `--suite analysis` to run the 30 analysis questions. The three core
objective questions (`loan_performance_distribution`,
`historically_recorded_problem_loans`, and `cash_flow_direction_distribution`)
are reported as trace-quality risks if
they do not end with an answer or have an unrepaired tool call. This is a
runtime reliability signal, not an answer-quality judge.

## Model boundary

`AccountAuthorization` is an Object Type rather than a many-to-many Link:
its `authorization_role` is meaningful business data. Payment orders name
external counterparties only by source codes, so no external customer or bank
Object Type is invented and those raw counterpart identifiers are not exposed
as business Properties. Transaction channels and payment purposes are
normalized into business enums rather than exposing their original Czech codes.
An account's servicing district is intentionally distinct from a client's home
district and denotes the branch district recorded for the account. `Client.gender`
is derived from the source's anonymized birth-number encoding; the raw birth
number and a derived birth date are not exposed. `District` exposes urban
population share and entrepreneurs per 1,000 residents as socioeconomic context.
`DistrictEconomicSnapshot` represents the two annual regional economic
observations and exposes crime rates per 1,000 residents rather than requiring
raw yearly crime-count comparisons. Payment orders are standing debit
instructions. The T-Box includes the experimental
`historically_recorded_problem_loan` Rule to clarify historical loan performance;
it does not execute the rule or
authorize any loan-servicing action.

## Source

The source data originates from the PKDD'99 Discovery Challenge. Bootstrap
uses the pinned public archive described in the script. Review the source's
terms before redistributing imported rows or derived artifacts.
