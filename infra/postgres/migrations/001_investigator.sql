-- The investigator's tables (docs/architecture.md). Applied by `make pg-migrate`.
CREATE SCHEMA IF NOT EXISTS investigator;

CREATE TABLE IF NOT EXISTS investigator.incidents (
    incident_id uuid NOT NULL,
    revision integer NOT NULL,
    payload jsonb NOT NULL,
    status text NOT NULL,  -- queued, running, waiting_llm, awaiting_approval, done, degraded, cached, failed
    fingerprint text NOT NULL,
    enqueued_at timestamptz NOT NULL,
    started_at timestamptz,
    released_at timestamptz,  -- when the run stopped counting toward the concurrency cap
    finished_at timestamptz,
    degraded boolean NOT NULL DEFAULT false,
    needs_full_run boolean NOT NULL DEFAULT false,
    error text,
    PRIMARY KEY (incident_id, revision)
);
CREATE INDEX IF NOT EXISTS incidents_status ON investigator.incidents (status);

CREATE TABLE IF NOT EXISTS investigator.reports (
    incident_id uuid NOT NULL,
    revision integer NOT NULL,
    verdict jsonb,
    report_md text NOT NULL,
    techniques text[] NOT NULL,
    citations jsonb NOT NULL,
    unsupported_claims jsonb NOT NULL,
    models jsonb NOT NULL,
    estimated_tokens integer NOT NULL,
    estimated_cost_usd numeric(12, 6) NOT NULL,
    degraded boolean NOT NULL,
    cached_from text,  -- "<incident_id>:<revision>" of the full report that was reused
    langfuse_trace_id text,
    prompt_versions jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (incident_id, revision)
);

CREATE TABLE IF NOT EXISTS investigator.steps (
    incident_id uuid NOT NULL,
    revision integer NOT NULL,
    seq integer NOT NULL,
    node text NOT NULL,
    started_at timestamptz NOT NULL,
    ended_at timestamptz NOT NULL,
    llm_request_ids text[] NOT NULL,
    note text NOT NULL,
    PRIMARY KEY (incident_id, revision, seq)
);

CREATE TABLE IF NOT EXISTS investigator.proposals (
    proposal_id uuid PRIMARY KEY,
    incident_id uuid NOT NULL,
    revision integer NOT NULL,
    action_type text NOT NULL,
    target text NOT NULL,
    rationale text NOT NULL,
    evidence_id text NOT NULL,
    gate_allowed boolean NOT NULL,
    gate_reason text NOT NULL,
    status text NOT NULL  -- proposed, blocked, approved, rejected
);

CREATE TABLE IF NOT EXISTS investigator.decisions (
    proposal_id uuid PRIMARY KEY REFERENCES investigator.proposals (proposal_id),
    incident_id uuid NOT NULL,
    decision text NOT NULL CHECK (decision IN ('approved', 'rejected')),
    analyst text NOT NULL,
    decided_at timestamptz NOT NULL DEFAULT now()
);

-- Append-only by convention: the code inserts and never updates or deletes.
CREATE TABLE IF NOT EXISTS investigator.action_audit (
    proposal_id uuid PRIMARY KEY,
    incident_id uuid NOT NULL,
    revision integer NOT NULL,
    event_id uuid NOT NULL,
    action_type text NOT NULL,
    target text NOT NULL,
    decision text NOT NULL,
    decided_by text NOT NULL,
    decided_at timestamptz NOT NULL,
    simulated boolean NOT NULL CHECK (simulated),
    message jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS investigator.admission_log (
    id bigserial PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    incident_id uuid NOT NULL,
    revision integer NOT NULL,
    top jsonb NOT NULL,  -- the first queue members and their scores, the started one first
    queued integer NOT NULL,
    active_before integer NOT NULL,
    mode text NOT NULL,  -- full, degraded, cached
    budget_spent_usd numeric(12, 6) NOT NULL
);

CREATE TABLE IF NOT EXISTS investigator.llm_exchange (
    request_id text PRIMARY KEY,
    role text NOT NULL,
    incident_id uuid NOT NULL,
    thread_id text NOT NULL,
    node text NOT NULL,
    body jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('pending', 'answered', 'rejected')),
    response jsonb,
    answered_model text,
    created_at timestamptz NOT NULL DEFAULT now(),
    answered_at timestamptz,
    reject_count integer NOT NULL DEFAULT 0,
    reject_reasons jsonb NOT NULL DEFAULT '[]',
    usage_claimed boolean NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS llm_exchange_thread ON investigator.llm_exchange (thread_id);
