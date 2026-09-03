"""Structural checks for trusted, deployment-authored Action SQL.

Not a sandbox: reviewed transactional routines and database permissions remain
mandatory. In particular, SQL function bodies cannot be certified by parsing.
"""

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from ...errors import OdaError


def validate_action_sql(statement: str, *, write: bool, procedure: bool = False) -> None:
    error = OdaError("action_configuration_error", "Action SQL requires one supported transactional statement")
    text = statement.strip()
    is_call = text[:4].upper() == "CALL" and text[4:5].isspace()
    # SQLGlot represents CALL as an opaque Command. Parse its argument as a
    # single function expression instead; never accept arbitrary Command text.
    parsed_text = "SELECT " + text[4:].strip() if is_call else text
    try:
        statements = sqlglot.parse(parsed_text, read="postgres")
    except ParseError:
        raise error from None
    if len(statements) != 1 or statements[0] is None:
        raise error
    tree = statements[0]
    if is_call:
        if not (procedure and write and isinstance(tree, exp.Select)
                and not any(value for key, value in tree.args.items() if key != "expressions")
                and len(tree.expressions) == 1
                and isinstance(tree.expressions[0], (exp.Func, exp.Dot))):
            raise error
    elif write and not procedure:
        if not isinstance(tree, (exp.Update, exp.Insert, exp.Delete, exp.Merge)):
            raise error
        if sum(isinstance(node, exp.DML) for node in tree.walk()) != 1:
            raise OdaError("action_configuration_error", "Nested mutations require a reviewed full-scope procedure binding")
    elif not isinstance(tree, (exp.Select, exp.SetOperation)):
        raise error
    if any(
        isinstance(node, (exp.Command, exp.Transaction, exp.Commit, exp.Rollback, exp.Lock))
        or (isinstance(node, exp.DDL) and not isinstance(node, exp.DML))
        or (isinstance(node, exp.Into) and not isinstance(node, exp.Insert))
        for node in tree.walk()
    ):
        raise error
    if not write and any(isinstance(node, exp.DML) for node in tree.walk()):
        raise error
    # Prevent an accidentally configured direct write to the ownership ledger.
    if write and any(table.db.lower() == "oda" for table in tree.find_all(exp.Table)):
        raise OdaError("action_configuration_error", "Action SQL cannot target service metadata")
