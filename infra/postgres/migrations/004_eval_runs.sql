-- Evaluation runs (docs/adr/0037). A row with eval_run set was written by `make eval-agents`, not
-- by the service; the gateway does not show it. The four runs of a case share one incident id, so
-- uniqueness includes eval_run. NULLS NOT DISTINCT keeps the service's one row per revision.
ALTER TABLE investigator.reports ADD COLUMN IF NOT EXISTS eval_run text;
ALTER TABLE investigator.steps ADD COLUMN IF NOT EXISTS eval_run text;
ALTER TABLE investigator.proposals ADD COLUMN IF NOT EXISTS eval_run text;

ALTER TABLE investigator.reports DROP CONSTRAINT IF EXISTS reports_pkey;
ALTER TABLE investigator.reports ADD CONSTRAINT reports_run_key
    UNIQUE NULLS NOT DISTINCT (incident_id, revision, eval_run);
ALTER TABLE investigator.steps DROP CONSTRAINT IF EXISTS steps_pkey;
ALTER TABLE investigator.steps ADD CONSTRAINT steps_run_key
    UNIQUE NULLS NOT DISTINCT (incident_id, revision, seq, eval_run);
