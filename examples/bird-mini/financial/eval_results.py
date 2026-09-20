"""Evaluate BIRD financial questions by data-result equivalence, not SQL text.

This helper deliberately keeps BIRD gold SQL and its result rows outside the
Agent.  It reuses the generic Chinook/Berka trace collector only to observe
the actual, completed Modeled SQL evidence query.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time as datetime_time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence

import sqlalchemy as sa
import sqlglot
import yaml

from oda.agent.tool_runner import requires_truncation_recovery


REPO_ROOT = Path(__file__).resolve().parents[3]
FINANCIAL_DIR = Path(__file__).resolve().parent
DEFAULT_MANIFEST_PATH = FINANCIAL_DIR / "eval_manifest.yaml"
DEFAULT_QUESTIONS_PATH = REPO_ROOT / "examples/bird-mini/assets/mini_dev_postgresql.json"
DEFAULT_GOLD_PATH = REPO_ROOT / "examples/bird-mini/assets/mini_dev_postgresql_gold.sql"
DEFAULT_TBOX_PATH = "examples/bird-mini/financial/tbox.yaml"
DEFAULT_REPORT_PATH = FINANCIAL_DIR / "eval-results-report.json"
DEFAULT_TIMEOUT_MS = 5_000
DEFAULT_MAX_ROWS = 100
DEFAULT_MAX_BYTES = 1_000_000
NUMERIC_REL_TOLERANCE = Decimal("0.000000001")
NUMERIC_ABS_TOLERANCE = Decimal("0.000000001")

# Stable representatives for the result-equivalence regression matrix.
FINANCIAL_REGRESSION_CASE_IDS = {
    "fanout": "92",
    "percentage": "117",
    "top_n": "128",
    "truncated_evidence": "186",
}


def _load_shared_collector():
    path = REPO_ROOT / "examples/chinook/eval_demo.py"
    spec = importlib.util.spec_from_file_location("bird_shared_eval_demo", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load shared trace collector: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_SHARED = _load_shared_collector()


@dataclass(frozen=True)
class EvaluationCase:
    question_id: str
    source_index: int
    question: str
    gold_sql: str
    scope: str
    scope_reason: str | None


@dataclass(frozen=True)
class GoldResult:
    status: str
    comparison_mode: str | None = None
    rows: tuple[tuple[Any, ...], ...] = ()
    fingerprint: str | None = None
    row_count: int | None = None
    diagnostic: str | None = None


@dataclass(frozen=True)
class CandidateResult:
    status: str
    rows: tuple[tuple[Any, ...], ...] = ()
    fingerprint: str | None = None
    row_count: int | None = None
    modeled_sql: str | None = None


def _sha256_bytes(value: bytes) -> str:
    return f"sha256:{hashlib.sha256(value).hexdigest()}"


def _fingerprint(rows: Sequence[Sequence[Any]]) -> str:
    canonical = json.dumps(list(rows), ensure_ascii=False, separators=(",", ":"), default=str)
    return _sha256_bytes(canonical.encode("utf-8"))


def _parse_gold_line(line: str, source_index: int) -> tuple[str, str]:
    try:
        sql, db_id = line.rstrip("\n").rsplit("\t", 1)
    except ValueError as exc:
        raise ValueError(f"gold SQL line {source_index} must contain SQL and db_id") from exc
    if not sql.strip() or not db_id.strip():
        raise ValueError(f"gold SQL line {source_index} has an empty SQL or db_id")
    return sql.strip(), db_id.strip()


def load_financial_cases(
    *,
    manifest_path: str | Path = DEFAULT_MANIFEST_PATH,
    questions_path: str | Path = DEFAULT_QUESTIONS_PATH,
    gold_path: str | Path = DEFAULT_GOLD_PATH,
) -> list[EvaluationCase]:
    """Load and source-order-align every financial benchmark case."""
    manifest = yaml.safe_load(Path(manifest_path).read_text(encoding="utf-8")) or {}
    entries = manifest.get("cases") if isinstance(manifest, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError("evaluation manifest must contain a non-empty cases list")

    questions = json.loads(Path(questions_path).read_text(encoding="utf-8"))
    gold_lines = Path(gold_path).read_text(encoding="utf-8").splitlines()
    if not isinstance(questions, list):
        raise ValueError("BIRD questions file must contain a JSON list")

    cases: list[EvaluationCase] = []
    seen_ids: set[str] = set()
    seen_indexes: set[int] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("each evaluation manifest case must be a mapping")
        question_id = str(entry.get("question_id") or "")
        source_index = entry.get("source_index")
        scope = entry.get("scope")
        scope_reason = entry.get("scope_reason")
        if not question_id or not isinstance(source_index, int):
            raise ValueError("each case needs question_id and integer source_index")
        if scope not in {"in_scope", "out_of_scope"}:
            raise ValueError(f"case {question_id} has invalid scope: {scope!r}")
        if scope == "out_of_scope" and not isinstance(scope_reason, str):
            raise ValueError(f"out-of-scope case {question_id} needs scope_reason")
        if question_id in seen_ids or source_index in seen_indexes:
            raise ValueError(f"duplicate manifest case: {question_id} / {source_index}")
        seen_ids.add(question_id)
        seen_indexes.add(source_index)
        if source_index < 0 or source_index >= len(questions) or source_index >= len(gold_lines):
            raise ValueError(f"case {question_id} source_index is out of range")

        question = questions[source_index]
        if not isinstance(question, dict):
            raise ValueError(f"BIRD question {source_index} is not an object")
        gold_sql, gold_db_id = _parse_gold_line(gold_lines[source_index], source_index)
        if str(question.get("question_id")) != question_id:
            raise ValueError(f"case {question_id} does not match question source_index {source_index}")
        if question.get("db_id") != "financial" or gold_db_id != "financial":
            raise ValueError(f"case {question_id} does not align to BIRD financial")
        source_sql = question.get("SQL")
        if not isinstance(source_sql, str) or source_sql.strip() != gold_sql:
            raise ValueError(f"case {question_id} question JSON SQL does not align to gold SQL")
        question_text = question.get("question")
        if not isinstance(question_text, str) or not question_text.strip():
            raise ValueError(f"case {question_id} has no question text")
        cases.append(
            EvaluationCase(
                question_id=question_id,
                source_index=source_index,
                question=question_text.strip(),
                gold_sql=gold_sql,
                scope=scope,
                scope_reason=scope_reason if isinstance(scope_reason, str) else None,
            )
        )
    if len(cases) != 32:
        raise ValueError(f"financial manifest must contain all 32 cases, found {len(cases)}")
    return cases


def _gold_comparison_mode(sql: str) -> tuple[str | None, str | None]:
    """Return stable comparison mode or an unscorable reason for one gold SQL."""
    try:
        statements = sqlglot.parse(sql, read="postgres")
    except sqlglot.errors.SqlglotError as exc:
        return None, f"gold_parse_error: {exc}"
    if len(statements) != 1 or statements[0] is None:
        return None, "gold_not_single_statement"
    statement = statements[0]
    if statement.find(sqlglot.exp.DML) is not None or statement.find(sqlglot.exp.Command) is not None:
        return None, "gold_not_read_only"
    if not isinstance(statement, sqlglot.exp.Query):
        return None, "gold_not_select"
    if statement.args.get("limit") is not None and statement.args.get("order") is None:
        return None, "gold_ambiguous_order"
    return ("ordered" if statement.args.get("order") is not None else "unordered_multiset"), None


def _canonical_value(value: Any) -> Any:
    if value is None:
        return ("null",)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, Decimal):
        return ("number", value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            numeric = Decimal(str(value))
        except InvalidOperation:
            return ("number", str(value))
        return ("number", numeric)
    if isinstance(value, datetime):
        return ("datetime", value.isoformat())
    if isinstance(value, date):
        return ("date", value.isoformat())
    if isinstance(value, datetime_time):
        return ("time", value.isoformat())
    if isinstance(value, str):
        return ("string", unicodedata.normalize("NFC", value))
    return (type(value).__name__, str(value))


def _canonical_rows(rows: Sequence[Sequence[Any]]) -> tuple[tuple[Any, ...], ...]:
    return tuple(tuple(_canonical_value(value) for value in row) for row in rows)


def _values_equal(left: Any, right: Any) -> bool:
    if left[0] != right[0]:
        return False
    if left[0] != "number":
        return left == right
    left_value, right_value = left[1], right[1]
    if not isinstance(left_value, Decimal) or not isinstance(right_value, Decimal):
        return left_value == right_value
    if left_value.is_nan() or right_value.is_nan():
        return left_value.is_nan() and right_value.is_nan()
    difference = abs(left_value - right_value)
    tolerance = max(
        NUMERIC_ABS_TOLERANCE,
        NUMERIC_REL_TOLERANCE * max(abs(left_value), abs(right_value)),
    )
    return difference <= tolerance


def _rows_equal(left: Sequence[Sequence[Any]], right: Sequence[Sequence[Any]]) -> bool:
    return len(left) == len(right) and all(
        len(left_row) == len(right_row)
        and all(_values_equal(left_value, right_value) for left_value, right_value in zip(left_row, right_row))
        for left_row, right_row in zip(left, right)
    )


def rows_equivalent(
    expected: Sequence[Sequence[Any]], candidate: Sequence[Sequence[Any]], comparison_mode: str
) -> bool:
    """Compare normalized rows, retaining duplicate cardinality in unordered results."""
    if comparison_mode == "ordered":
        return _rows_equal(expected, candidate)
    if comparison_mode != "unordered_multiset" or len(expected) != len(candidate):
        return False
    remaining = list(candidate)
    for expected_row in expected:
        for index, candidate_row in enumerate(remaining):
            if _rows_equal((expected_row,), (candidate_row,)):
                remaining.pop(index)
                break
        else:
            return False
    return not remaining


def _result_size(rows: Sequence[Sequence[Any]]) -> int:
    return len(json.dumps(list(rows), default=str, ensure_ascii=False).encode("utf-8"))


def preflight_gold_cases(
    cases: Sequence[EvaluationCase],
    dsn: str,
    *,
    statement_timeout_ms: int = DEFAULT_TIMEOUT_MS,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> dict[str, GoldResult]:
    """Execute gold SQL through a separately read-only PostgreSQL connection."""
    engine = sa.create_engine(
        dsn,
        connect_args={"options": f"-c statement_timeout={statement_timeout_ms}"},
    )
    results: dict[str, GoldResult] = {}
    try:
        with engine.connect() as connection:
            for case in cases:
                comparison_mode, reason = _gold_comparison_mode(case.gold_sql)
                if reason is not None:
                    results[case.question_id] = GoldResult(status=reason, diagnostic=reason)
                    continue
                try:
                    with connection.begin():
                        connection.execute(sa.text("SET TRANSACTION READ ONLY"))
                        raw_rows = [tuple(row) for row in connection.execute(sa.text(case.gold_sql))]
                    canonical_rows = _canonical_rows(raw_rows)
                    if len(canonical_rows) > max_rows:
                        results[case.question_id] = GoldResult(
                            status="gold_oversized", diagnostic=f"{len(canonical_rows)} rows exceeds {max_rows}"
                        )
                    elif _result_size(raw_rows) > max_bytes:
                        results[case.question_id] = GoldResult(
                            status="gold_oversized", diagnostic=f"result exceeds {max_bytes} bytes"
                        )
                    else:
                        results[case.question_id] = GoldResult(
                            status="valid",
                            comparison_mode=comparison_mode,
                            rows=canonical_rows,
                            fingerprint=_fingerprint(canonical_rows),
                            row_count=len(canonical_rows),
                        )
                except sa.exc.SQLAlchemyError as exc:
                    results[case.question_id] = GoldResult(
                        status="gold_execution_failed", diagnostic=str(exc).splitlines()[0][:300]
                    )
    finally:
        engine.dispose()
    return results


def _candidate_from_events(events: Sequence[tuple[str, dict]]) -> CandidateResult:
    starts: dict[str, dict] = {}
    saw_validation_failure = False
    saw_execution_failure = False
    saw_truncation = False
    candidate: CandidateResult | None = None
    for kind, payload in events:
        call_id = payload.get("call_id")
        if kind == "tool_started" and isinstance(call_id, str):
            starts[call_id] = payload
            continue
        if kind != "tool_finished" or not isinstance(call_id, str):
            continue
        start = starts.get(call_id) or {}
        if payload.get("name") != "query_abox" and start.get("name") != "query_abox":
            continue
        arguments = start.get("arguments") or {}
        if arguments.get("mode") != "execute":
            continue
        result = payload.get("result") or {}
        if result.get("ok") is not True:
            error_code = ((result.get("error") or {}).get("code") or "").lower()
            if "validation" in error_code or "compile" in error_code:
                saw_validation_failure = True
            else:
                saw_execution_failure = True
            continue
        data = result.get("data") or {}
        if requires_truncation_recovery(arguments.get("sql"), data):
            saw_truncation = True
            candidate = None
            continue
        items = data.get("items")
        columns = ((data.get("metadata") or {}).get("columns") or [])
        if not isinstance(items, list) or not isinstance(columns, list):
            continue
        names = [column.get("name") for column in columns if isinstance(column, dict)]
        if len(names) != len(columns) or any(not isinstance(name, str) for name in names):
            continue
        try:
            rows = tuple(tuple(item[name] for name in names) for item in items if isinstance(item, dict))
        except KeyError:
            continue
        if len(rows) != len(items):
            continue
        canonical_rows = _canonical_rows(rows)
        candidate = CandidateResult(
            status="candidate",
            rows=canonical_rows,
            fingerprint=_fingerprint(canonical_rows),
            row_count=len(canonical_rows),
            modeled_sql=arguments.get("sql") if isinstance(arguments.get("sql"), str) else None,
        )
    if candidate is not None:
        return candidate
    if saw_truncation:
        return CandidateResult(status="unscorable_truncated")
    if saw_execution_failure:
        return CandidateResult(status="execution_failed")
    if saw_validation_failure:
        return CandidateResult(status="validation_failed")
    return CandidateResult(status="no_candidate_query")


def build_result_enricher(
    cases: Sequence[EvaluationCase], gold_results: Mapping[str, GoldResult]
):
    case_by_id = {case.question_id: case for case in cases}

    def enrich(question, events: Sequence[tuple[str, dict]]) -> dict:
        case = case_by_id[str(question.id)]
        base = {
            "question_id": case.question_id,
            "scope": case.scope,
            "scope_reason": case.scope_reason,
        }
        if case.scope == "out_of_scope":
            return {"result_equivalence": {**base, "status": "out_of_scope"}}
        gold = gold_results[case.question_id]
        if gold.status != "valid":
            return {"result_equivalence": {**base, "status": gold.status, "diagnostic": gold.diagnostic}}
        candidate = _candidate_from_events(events)
        details: dict[str, Any] = {
            **base,
            "status": candidate.status,
            "comparison_mode": gold.comparison_mode,
            "gold_row_count": gold.row_count,
            "gold_fingerprint": gold.fingerprint,
        }
        if candidate.status != "candidate":
            return {"result_equivalence": details}
        details.update(
            {
                "candidate_row_count": candidate.row_count,
                "candidate_fingerprint": candidate.fingerprint,
                "candidate_modeled_sql": candidate.modeled_sql,
            }
        )
        details["status"] = (
            "match"
            if rows_equivalent(gold.rows, candidate.rows, gold.comparison_mode or "")
            else "wrong_result"
        )
        return {"result_equivalence": details}

    return enrich


def summarize_result_equivalence(
    cases: Sequence[EvaluationCase], gold_results: Mapping[str, GoldResult], records: Sequence[dict]
) -> dict:
    in_scope = [case for case in cases if case.scope == "in_scope"]
    eligible = [case for case in in_scope if gold_results[case.question_id].status == "valid"]
    by_question_id = {str(record.get("id")): record.get("result_equivalence") or {} for record in records}
    def status_for(case: EvaluationCase) -> str:
        observed = by_question_id.get(case.question_id, {}).get("status")
        if isinstance(observed, str):
            return observed
        if case.scope == "out_of_scope":
            return "out_of_scope"
        gold_status = gold_results[case.question_id].status
        return gold_status if gold_status != "valid" else "not_run"

    statuses = Counter(status_for(case) for case in cases)
    eligible_details = [by_question_id.get(case.question_id, {}) for case in eligible]
    candidates = [item for item in eligible_details if item.get("status") in {"match", "wrong_result"}]
    matches = [item for item in eligible_details if item.get("status") == "match"]
    return {
        "total_cases": len(cases),
        "tbox_coverage": {"in_scope": len(in_scope), "rate": len(in_scope) / len(cases) if cases else 0.0},
        "gold_eligible_cases": len(eligible),
        "candidate_query_rate": len(candidates) / len(eligible) if eligible else 0.0,
        "result_equivalence_rate": len(matches) / len(eligible) if eligible else 0.0,
        "conditional_equivalence_rate": len(matches) / len(candidates) if candidates else 0.0,
        "status_counts": dict(sorted(statuses.items())),
    }


def _input_metadata(args: argparse.Namespace) -> dict[str, str]:
    return {
        "manifest_sha256": _sha256_bytes(Path(args.manifest).read_bytes()),
        "questions_sha256": _sha256_bytes(Path(args.questions).read_bytes()),
        "gold_sha256": _sha256_bytes(Path(args.gold).read_bytes()),
        "tbox_sha256": _sha256_bytes(Path(args.tbox).read_bytes()),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="examples/bird-mini/financial/eval-results.sh",
        description="Compare BIRD financial gold results with Oda's executed Modeled SQL result.",
    )
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST_PATH))
    parser.add_argument("--questions", default=str(DEFAULT_QUESTIONS_PATH))
    parser.add_argument("--gold", default=str(DEFAULT_GOLD_PATH))
    parser.add_argument("--json", default=str(DEFAULT_REPORT_PATH))
    parser.add_argument("--tbox", default=DEFAULT_TBOX_PATH)
    parser.add_argument("--abox", default=None, help="A-Box PostgreSQL DSN (env ODA_ABOX)")
    parser.add_argument("--dsn", default=None, help="deprecated alias for --abox (env ODA_DSN)")
    parser.add_argument("--config", default=None)
    parser.add_argument("--runs", type=int, default=1, help="independent Agent runs per in-scope question")
    parser.add_argument("--preflight-only", action="store_true")
    parser.add_argument("--statement-timeout-ms", type=int, default=DEFAULT_TIMEOUT_MS)
    parser.add_argument(
        "--max-rows", type=int, default=None,
        help="gold-result row cap (default: active Oda query.max_rows)",
    )
    parser.add_argument(
        "--max-bytes", type=int, default=None,
        help="gold-result byte cap (default: active Oda query.max_response_bytes)",
    )
    parser.add_argument("--embedding-model", default=None)
    parser.add_argument("--embedding-base-url", default=None)
    parser.add_argument("--embedding-api-key", default=None)
    parser.add_argument("--chat-model", default=None)
    parser.add_argument("--chat-base-url", default=None)
    parser.add_argument("--chat-api-key", default=None)
    parser.add_argument("--chat-timeout", type=float, default=None)
    parser.add_argument("--max-turns", type=int, default=None)
    parser.add_argument("--allow-write-actions", action="store_true", default=False)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        from dotenv import load_dotenv

        load_dotenv()
        args = build_parser().parse_args(argv)
        if args.runs < 1:
            raise ValueError("--runs must be at least 1")
        cases = load_financial_cases(
            manifest_path=args.manifest, questions_path=args.questions, gold_path=args.gold
        )
        config = _SHARED.load_config(args.config)
        dsn = _SHARED._resolve_abox(args, config)
        max_rows = args.max_rows if args.max_rows is not None else config.query.max_rows
        max_bytes = args.max_bytes if args.max_bytes is not None else config.query.max_response_bytes
        gold_results = preflight_gold_cases(
            cases, dsn, statement_timeout_ms=args.statement_timeout_ms,
            max_rows=max_rows, max_bytes=max_bytes,
        )
        eligible_cases = [
            case for case in cases if case.scope == "in_scope" and gold_results[case.question_id].status == "valid"
        ]
        records: list[dict] = []
        if not args.preflight_only:
            chat_base, chat_key, chat_model, chat_timeout, max_turns = _SHARED._chat_settings(args, config)
            from oda.agent import ChatClient
            from oda.application.service import OdaService
            from oda.context.recall.factory import embedder_from_env

            embedder = embedder_from_env(
                model=args.embedding_model, base_url=args.embedding_base_url,
                api_key=args.embedding_api_key, config=config,
            )
            service = OdaService.from_config(
                args.tbox, dsn, allow_write_actions=args.allow_write_actions,
                embedder=embedder, statement_timeout_ms=config.engine.statement_timeout_ms, config=config,
            )
            enricher = build_result_enricher(cases, gold_results)
            chat = ChatClient(chat_base, chat_key, chat_model, timeout=chat_timeout)
            questions = [_SHARED.TraceQuestion(case.question_id, case.question) for case in eligible_cases]
            for run in range(1, args.runs + 1):
                print(f"Agent run {run}/{args.runs}: {len(questions)} eligible question(s)")
                run_records = _SHARED.run_demo_trace(
                    questions, service, chat, max_turns=max_turns, agent_config=config.agent,
                    progress=print, record_enricher=enricher,
                )
                for record in run_records:
                    record["run"] = run
                records.extend(run_records)
        report = {
            "format_version": 1,
            "generated_at": _SHARED.datetime.now(_SHARED.timezone.utc).isoformat(),
            "suite": "bird-mini-financial-result-equivalence",
            "inputs": _input_metadata(args),
            "preflight": {
                "limits": {"max_rows": max_rows, "max_bytes": max_bytes},
                "gold_status_counts": dict(sorted(Counter(item.status for item in gold_results.values()).items())),
                "cases": [
                    {
                        "question_id": case.question_id, "scope": case.scope,
                        "scope_reason": case.scope_reason, "gold_status": gold_results[case.question_id].status,
                        "comparison_mode": gold_results[case.question_id].comparison_mode,
                        "gold_row_count": gold_results[case.question_id].row_count,
                        "gold_fingerprint": gold_results[case.question_id].fingerprint,
                        "diagnostic": gold_results[case.question_id].diagnostic,
                    }
                    for case in cases
                ],
            },
            "summary": summarize_result_equivalence(cases, gold_results, records),
            "trace_summary": _SHARED.summarize_records(records),
            "records": records,
        }
        if args.runs > 1 and records:
            report["summary"]["per_run"] = [
                {
                    "run": run,
                    "metrics": summarize_result_equivalence(
                        cases, gold_results,
                        [record for record in records if record.get("run") == run],
                    ),
                    "trace_summary": _SHARED.summarize_records(
                        [record for record in records if record.get("run") == run]
                    ),
                }
                for run in range(1, args.runs + 1)
            ]
            per_question_matches: dict[str, bool] = {}
            for case in eligible_cases:
                per_question_matches[case.question_id] = any(
                    (record.get("result_equivalence") or {}).get("status") == "match"
                    for record in records if str(record.get("id")) == case.question_id
                )
            report["summary"]["any_run_equivalence_rate"] = (
                sum(per_question_matches.values()) / len(eligible_cases) if eligible_cases else 0.0
            )
        _SHARED.write_json_report(args.json, report)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1

    summary = report["summary"]
    print(f"✓ wrote {len(records)} Agent record(s) to {args.json}")
    print(f"coverage: {summary['tbox_coverage']['in_scope']}/{summary['total_cases']}  gold eligible: {summary['gold_eligible_cases']}")
    print(f"gold: {report['preflight']['gold_status_counts']}")
    if not args.preflight_only:
        print(
            f"candidate rate: {summary['candidate_query_rate']:.1%}  "
            f"equivalence: {summary['result_equivalence_rate']:.1%}  "
            f"conditional: {summary['conditional_equivalence_rate']:.1%}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
