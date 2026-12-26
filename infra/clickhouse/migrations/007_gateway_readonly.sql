-- The gateway's read-only access (docs/adr/0032). No secrets: the user itself is created by
-- `make ch-gateway-user` from .env. No max_result_rows: the client library reads all of
-- system.settings when it connects; every gateway query is fixed and has its own LIMIT.
CREATE SETTINGS PROFILE IF NOT EXISTS gateway_ro_profile SETTINGS
    max_execution_time = 5,
    max_memory_usage = 268435456,
    readonly = 1;

CREATE ROLE IF NOT EXISTS gateway_ro_role;

GRANT SELECT ON sentinel.alerts_scored TO gateway_ro_role;
GRANT SELECT ON sentinel.incidents_open TO gateway_ro_role;
