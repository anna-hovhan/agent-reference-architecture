-- Knowledge base chunks with pgvector embeddings and full-text search.
-- The embedding size must match EMBEDDING_DIMENSIONS (512).
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS chunks (
    id              text PRIMARY KEY,
    doc_id          text NOT NULL,
    title           text NOT NULL,
    audience        text NOT NULL CHECK (audience IN ('viewer', 'agent', 'approver', 'admin')),
    audience_rank   smallint NOT NULL CHECK (audience_rank BETWEEN 0 AND 3),
    text            text NOT NULL,
    embedding       vector(512) NOT NULL,
    tsv             tsvector GENERATED ALWAYS AS (to_tsvector('english', title || ' ' || text)) STORED,
    corpus_version  text NOT NULL,
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS chunks_audience_rank_idx ON chunks (audience_rank);
CREATE INDEX IF NOT EXISTS chunks_tsv_idx ON chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS chunks_embedding_idx ON chunks USING hnsw (embedding vector_cosine_ops);
