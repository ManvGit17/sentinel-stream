-- One role per service, with the rights that service's statements need (docs/adr/0046).
-- Applied by `make pg-migrate`; safe to apply twice. No passwords here: `make pg-users` sets them.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'investigator_service') THEN
        CREATE ROLE investigator_service NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gateway_service') THEN
        CREATE ROLE gateway_service NOLOGIN;
    END IF;
END
$$;

-- Start from nothing, so applying the file again also removes a right that is no longer listed.
REVOKE ALL ON ALL TABLES IN SCHEMA investigator, gateway
    FROM investigator_service, gateway_service;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA investigator, gateway
    FROM investigator_service, gateway_service;

GRANT USAGE ON SCHEMA investigator TO investigator_service, gateway_service;
GRANT USAGE ON SCHEMA gateway TO gateway_service;
-- LangGraph creates and migrates its checkpoint tables there.
GRANT USAGE, CREATE ON SCHEMA public TO investigator_service;

-- The investigator: it reads decisions and never writes one, and can add audit rows but not
-- change them.
GRANT SELECT, INSERT, UPDATE ON
    investigator.incidents, investigator.reports, investigator.proposals,
    investigator.llm_exchange, investigator.service_info
    TO investigator_service;
GRANT SELECT, INSERT, DELETE ON investigator.steps TO investigator_service;
GRANT SELECT ON investigator.decisions TO investigator_service;
GRANT SELECT, INSERT ON investigator.action_audit TO investigator_service;
GRANT SELECT, UPDATE ON investigator.followups, investigator.requeue_requests
    TO investigator_service;
GRANT INSERT ON investigator.admission_log TO investigator_service;
GRANT USAGE ON SEQUENCE investigator.admission_log_id_seq TO investigator_service;

-- The gateway: it records decisions, questions and requeue requests, and never an audit row.
GRANT SELECT ON
    investigator.incidents, investigator.reports, investigator.proposals, investigator.steps,
    investigator.decisions, investigator.action_audit, investigator.followups,
    investigator.service_info
    TO gateway_service;
-- SELECT ... FOR UPDATE needs one column it may update.
GRANT UPDATE (error) ON investigator.incidents TO gateway_service;
GRANT INSERT ON investigator.decisions, investigator.followups, investigator.requeue_requests
    TO gateway_service;
GRANT USAGE ON SEQUENCE investigator.requeue_requests_id_seq TO gateway_service;
GRANT SELECT, UPDATE (password_hash) ON gateway.users TO gateway_service;
