"""Unit and ASGI-level tests for SQL guardrails and Bearer authentication."""

from __future__ import annotations

import pytest
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.applications import Starlette
import httpx

from gateway.auth import BearerAuthMiddleware
from gateway.sql_guard import SQLGuardrailError, validate_and_rewrite_sql


# ---------------------------------------------------------------------------
# SQL Guardrail Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "SELECT employer, account_status FROM employers WHERE 'TX' = ANY(hiring_states)",
        "SELECT account_status, COUNT(*) AS total FROM employers GROUP BY account_status",
        "WITH big AS (SELECT * FROM employers WHERE workforce_min_estimate >= 1000) SELECT COUNT(*) FROM big",
        "SELECT employer FROM employers WHERE account_status = 'Open' UNION ALL SELECT employer FROM employers WHERE account_status = 'Terminated'",
    ],
)
def test_valid_readonly_queries_pass_and_get_limit(query: str) -> None:
    guarded = validate_and_rewrite_sql(query, allowed_tables=("employers",), max_rows=100)
    assert "LIMIT 100" in guarded.sql.upper()
    assert guarded.limit_applied == 100
    assert guarded.limit_clamped is True


def test_explicit_small_limit_is_preserved() -> None:
    guarded = validate_and_rewrite_sql(
        "SELECT employer FROM employers LIMIT 15",
        allowed_tables=("employers",),
        max_rows=100,
    )
    assert "LIMIT 15" in guarded.sql.upper()
    assert guarded.limit_applied == 15
    assert guarded.limit_clamped is False


def test_oversized_limit_is_clamped() -> None:
    guarded = validate_and_rewrite_sql(
        "SELECT employer FROM employers LIMIT 50000",
        allowed_tables=("employers",),
        max_rows=100,
    )
    assert "LIMIT 100" in guarded.sql.upper()
    assert guarded.limit_applied == 100
    assert guarded.limit_clamped is True


@pytest.mark.parametrize(
    "bad_query",
    [
        "",
        "   ",
        "DELETE FROM employers",
        "UPDATE employers SET account_status = 'Closed'",
        "INSERT INTO employers (employer) VALUES ('Evil Corp')",
        "DROP TABLE employers",
        "TRUNCATE TABLE employers",
        "ALTER TABLE employers ADD COLUMN pwned TEXT",
        "COPY employers TO '/tmp/out.csv'",
        "SELECT * FROM employers; DROP TABLE employers;",
        "SELECT * INTO temp_copy FROM employers",
        "SELECT pg_sleep(10) FROM employers",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT * FROM pg_catalog.pg_roles",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM notes",
        "SELECT * FROM employers FOR UPDATE",
    ],
)
def test_destructive_and_disallowed_queries_are_blocked(bad_query: str) -> None:
    with pytest.raises(SQLGuardrailError):
        validate_and_rewrite_sql(bad_query, allowed_tables=("employers",), max_rows=100)


# ---------------------------------------------------------------------------
# Auth Middleware Tests
# ---------------------------------------------------------------------------


def _build_test_asgi_app(token: str = "secret-test-token") -> BearerAuthMiddleware:
    async def mcp_ok(_request):
        return JSONResponse({"ok": True})

    async def health_ok(_request):
        return JSONResponse({"status": "ok"})

    starlette_app = Starlette(
        routes=[
            Route("/mcp", mcp_ok, methods=["POST"]),
            Route("/healthz", health_ok, methods=["GET"]),
        ]
    )
    return BearerAuthMiddleware(starlette_app, expected_token=token)


@pytest.mark.asyncio
async def test_bearer_auth_blocks_missing_and_invalid_tokens() -> None:
    app = _build_test_asgi_app("super-secret-token")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Missing token -> 401
        r1 = await client.post("/mcp", json={})
        assert r1.status_code == 401

        # Wrong token -> 401
        r2 = await client.post("/mcp", json={}, headers={"Authorization": "Bearer wrong"})
        assert r2.status_code == 401

        # Health endpoint exempt -> 200
        r3 = await client.get("/healthz")
        assert r3.status_code == 200

        # Valid token -> 200
        r4 = await client.post(
            "/mcp",
            json={},
            headers={"Authorization": "Bearer super-secret-token"},
        )
        assert r4.status_code == 200
