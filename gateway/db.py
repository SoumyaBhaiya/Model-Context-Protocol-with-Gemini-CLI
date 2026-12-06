"""Async PostgreSQL connection pool and read-only query executor."""

from __future__ import annotations

import datetime as dt
import decimal
import time
import uuid
from typing import Any

from pgvector.psycopg import register_vector_async
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from gateway.config import get_settings
from gateway.sql_guard import GuardedQuery

_pool: AsyncConnectionPool | None = None


async def _configure_connection(conn) -> None:
    """Register pgvector type adapters on each pooled connection."""
    await register_vector_async(conn)


async def get_pool() -> AsyncConnectionPool:
    """Lazily initialize and open the global async connection pool."""
    global _pool
    if _pool is None:
        settings = get_settings()
        _pool = AsyncConnectionPool(
            conninfo=settings.readonly_database_url,
            min_size=1,
            max_size=10,
            open=False,
            configure=_configure_connection,
            kwargs={"row_factory": dict_row},
        )
        await _pool.open(wait=True)
    return _pool


async def close_pool() -> None:
    """Close the global connection pool cleanly on shutdown."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def _serialize_value(value: Any) -> Any:
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def serialize_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert Postgres Python objects into JSON-serializable primitives."""
    return [{k: _serialize_value(v) for k, v in row.items()} for row in rows]


async def execute_readonly_query(guarded: GuardedQuery) -> dict[str, Any]:
    """Execute a validated read-only SQL query with transaction-level timeouts."""
    settings = get_settings()
    pool = await get_pool()
    t0 = time.perf_counter()

    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("SET TRANSACTION READ ONLY")
            await conn.execute(
                f"SET LOCAL statement_timeout = '{int(settings.sql_statement_timeout_ms)}ms'"
            )
            await conn.execute(
                f"SET LOCAL lock_timeout = '{int(settings.sql_lock_timeout_ms)}ms'"
            )
            async with conn.cursor() as cur:
                await cur.execute(guarded.sql)
                raw_rows = await cur.fetchall()
                columns = [desc.name for desc in cur.description] if cur.description else []

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    rows = serialize_rows(raw_rows)
    return {
        "sql": guarded.sql,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "limit_applied": guarded.limit_applied,
        "limit_clamped": guarded.limit_clamped,
        "elapsed_ms": elapsed_ms,
    }


async def check_health() -> dict[str, Any]:
    """Run a lightweight DB health check for /healthz."""
    t0 = time.perf_counter()
    pool = await get_pool()
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT 1 AS ok")
            await cur.fetchone()
    return {"status": "ok", "db_latency_ms": round((time.perf_counter() - t0) * 1000, 2)}


async def fetch_table_overview() -> list[dict[str, Any]]:
    """Return allowed table names and approximate row counts."""
    settings = get_settings()
    pool = await get_pool()
    allowed = list(settings.allowed_tables)

    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT
                    c.relname AS table_name,
                    COALESCE(s.n_live_tup, 0)::bigint AS estimated_rows
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
                WHERE n.nspname = 'public'
                  AND c.relkind = 'r'
                  AND c.relname = ANY(%s)
                ORDER BY c.relname
                """,
                (allowed,),
            )
            return serialize_rows(await cur.fetchall())


async def fetch_table_schema(table_name: str) -> dict[str, Any]:
    """Return columns, types, and categorical value samples for an allowed table."""
    settings = get_settings()
    clean_name = table_name.strip().lower()
    if clean_name not in {t.lower() for t in settings.allowed_tables}:
        raise ValueError(f"Unknown or disallowed table: {table_name}")

    pool = await get_pool()
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT
                    column_name,
                    data_type,
                    is_nullable
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = %s
                ORDER BY ordinal_position
                """,
                (clean_name,),
            )
            columns = serialize_rows(await cur.fetchall())

            # Provide distinct values for key categorical fields on employers
            categorical_samples: dict[str, list[Any]] = {}
            if clean_name == "employers":
                for col in ("account_status", "workforce_size", "opted_everify_plus"):
                    await cur.execute(
                        f"SELECT {col} AS val, COUNT(*) AS cnt FROM employers "
                        f"GROUP BY {col} ORDER BY cnt DESC LIMIT 15"
                    )
                    categorical_samples[col] = serialize_rows(await cur.fetchall())

    return {
        "table_name": clean_name,
        "columns": columns,
        "categorical_samples": categorical_samples,
    }
