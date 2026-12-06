"""Load and clean EmployerList.xlsx into PostgreSQL (+ optional vector embeddings).

Usage:
    ./venv/bin/python -m scripts.ingest_employers --truncate --skip-embeddings
    ./venv/bin/python -m scripts.ingest_employers --truncate
"""

from __future__ import annotations

import argparse
import logging
import re
import time
from pathlib import Path

import pandas as pd
import psycopg
from pgvector.psycopg import register_vector

from gateway.config import get_settings
from gateway.embeddings import get_embedding_client

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

DEFAULT_EXCEL_PATH = Path(__file__).resolve().parent.parent / "EmployerList.xlsx"

WORKFORCE_MIN_MAP = {
    "5 to 9": 5,
    "10 to 19": 10,
    "20 to 99": 20,
    "100 to 499": 100,
    "500 to 999": 500,
    "1,000 to 2,499": 1000,
    "2,500 to 4,999": 2500,
    "5,000 to 9,999": 5000,
    "10,000 and over": 10000,
}


def _clean_str(val: object) -> str | None:
    if pd.isna(val):
        return None
    text = str(val).strip()
    return text or None


def _parse_bool(val: object) -> bool | None:
    text = _clean_str(val)
    if text is None:
        return None
    lower = text.lower()
    if lower in {"yes", "true", "1", "y"}:
        return True
    if lower in {"no", "false", "0", "n"}:
        return False
    return None


def _parse_date(val: object):
    if pd.isna(val):
        return None
    dt = pd.to_datetime(val, errors="coerce")
    return None if pd.isna(dt) else dt.date()


def _parse_states(val: object) -> list[str]:
    text = _clean_str(val)
    if not text:
        return []
    return [part.strip().upper() for part in re.split(r"[,;]+", text) if part.strip()]


def build_search_document(row: dict) -> str:
    """Create a rich text string used for semantic vector embeddings."""
    parts = [f"Employer: {row['employer']}"]
    if row["doing_business_as"]:
        parts.append(f"DBA: {row['doing_business_as']}")
    if row["account_status"]:
        parts.append(f"Status: {row['account_status']}")
    if row["workforce_size"]:
        parts.append(f"Workforce: {row['workforce_size']}")
    if row["hiring_site_locations"]:
        parts.append(f"Locations: {row['hiring_site_locations']}")
    return " | ".join(parts)


def prepare_records(excel_path: Path, limit: int | None = None) -> list[dict]:
    """Read Excel and normalize rows into clean typed dictionaries."""
    t0 = time.perf_counter()
    df = pd.read_excel(excel_path)
    if limit is not None:
        df = df.head(limit)

    records: list[dict] = []
    for raw in df.to_dict(orient="records"):
        employer = _clean_str(raw.get("Employer"))
        if not employer:
            continue

        workforce_size = _clean_str(raw.get("Workforce Size"))
        hiring_locations = _clean_str(raw.get("Hiring Site Locations"))

        record = {
            "employer": employer,
            "doing_business_as": _clean_str(raw.get("Doing Business As")),
            "account_status": _clean_str(raw.get("Account Status")),
            "opted_everify_plus": _parse_bool(raw.get("Opted into E-Verify+")),
            "date_enrolled": _parse_date(raw.get("Date Enrolled")),
            "date_terminated": _parse_date(raw.get("Date Terminated")),
            "last_updated_date": _parse_date(raw.get("Last Updated Date")),
            "workforce_size": workforce_size,
            "workforce_min_estimate": WORKFORCE_MIN_MAP.get(workforce_size) if workforce_size else None,
            "hiring_site_locations": hiring_locations,
            "hiring_states": _parse_states(hiring_locations),
            "num_hiring_sites": int(raw.get("Number of Hiring Sites") or 0),
            "num_records": int(raw.get("Number of Records") or 0),
        }
        record["search_document"] = build_search_document(record)
        records.append(record)

    logger.info("Parsed %d rows from %s in %.2fs", len(records), excel_path.name, time.perf_counter() - t0)
    return records


def ingest(excel_path: Path, truncate: bool, skip_embeddings: bool, limit: int | None, batch_size: int) -> None:
    """Insert cleaned employer rows (and optional embeddings) into Postgres."""
    settings = get_settings()
    records = prepare_records(excel_path, limit=limit)
    if not records:
        logger.warning("No records found to ingest.")
        return

    vectors: list[list[float] | None] = [None] * len(records)
    if not skip_embeddings:
        emb_client = get_embedding_client()
        if emb_client.enabled:
            logger.info("Generating %s embeddings for %d rows...", emb_client.provider, len(records))
            t_emb = time.perf_counter()
            docs = [r["search_document"] for r in records]
            vectors = emb_client.embed_texts(docs, batch_size=batch_size)
            logger.info("Generated %d embeddings in %.2fs", len(vectors), time.perf_counter() - t_emb)
        else:
            logger.info("EMBEDDING_PROVIDER=%s; skipping embeddings.", emb_client.provider)

    insert_sql = """
        INSERT INTO employers (
            employer, doing_business_as, account_status, opted_everify_plus,
            date_enrolled, date_terminated, last_updated_date, workforce_size,
            workforce_min_estimate, hiring_site_locations, hiring_states,
            num_hiring_sites, num_records, search_document, embedding
        ) VALUES (
            %(employer)s, %(doing_business_as)s, %(account_status)s, %(opted_everify_plus)s,
            %(date_enrolled)s, %(date_terminated)s, %(last_updated_date)s, %(workforce_size)s,
            %(workforce_min_estimate)s, %(hiring_site_locations)s, %(hiring_states)s,
            %(num_hiring_sites)s, %(num_records)s, %(search_document)s, %(embedding)s
        )
    """

    t_db = time.perf_counter()
    with psycopg.connect(settings.admin_database_url) as conn:
        register_vector(conn)
        with conn.cursor() as cur:
            if truncate:
                cur.execute("TRUNCATE TABLE employers RESTART IDENTITY;")
            for start in range(0, len(records), batch_size):
                chunk = []
                for rec, vec in zip(records[start : start + batch_size], vectors[start : start + batch_size]):
                    row_payload = dict(rec)
                    row_payload["embedding"] = vec
                    chunk.append(row_payload)
                cur.executemany(insert_sql, chunk)
        conn.commit()

    logger.info("Inserted %d rows into Postgres in %.2fs", len(records), time.perf_counter() - t_db)


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest EmployerList.xlsx into PostgreSQL.")
    parser.add_argument("--excel", type=Path, default=DEFAULT_EXCEL_PATH)
    parser.add_argument("--truncate", action="store_true", help="Clear existing employers table first.")
    parser.add_argument("--skip-embeddings", action="store_true", help="Load rows without vector embeddings.")
    parser.add_argument("--limit", type=int, default=None, help="Optional max rows to ingest (for quick dev).")
    parser.add_argument("--batch-size", type=int, default=500)
    args = parser.parse_args()

    ingest(
        excel_path=args.excel,
        truncate=args.truncate,
        skip_embeddings=args.skip_embeddings,
        limit=args.limit,
        batch_size=args.batch_size,
    )


if __name__ == "__main__":
    main()
