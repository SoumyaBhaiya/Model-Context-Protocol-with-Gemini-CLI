"""AST-based read-only SQL guardrails using sqlglot."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError


class SQLGuardrailError(ValueError):
    """Raised when a SQL query violates read-only or safety policy."""


@dataclass(frozen=True)
class GuardedQuery:
    """Validated, normalized read-only SQL query ready for execution."""

    sql: str
    limit_applied: int
    limit_clamped: bool


BLOCKED_NODE_TYPES: tuple[type[exp.Expression], ...] = tuple(
    t
    for t in (
        getattr(exp, "Insert", None),
        getattr(exp, "Update", None),
        getattr(exp, "Delete", None),
        getattr(exp, "Drop", None),
        getattr(exp, "Alter", None),
        getattr(exp, "Create", None),
        getattr(exp, "Command", None),
        getattr(exp, "Merge", None),
        getattr(exp, "Copy", None),
        getattr(exp, "Set", None),
        getattr(exp, "Transaction", None),
        getattr(exp, "Commit", None),
        getattr(exp, "Rollback", None),
        getattr(exp, "Grant", None),
        getattr(exp, "Revoke", None),
        getattr(exp, "Lock", None),
        getattr(exp, "Into", None),
        getattr(exp, "TruncateTable", None),
        getattr(exp, "Execute", None),
        getattr(exp, "Prepare", None),
        getattr(exp, "Kill", None),
        getattr(exp, "LoadData", None),
        getattr(exp, "Pragma", None),
    )
    if t is not None
)

BLOCKED_FUNCTIONS: frozenset[str] = frozenset(
    {
        "pg_sleep",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_stat_file",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "lo_import",
        "lo_export",
        "dblink",
        "dblink_exec",
        "dblink_connect",
        "query_to_xml",
        "set_config",
        "current_setting",
        "inet_client_addr",
        "inet_server_addr",
    }
)


def _extract_cte_names(root: exp.Expression) -> set[str]:
    names: set[str] = set()
    for cte in root.find_all(exp.CTE):
        alias = cte.alias_or_name
        if alias:
            names.add(alias.lower())
    return names


def _enforce_limit(stmt: exp.Expression, max_rows: int) -> tuple[int, bool]:
    """Ensure outer query has a LIMIT <= max_rows. Returns (limit, was_clamped)."""
    existing = stmt.args.get("limit")
    if existing is None:
        stmt.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
        return max_rows, True

    limit_expr = existing.expression
    if isinstance(limit_expr, exp.Literal) and limit_expr.is_int:
        requested = int(limit_expr.this)
        if 0 < requested <= max_rows:
            return requested, False

    stmt.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
    return max_rows, True


def validate_and_rewrite_sql(
    raw_sql: str,
    *,
    allowed_tables: Iterable[str] = ("employers",),
    max_rows: int = 100,
) -> GuardedQuery:
    """Parse SQL into a PostgreSQL AST, verify read-only policy, and enforce LIMIT."""
    if not raw_sql or not raw_sql.strip():
        raise SQLGuardrailError("SQL query cannot be empty.")

    try:
        statements = sqlglot.parse(raw_sql, read="postgres")
    except ParseError as exc:
        raise SQLGuardrailError(f"Invalid SQL syntax: {exc}") from exc

    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise SQLGuardrailError("Exactly one SQL statement is allowed per request.")

    stmt = statements[0]
    if not isinstance(stmt, (exp.Select, exp.Union)):
        raise SQLGuardrailError(
            f"Only SELECT (or CTE/UNION) queries are permitted; got {type(stmt).__name__}."
        )

    # Walk full AST to block nested mutations, locking clauses, and dangerous functions
    for node in stmt.walk():
        if isinstance(node, BLOCKED_NODE_TYPES):
            raise SQLGuardrailError(f"Disallowed SQL construct: {type(node).__name__}.")

        if isinstance(node, exp.Func):
            func_name = node.sql_name().lower()
            if func_name in BLOCKED_FUNCTIONS:
                raise SQLGuardrailError(f"Blocked SQL function: {func_name}.")

        if isinstance(node, exp.Anonymous):
            func_name = (node.name or "").lower()
            if func_name in BLOCKED_FUNCTIONS:
                raise SQLGuardrailError(f"Blocked SQL function: {func_name}.")

    # Verify all referenced tables are either CTE aliases or in the explicit allowlist
    allowed_set = {t.lower() for t in allowed_tables}
    cte_names = _extract_cte_names(stmt)

    for table in stmt.find_all(exp.Table):
        schema_name = (table.db or "").lower()
        table_name = (table.name or "").lower()

        if table.catalog:
            raise SQLGuardrailError(f"Cross-catalog reference '{table.catalog}' is not allowed.")
        if schema_name and schema_name != "public":
            raise SQLGuardrailError(f"Schema '{schema_name}' is not allowed; only public tables are accessible.")
        if not table_name:
            continue
        if table_name in cte_names and not schema_name:
            continue
        if table_name not in allowed_set:
            raise SQLGuardrailError(
                f"Table '{table_name}' is not in the allowlist ({', '.join(sorted(allowed_set))})."
            )

    limit_applied, limit_clamped = _enforce_limit(stmt, max_rows)
    safe_sql = stmt.sql(dialect="postgres")
    return GuardedQuery(
        sql=safe_sql,
        limit_applied=limit_applied,
        limit_clamped=limit_clamped,
    )
