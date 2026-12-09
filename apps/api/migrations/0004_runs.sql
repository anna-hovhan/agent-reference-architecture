-- Which user started which run, so GET /api/runs can list a user's own runs. Ids only: the
-- question, status and actions stay in the run's checkpoint.
CREATE TABLE IF NOT EXISTS runs (
    seq         bigserial UNIQUE,
    run_id      text PRIMARY KEY,
    user_id     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS runs_user_idx ON runs (user_id, seq DESC);
