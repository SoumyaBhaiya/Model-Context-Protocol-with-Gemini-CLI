"""Remote Streamable HTTP MCP Data & Analytics Gateway."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager

from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from fastmcp import FastMCP

from gateway.auth import BearerAuthMiddleware
from gateway.config import get_settings
from gateway.db import (
    check_health,
    close_pool,
    execute_readonly_query,
    fetch_table_overview,
    fetch_table_schema,
    get_pool,
)
from gateway.search import hybrid_search_employers as _hybrid_search
from gateway.sql_guard import SQLGuardrailError, validate_and_rewrite_sql

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("gateway.server")


@asynccontextmanager
async def gateway_lifespan(_app):
    """Warm DB pool on startup and close it cleanly on shutdown."""
    settings = get_settings()
    if not settings.gateway_bearer_token:
        logger.warning("GATEWAY_BEARER_TOKEN is empty; /mcp endpoint is running without auth.")
    await get_pool()
    try:
        yield
    finally:
        await close_pool()


mcp = FastMCP(
    name="DataAnalyticsGateway",
    instructions=(
        "Read-only PostgreSQL analytics gateway for the E-Verify Employer dataset. "
        "Before writing SQL, read `schema://tables` and `schema://tables/employers` "
        "(or call `describe_tables`) to verify exact column names and categorical values. "
        "Use `hybrid_search_employers` for fuzzy company/DBA/location lookups, and "
        "`run_readonly_sql` for aggregations, counts, and structured filters."
    ),
    lifespan=gateway_lifespan,
)


# ---------------------------------------------------------------------------
# MCP Resources (Schema Discovery)
# ---------------------------------------------------------------------------


@mcp.resource("schema://tables")
async def list_tables_resource() -> str:
    """List allowed analytics tables and estimated row counts."""
    tables = await fetch_table_overview()
    return json.dumps({"tables": tables}, indent=2)


@mcp.resource("schema://tables/{table_name}")
async def table_schema_resource(table_name: str) -> str:
    """Expose column definitions and distinct categorical samples for a table."""
    schema = await fetch_table_schema(table_name)
    return json.dumps(schema, indent=2)


# ---------------------------------------------------------------------------
# MCP Tools
# ---------------------------------------------------------------------------


@mcp.tool
async def describe_tables(table_name: str = "employers") -> dict:
    """Return table columns, types, and sample categorical values before writing SQL."""
    overview = await fetch_table_overview()
    detail = await fetch_table_schema(table_name)
    return {"tables": overview, "detail": detail}


@mcp.tool
async def run_readonly_sql(query: str) -> dict:
    """Execute a read-only PostgreSQL SELECT query against allowed analytics tables.

    All queries are AST-validated, restricted to SELECT/CTE/UNION, capped at
    SQL_MAX_ROWS (default 100), and executed in a READ ONLY transaction with
    statement timeouts.
    """
    settings = get_settings()
    try:
        guarded = validate_and_rewrite_sql(
            query,
            allowed_tables=settings.allowed_tables,
            max_rows=settings.sql_max_rows,
        )
    except SQLGuardrailError as exc:
        logger.warning("Blocked SQL query: %s | reason=%s", query[:200], exc)
        return {"error": str(exc), "blocked": True}

    try:
        result = await execute_readonly_query(guarded)
        logger.info(
            "run_readonly_sql rows=%s elapsed_ms=%s clamped=%s",
            result["row_count"],
            result["elapsed_ms"],
            result["limit_clamped"],
        )
        return result
    except Exception as exc:
        logger.exception("SQL execution failed")
        return {"error": f"Query execution failed: {exc}", "blocked": False}


@mcp.tool
async def hybrid_search_employers(
    query: str,
    account_status: str | None = None,
    state: str | None = None,
    limit: int = 10,
) -> dict:
    """Search employers using hybrid keyword + trigram + pgvector RRF search.

    Optional filters:
    - account_status: e.g. 'Open' or 'Terminated'
    - state: 2-letter US state code, e.g. 'TX', 'CA', 'GA'
    - limit: max results (1..25)
    """
    result = await _hybrid_search(
        query,
        account_status=account_status,
        state=state,
        limit=limit,
    )
    logger.info(
        "hybrid_search mode=%s rows=%s elapsed_ms=%s",
        result["mode"],
        result["row_count"],
        result["elapsed_ms"],
    )
    return result


# ---------------------------------------------------------------------------
# MCP Prompts
# ---------------------------------------------------------------------------


@mcp.prompt
def analyze_employers(question: str) -> str:
    """Guide the assistant through schema inspection, hybrid search, and SQL analysis."""
    return (
        f"Answer this analytics question using the DataAnalyticsGateway tools:\n"
        f"Question: {question}\n\n"
        "Steps:\n"
        "1. Read `schema://tables/employers` (or call `describe_tables`) to check exact column names and values.\n"
        "2. If searching for specific companies or fuzzy names, call `hybrid_search_employers`.\n"
        "3. For counts, breakdowns, or date filters, call `run_readonly_sql`.\n"
        "4. Summarize the exact numbers and cite any row caps applied."
    )


# ---------------------------------------------------------------------------
# HTTP Health Route & Stateless Streamable HTTP App
# ---------------------------------------------------------------------------


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(_request: Request) -> JSONResponse:
    """Verify HTTP server and Postgres read-only pool readiness."""
    try:
        status = await check_health()
        return JSONResponse(status, status_code=200)
    except Exception as exc:
        return JSONResponse({"status": "error", "detail": str(exc)}, status_code=503)


def create_app():
    """Build the stateless Streamable HTTP ASGI application with Bearer auth."""
    settings = get_settings()
    return mcp.http_app(
        transport="streamable-http",
        stateless_http=True,
        allowed_hosts=settings.allowed_hosts_list,
        middleware=[
            Middleware(
                BearerAuthMiddleware,
                expected_token=lambda: get_settings().gateway_bearer_token,
            )
        ],
    )


app = create_app()


if __name__ == "__main__":
    import uvicorn

    cfg = get_settings()
    uvicorn.run(
        "gateway.server:app",
        host=cfg.gateway_host,
        port=cfg.gateway_port,
        reload=False,
    )
