-- Database initialization for the Data & Analytics Gateway
-- Runs automatically on first Postgres container boot.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS employers (
    id                      BIGSERIAL PRIMARY KEY,
    employer                TEXT NOT NULL,
    doing_business_as       TEXT,
    account_status          TEXT,
    opted_everify_plus      BOOLEAN,
    date_enrolled           DATE,
    date_terminated         DATE,
    last_updated_date       DATE,
    workforce_size          TEXT,
    workforce_min_estimate  INTEGER,
    hiring_site_locations   TEXT,
    hiring_states           TEXT[] NOT NULL DEFAULT '{}',
    num_hiring_sites        INTEGER NOT NULL DEFAULT 0,
    num_records             INTEGER NOT NULL DEFAULT 0,
    search_document         TEXT NOT NULL DEFAULT '',
    search_tsv              TSVECTOR GENERATED ALWAYS AS (
                                to_tsvector(
                                    'english',
                                    coalesce(employer, '') || ' ' ||
                                    coalesce(doing_business_as, '') || ' ' ||
                                    coalesce(hiring_site_locations, '')
                                )
                            ) STORED,
    embedding               VECTOR(384)
);

-- Indexes for analytical queries, text search, trigram fuzzy match, and vector search
CREATE INDEX IF NOT EXISTS idx_employers_status ON employers (account_status);
CREATE INDEX IF NOT EXISTS idx_employers_workforce ON employers (workforce_size);
CREATE INDEX IF NOT EXISTS idx_employers_date_enrolled ON employers (date_enrolled);
CREATE INDEX IF NOT EXISTS idx_employers_states_gin ON employers USING GIN (hiring_states);
CREATE INDEX IF NOT EXISTS idx_employers_tsv_gin ON employers USING GIN (search_tsv);
CREATE INDEX IF NOT EXISTS idx_employers_name_trgm ON employers USING GIN (employer gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_employers_dba_trgm ON employers USING GIN (doing_business_as gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_employers_embedding_hnsw
    ON employers USING hnsw (embedding vector_cosine_ops);

-- Dedicated least-privilege read-only role for MCP query execution
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'analytics_ro') THEN
        CREATE ROLE analytics_ro LOGIN PASSWORD 'analytics_ro_dev_pass';
    END IF;
END
$$;

GRANT CONNECT ON DATABASE analytics TO analytics_ro;
GRANT USAGE ON SCHEMA public TO analytics_ro;
GRANT SELECT ON TABLE employers TO analytics_ro;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
