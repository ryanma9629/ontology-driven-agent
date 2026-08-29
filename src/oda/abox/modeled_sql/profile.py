"""SQLGlot AST policy for Oda's deliberately small Modeled SQL profile."""

from __future__ import annotations

from sqlglot import exp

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
        "DenseRank",
        "Div",
        "EQ",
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
        "Sum",
        "Table",
        "TableAlias",
        "Trim",
        "Union",
        "Upper",
        "Where",
        "With",
        "Window",
    }
)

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


def _profile_error(message: str, hint: str) -> OdaError:
    return OdaError("validation_error", f"Modeled SQL {message}", hint)


def validate_read_profile(statement: exp.Expression) -> None:
    """Reject AST forms outside the portable, read-only Modeled SQL subset."""
    if not isinstance(statement, (exp.Select, exp.Union)):
        raise _profile_error(
            "accepts exactly one SELECT or UNION read query.",
            "Use one SELECT (optionally with non-recursive CTEs), never DDL, DML, or commands.",
        )

    for node in statement.walk():
        node_name = type(node).__name__
        if isinstance(node, exp.Star):
            raise _profile_error(
                "does not allow SELECT *.",
                "Project each public Property explicitly and give every projection a unique AS alias.",
            )
        if node_name not in _ALLOWED_NODE_NAMES:
            raise _profile_error(
                f"does not allow AST node {node_name}.",
                "Use only the documented read profile: SELECT/UNION, non-recursive CTEs, expressions, and standard functions.",
            )
        if isinstance(node, exp.Anonymous):
            raise _profile_error(
                f"does not allow function {node.name!r}.",
                "Use a documented portable scalar or aggregate function instead of a database-specific function.",
            )
        if isinstance(node, exp.Func) and not isinstance(node, (exp.Case, exp.Cast, exp.If)) and node.sql_name().upper() not in _ALLOWED_FUNCTION_NAMES:
            raise _profile_error(
                f"does not allow function {node.sql_name()!r}.",
                "Use a documented portable scalar or aggregate function instead of a database-specific function.",
            )
        if isinstance(node, exp.Table) and (node.args.get("db") or node.args.get("catalog")):
            raise _profile_error(
                "does not allow physical or qualified table identifiers.",
                "Use an exact semantic Model name from the T-Box, without database or schema qualification.",
            )
        if isinstance(node, exp.With) and node.args.get("recursive"):
            raise _profile_error(
                "does not allow recursive CTEs.",
                "Use a bounded non-recursive CTE or issue separate read queries.",
            )
