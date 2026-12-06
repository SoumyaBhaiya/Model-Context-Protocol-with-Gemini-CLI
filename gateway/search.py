"""Hybrid keyword + trigram + pgvector search using Reciprocal Rank Fusion (RRF)."""

from __future__ import annotations

import time
from typing import Any

from pgvector import Vector

from gateway.db import get_pool, serialize_rows
from gateway.embeddings import get_embedding_client

RRF_K = 60


async def hybrid_search_employers(
    query: str,
    *,
    account_status: str | None = None,
    state: str | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Search employers by combining Postgres full-text/trigram and pgvector similarity."""
    clean_query = query.strip()
    if not clean_query:
        raise ValueError("Search query cannot be empty.")

    safe_limit = max(1, min(limit, 25))
    candidate_k = max(40, safe_limit * 4)
    state_filter = state.strip().upper() if state and state.strip() else None
    status_filter = account_status.strip() if account_status and account_status.strip() else None

    emb_client = get_embedding_client()
    query_vec = emb_client.embed_query(clean_query)

    pool = await get_pool()
    t0 = time.perf_counter()

    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            if query_vec is not None:
                # Check if table actually has populated embeddings before running vector leg
                await cur.execute("SELECT EXISTS(SELECT 1 FROM employers WHERE embedding IS NOT NULL LIMIT 1) AS has_vec")
                has_vec_row = await cur.fetchone()
                use_vector = bool(has_vec_row and has_vec_row["has_vec"])
            else:
                use_vector = False

            if use_vector and query_vec is not None:
                sql = """
                    WITH base AS (
                        SELECT
                            id, employer, doing_business_as, account_status,
                            opted_everify_plus, workforce_size, hiring_states,
                            num_hiring_sites, num_records, date_enrolled,
                            search_tsv, embedding
                        FROM employers
                        WHERE (%(status)s::text IS NULL OR account_status ILIKE %(status)s)
                          AND (%(state)s::text IS NULL OR %(state)s = ANY(hiring_states))
                    ),
                    kw AS (
                        SELECT
                            id,
                            ROW_NUMBER() OVER (
                                ORDER BY (
                                    ts_rank_cd(search_tsv, websearch_to_tsquery('english', %(q)s)) * 2.0
                                    + GREATEST(
                                        similarity(employer, %(q)s),
                                        COALESCE(similarity(doing_business_as, %(q)s), 0)
                                    )
                                ) DESC
                            ) AS kw_rank
                        FROM base
                        WHERE search_tsv @@ websearch_to_tsquery('english', %(q)s)
                           OR employer ILIKE '%%' || %(q)s || '%%'
                           OR doing_business_as ILIKE '%%' || %(q)s || '%%'
                           OR similarity(employer, %(q)s) > 0.2
                        LIMIT %(cand_k)s
                    ),
                    vec AS (
                        SELECT
                            id,
                            ROW_NUMBER() OVER (ORDER BY embedding <=> %(vec)s) AS vec_rank
                        FROM base
                        WHERE embedding IS NOT NULL
                        ORDER BY embedding <=> %(vec)s
                        LIMIT %(cand_k)s
                    ),
                    fused AS (
                        SELECT
                            COALESCE(kw.id, vec.id) AS id,
                            (
                                COALESCE(1.0 / (%(rrf_k)s + kw.kw_rank), 0.0) +
                                COALESCE(1.0 / (%(rrf_k)s + vec.vec_rank), 0.0)
                            ) AS rrf_score,
                            kw.kw_rank,
                            vec.vec_rank
                        FROM kw
                        FULL OUTER JOIN vec ON kw.id = vec.id
                    )
                    SELECT
                        b.id,
                        b.employer,
                        b.doing_business_as,
                        b.account_status,
                        b.opted_everify_plus,
                        b.workforce_size,
                        b.hiring_states,
                        b.num_hiring_sites,
                        b.num_records,
                        b.date_enrolled,
                        ROUND(f.rrf_score::numeric, 6) AS rrf_score,
                        f.kw_rank,
                        f.vec_rank
                    FROM fused f
                    JOIN base b ON b.id = f.id
                    ORDER BY f.rrf_score DESC, b.num_hiring_sites DESC
                    LIMIT %(lim)s
                """
                params = {
                    "q": clean_query,
                    "vec": Vector(query_vec),
                    "status": status_filter,
                    "state": state_filter,
                    "cand_k": candidate_k,
                    "rrf_k": RRF_K,
                    "lim": safe_limit,
                }
                mode = "hybrid_rrf"
            else:
                sql = """
                    SELECT
                        id,
                        employer,
                        doing_business_as,
                        account_status,
                        opted_everify_plus,
                        workforce_size,
                        hiring_states,
                        num_hiring_sites,
                        num_records,
                        date_enrolled,
                        ROUND((
                            ts_rank_cd(search_tsv, websearch_to_tsquery('english', %(q)s)) * 2.0
                            + GREATEST(
                                similarity(employer, %(q)s),
                                COALESCE(similarity(doing_business_as, %(q)s), 0)
                            )
                        )::numeric, 6) AS keyword_score
                    FROM employers
                    WHERE (%(status)s::text IS NULL OR account_status ILIKE %(status)s)
                      AND (%(state)s::text IS NULL OR %(state)s = ANY(hiring_states))
                      AND (
                            search_tsv @@ websearch_to_tsquery('english', %(q)s)
                            OR employer ILIKE '%%' || %(q)s || '%%'
                            OR doing_business_as ILIKE '%%' || %(q)s || '%%'
                            OR similarity(employer, %(q)s) > 0.2
                      )
                    ORDER BY keyword_score DESC, num_hiring_sites DESC
                    LIMIT %(lim)s
                """
                params = {
                    "q": clean_query,
                    "status": status_filter,
                    "state": state_filter,
                    "lim": safe_limit,
                }
                mode = "keyword_trigram_fallback"

            await cur.execute(sql, params)
            rows = serialize_rows(await cur.fetchall())

    return {
        "query": clean_query,
        "mode": mode,
        "filters": {"account_status": status_filter, "state": state_filter},
        "row_count": len(rows),
        "results": rows,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
    }
