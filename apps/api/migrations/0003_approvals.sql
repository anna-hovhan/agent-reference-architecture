-- Approval records for actions that need a human decision. A decision is a single conditional
-- UPDATE (status still pending, not expired, approver is not the requester), so it can be used
-- once.
CREATE TABLE IF NOT EXISTS approvals (
    id              text PRIMARY KEY,
    run_id          text NOT NULL,
    call_id         text NOT NULL,
    tool            text NOT NULL,
    args            jsonb NOT NULL,
    args_digest     text NOT NULL,
    reason          text NOT NULL,
    evidence        jsonb NOT NULL DEFAULT '[]'::jsonb,
    requester_id    text NOT NULL,
    requester_role  text NOT NULL,
    status          text NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected', 'expired')),
    approver_id     text,
    comment         text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    expires_at      timestamptz NOT NULL,
    decided_at      timestamptz,
    UNIQUE (run_id, call_id),
    CHECK (approver_id IS NULL OR approver_id <> requester_id)
);

CREATE INDEX IF NOT EXISTS approvals_status_idx ON approvals (status, created_at);
CREATE INDEX IF NOT EXISTS approvals_run_idx ON approvals (run_id);
