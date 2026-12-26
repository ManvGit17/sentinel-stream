-- The investigator's read-only access (docs/adr/0029). No secrets: the user itself is created by
-- `make ch-agent-user` from .env.
CREATE SETTINGS PROFILE IF NOT EXISTS agent_ro_profile SETTINGS
    max_execution_time = 5,
    max_rows_to_read = 5000000,
    max_bytes_to_read = 500000000,
    max_result_rows = 1000,
    result_overflow_mode = 'throw',
    max_memory_usage = 268435456,
    readonly = 1;

CREATE ROLE IF NOT EXISTS agent_ro_role;

GRANT SELECT ON sentinel.raw_flows TO agent_ro_role;
GRANT SELECT ON sentinel.raw_logs TO agent_ro_role;
GRANT SELECT ON sentinel.alerts_scored TO agent_ro_role;
GRANT SELECT ON sentinel.incidents_open TO agent_ro_role;
