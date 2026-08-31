"""SQLGlot AST policy for Oda's deliberately small Modeled SQL profile."""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

from ...errors import OdaError


_ALLOWED_NODE_NAMES = frozenset(
    {
        "Add",
        "Abs",
        "Alias",
        "And",
        "Avg",
        "Between",
        "Boolean",
        "Bracket",
        "Case",
        "Ceil",
        "Cast",
        "Coalesce",
        "Column",
        "Concat",
        "Count",
        "CTE",
        "DataType",
        "DataTypeParam",
        "DenseRank",
        "Distinct",
        "Div",
        "EQ",
        "Exists",
        "Extract",
        "From",
        "FirstValue",
        "Floor",
        "GT",
        "GTE",
        "Group",
        "Having",
        "Identifier",
        "If",
        "In",
        "Is",
        "Join",
        "Like",
        "Literal",
        "Lag",
        "LastValue",
        "Lead",
        "Length",
        "Lower",
        "Limit",
        "LT",
        "LTE",
        "Max",
        "Min",
        "Mod",
        "Mul",
        "Neg",
        "NEQ",
        "Not",
        "Null",
        "Nullif",
        "Offset",
        "Or",
        "Order",
        "Ordered",
        "Paren",
        "Placeholder",
        "Rank",
        "Round",
        "RowNumber",
        "Select",
        "Sub",
        "Subquery",
        "Substring",
        "Sum",
        "Table",
        "TableAlias",
        "Trim",
        "Tuple",
        "Union",
        "Upper",
        "Where",
        "With",
        "Window",
    }
)

# These are source-level spellings, not SQLGlot's canonicalized node names.
_ALLOWED_FUNCTION_NAMES = frozenset(
    {
        "ABS",
        "AVG",
        "CEIL",
        "CEILING",
        "CHAR_LENGTH",
        "COALESCE",
        "CONCAT",
        "COUNT",
        "DENSE_RANK",
        "FLOOR",
        "FIRST_VALUE",
        "LAG",
        "LAST_VALUE",
        "LEAD",
        "LENGTH",
        "LOWER",
        "MAX",
        "MIN",
        "NULLIF",
        "RANK",
        "ROUND",
        "ROW_NUMBER",
        "SUBSTRING",
        "SUM",
        "TRIM",
        "UPPER",
    }
)

_FUNCTION_NODE_NAMES = frozenset(
    {
        "Abs",
        "Avg",
        "Ceil",
        "Coalesce",
        "Concat",
        "Count",
        "DenseRank",
        "FirstValue",
        "Floor",
        "Lag",
        "LastValue",
        "Lead",
        "Length",
        "Lower",
        "Max",
        "Min",
        "Nullif",
        "Rank",
        "Round",
        "RowNumber",
        "Substring",
        "Sum",
        "Trim",
        "Upper",
    }
)

_PORTABLE_CAST_TYPES = frozenset(
    {
        "BOOLEAN",
        "SMALLINT",
        "INTEGER",
        "BIGINT",
        "DECIMAL",
        "NUMERIC",
        "REAL",
        "DOUBLE",
        "FLOAT",
        "CHAR",
        "VARCHAR",
        "DATE",
        "TIME",
        "TIMESTAMP",
    }
)

_MAX_CAST_PRECISION = 38
_MAX_CAST_SCALE = 38
_MAX_CAST_CHARACTER_LENGTH = 4096

_ALLOWED_UNION_ARGUMENTS = frozenset(
    {
        "with_",
        "this",
        "expression",
        "distinct",
        "order",
        "limit",
        "offset",
    }
)


def _profile_error(
    message: str,
    hint: str,
    *,
    repair_class: str | None = None,
) -> OdaError:
    details = {"repair_class": repair_class} if repair_class is not None else None
    return OdaError("validation_error", f"Modeled SQL {message}", hint, details)


def _validate_union_arguments(union: exp.Union) -> None:
    """Fail closed for SQLGlot UNION modifiers outside the portable subset."""
    unsupported = sorted(
        name
        for name, value in union.args.items()
        if name not in _ALLOWED_UNION_ARGUMENTS and value not in (None, False, [], ())
    )
    if unsupported:
        raise _profile_error(
            f"does not allow UNION modifier(s): {', '.join(unsupported)}.",
            "Use UNION or UNION ALL without dialect-specific modifiers such as BY NAME.",
        )


def _integer_type_parameter(parameter: exp.Expression) -> int | None:
    """Return a literal type argument, rejecting parameterized/non-literal types."""
    if not isinstance(parameter, exp.DataTypeParam):
        return None
    value = parameter.this
    if not isinstance(value, exp.Literal) or value.is_string:
        return None
    try:
        return int(value.this)
    except (TypeError, ValueError):
        return None


def _validate_cast_type(data_type: exp.DataType) -> None:
    type_name = data_type.sql(dialect="").split("(", 1)[0].upper()
    if type_name not in _PORTABLE_CAST_TYPES:
        raise _profile_error(
            f"does not allow CAST type {type_name!r}.",
            "Use a portable CAST type such as INTEGER, DECIMAL, VARCHAR, DATE, or TIMESTAMP.",
        )

    parameters = tuple(data_type.expressions)
    if not parameters:
        return
    values = tuple(_integer_type_parameter(parameter) for parameter in parameters)
    if any(value is None for value in values):
        raise _profile_error(
            "requires CAST type parameters to be integer literals.",
            "Use literal precision, scale, or character length within the portable CAST bounds.",
        )
    numeric_values = tuple(value for value in values if value is not None)

    if type_name in {"DECIMAL", "NUMERIC"}:
        if len(numeric_values) > 2 or not 1 <= numeric_values[0] <= _MAX_CAST_PRECISION:
            raise _profile_error(
                "does not allow this CAST type precision.",
                f"Use DECIMAL/NUMERIC precision from 1 to {_MAX_CAST_PRECISION}.",
            )
        if len(numeric_values) == 2 and not 0 <= numeric_values[1] <= min(numeric_values[0], _MAX_CAST_SCALE):
            raise _profile_error(
                "does not allow this CAST type scale.",
                "Use a scale from 0 through the declared precision.",
            )
        return

    if type_name in {"CHAR", "VARCHAR"}:
        if len(numeric_values) != 1 or not 1 <= numeric_values[0] <= _MAX_CAST_CHARACTER_LENGTH:
            raise _profile_error(
                "does not allow this CAST type length.",
                f"Use CHAR/VARCHAR length from 1 to {_MAX_CAST_CHARACTER_LENGTH}.",
            )
        return

    if type_name in {"TIME", "TIMESTAMP"}:
        if len(numeric_values) != 1 or not 0 <= numeric_values[0] <= 6:
            raise _profile_error(
                "does not allow this CAST type precision.",
                "Use TIME/TIMESTAMP fractional-second precision from 0 to 6.",
            )
        return

    raise _profile_error(
        f"does not allow parameters for CAST type {type_name!r}.",
        "Use an unparameterized portable CAST type, or DECIMAL/NUMERIC, CHAR/VARCHAR, TIME, or TIMESTAMP within documented bounds.",
    )


_NON_FUNCTION_CALL_WORDS = frozenset(
    {
        "AS",
        "BY",
        "CASE",
        "CAST",
        "DISTINCT",
        "ELSE",
        "EXTRACT",
        "EXISTS",
        "FROM",
        "GROUP",
        "HAVING",
        "IN",
        "JOIN",
        "LIMIT",
        "ON",
        "ORDER",
        "OVER",
        "PARTITION",
        "SELECT",
        "THEN",
        "UNION",
        "WHEN",
        "WHERE",
    }
)


def _source_function_spellings(statement: exp.Expression, source_sql: str) -> dict[int, str]:
    """Pair source function tokens with function AST nodes in lexical order.

    SQLGlot deliberately canonicalizes aliases and only some built-in nodes keep
    their original token metadata.  Its tree walk and tokenizer both retain
    source order, so pairing them restores the exact public spelling without
    trying to reconstruct SQL from canonical nodes.
    """
    tokens = sqlglot.Tokenizer().tokenize(source_sql)
    token_spellings = [
        token.text.upper()
        for index, (token, following) in enumerate(zip(tokens, tokens[1:]))
        if token.token_type == TokenType.VAR
        and following.token_type == TokenType.L_PAREN
        and token.text.upper() not in _NON_FUNCTION_CALL_WORDS
        # ``AS DECIMAL(12, 2)`` and ``AS VARCHAR(20)`` are CAST type
        # parameters, not function calls.  SQLGlot's tokenizer represents
        # both with a following parenthesis, so exclude the type token before
        # pairing source spellings with actual function nodes.
        and not (index > 0 and tokens[index - 1].token_type == TokenType.ALIAS)
    ]
    function_nodes = [
        node
        for node in statement.walk()
        if type(node).__name__ in _FUNCTION_NODE_NAMES or isinstance(node, exp.Anonymous)
    ]
    if len(token_spellings) != len(function_nodes):
        return {}
    return {id(node): spelling for node, spelling in zip(function_nodes, token_spellings)}


def validate_read_profile(statement: exp.Expression, *, source_sql: str | None = None) -> None:
    """Reject AST forms outside the portable, read-only Modeled SQL subset."""
    if not isinstance(statement, (exp.Select, exp.Union)):
        raise _profile_error(
            "accepts exactly one SELECT or UNION read query.",
            "Use one SELECT (optionally with non-recursive CTEs), never DDL, DML, or commands.",
        )

    source_function_spellings = _source_function_spellings(statement, source_sql) if source_sql is not None else {}

    for node in statement.walk():
        node_name = type(node).__name__
        if isinstance(node, exp.Star) and not isinstance(node.parent, exp.Count):
            raise _profile_error(
                "does not allow wildcard projections.",
                "Project each public Property explicitly; COUNT(*) is allowed for row counts.",
                repair_class="wildcard_projection_unsupported",
            )
        if isinstance(node, exp.Union):
            _validate_union_arguments(node)
        if isinstance(node, exp.Distinct) and node.args.get("on") is not None:
            raise _profile_error(
                "does not allow PostgreSQL DISTINCT ON.",
                "Use portable DISTINCT or GROUP BY with explicit projected expressions.",
            )
        if node_name not in _ALLOWED_NODE_NAMES and not (
            (isinstance(node, exp.Star) and isinstance(node.parent, exp.Count))
            or (isinstance(node, exp.Var) and isinstance(node.parent, exp.Extract))
        ):
            repair_class = "portable_expression_required" if node_name == "DPipe" else None
            raise _profile_error(
                f"does not allow AST node {node_name}.",
                "Use only the documented read profile: SELECT/UNION, non-recursive CTEs, expressions, and standard functions.",
                repair_class=repair_class,
            )
        if isinstance(node, exp.Anonymous):
            raise _profile_error(
                f"does not allow function {node.name!r}.",
                "Use a documented portable scalar or aggregate function instead of a database-specific function.",
            )
        if type(node).__name__ in _FUNCTION_NODE_NAMES:
            function_name = node.sql_name().upper()
            if source_sql is not None:
                source_name = source_function_spellings.get(id(node))
                if source_name is None:
                    raise _profile_error(
                        f"cannot verify source spelling for function {function_name!r}.",
                        "Use a documented portable function spelling in the Modeled SQL source.",
                    )
                function_name = source_name
            if function_name not in _ALLOWED_FUNCTION_NAMES:
                raise _profile_error(
                    f"does not allow function {function_name!r}.",
                    "Use a documented portable scalar or aggregate function instead of a database-specific function.",
                )
        if isinstance(node, exp.DataType):
            _validate_cast_type(node)
        if isinstance(node, exp.Table) and (node.args.get("db") or node.args.get("catalog")):
            raise _profile_error(
                "does not allow physical or qualified table identifiers.",
                "Use an exact semantic Model name from the T-Box, without database or schema qualification.",
            )
        if isinstance(node, exp.Column) and (node.args.get("db") or node.args.get("catalog")):
            raise _profile_error(
                "does not allow qualified column identifiers.",
                "Qualify Properties only with their declared Model, CTE, or subquery alias.",
            )
        if isinstance(node, exp.With) and node.args.get("recursive"):
            raise _profile_error(
                "does not allow recursive CTEs.",
                "Use a bounded non-recursive CTE or issue separate read queries.",
            )
        if isinstance(node, exp.CTE) and node.args.get("materialized") is not None:
            raise _profile_error(
                "does not allow PostgreSQL MATERIALIZED or NOT MATERIALIZED CTEs.",
                "Use a portable non-recursive CTE without a materialization modifier.",
            )
