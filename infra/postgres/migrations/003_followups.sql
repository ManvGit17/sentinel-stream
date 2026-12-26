-- What the gateway and the investigator exchange beyond the investigator's own tables (docs/adr/0032,
-- 0035, 0036): follow-up questions, requeue requests, the service's own state, decision notes.
CREATE TABLE IF NOT EXISTS investigator.followups (
    id uuid PRIMARY KEY,
    incident_id uuid NOT NULL,
    revision integer NOT NULL,
    question text NOT NULL CHECK (char_length(question) <= 500),
    asked_by text NOT NULL,
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'waiting_llm', 'answered', 'failed', 'refused')),
    answer_md text,
    citations jsonb NOT NULL DEFAULT '[]',
    reason text,
    created_at timestamptz NOT NULL DEFAULT now(),
    answered_at timestamptz
);
CREATE INDEX IF NOT EXISTS followups_status ON investigator.followups (status);

CREATE TABLE IF NOT EXISTS investigator.requeue_requests (
    id bigserial PRIMARY KEY,
    incident_id uuid NOT NULL,
    requested_by text NOT NULL,
    requested_at timestamptz NOT NULL DEFAULT now(),
    handled_at timestamptz
);

-- One row, written by the running agent service; the gateway reads it.
CREATE TABLE IF NOT EXISTS investigator.service_info (
    only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    llm_backend text NOT NULL,
    budget_exhausted boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE investigator.decisions ADD COLUMN IF NOT EXISTS note text;
