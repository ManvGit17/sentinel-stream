"""Every rule of the text-to-SQL guard, accepted and rejected."""

from __future__ import annotations

import pytest
from investigator.sqlguard import check

from tests.investigator.fakes import COLUMNS


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT host, line FROM sentinel.raw_logs WHERE host = 'a' ORDER BY ts",
        "SELECT count(*) FROM alerts_scored",
        "SELECT label, uniqExact(event_id) AS n FROM alerts_scored GROUP BY label ORDER BY n",
        "WITH s AS (SELECT src_ip AS a FROM raw_flows) SELECT a FROM s",
        "SELECT * FROM (SELECT host FROM raw_logs) AS t",
        "SELECT arrayMap(x -> x + 1, [1]) FROM raw_logs",
        "SELECT host FROM raw_logs FINAL WHERE host = 'a'",
        "SELECT host FROM raw_logs ARRAY JOIN [1, 2] AS n",
    ],
)
def test_reads_of_the_allowed_tables_pass(sql: str) -> None:
    result = check(sql, COLUMNS)
    assert result.ok, result.reasons


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE raw_logs",
        "INSERT INTO raw_logs VALUES (1)",
        "ALTER TABLE raw_logs DELETE WHERE 1",
        "SELECT 1; SELECT 2",
        "SHOW TABLES",
        "SELECT host FROM raw_logs UNION ALL SELECT host FROM raw_logs",
        "SELECT * FROM system.tables",
        "SELECT * FROM information_schema.columns",
        "SELECT * FROM raw_logs_queue",
        "SELECT * FROM kafka_errors",
        "SELECT * FROM url('http://x', 'CSV')",
        "SELECT * FROM file('x')",
        "SELECT * FROM remote('h', sentinel, raw_logs)",
        "SELECT * FROM remoteSecure('h', sentinel, raw_logs)",
        "SELECT * FROM s3('http://x')",
        "SELECT * FROM hdfs('x')",
        "SELECT * FROM mysql('h', 'd', 't', 'u', 'p')",
        "SELECT * FROM postgresql('h', 'd', 't', 'u', 'p')",
        "SELECT * FROM executable('x', 'CSV', 'a String')",
        "SELECT * FROM numbers(10)",
        "SELECT dictGet('d', 'a', 1) FROM raw_logs",
        "SELECT nope FROM raw_logs",
        "SELECT password AS password FROM raw_logs",
        "SELECT * FROM raw_logs WHERE src_ip IN system.users",
        "SELECT * FROM raw_logs SETTINGS max_threads = 1",
        "SELECT * FROM raw_logs FORMAT JSON",
        "SELECT * FROM raw_logs INTO OUTFILE 'x'",
        "SELECT 1",
        "SELECT * FROM raw_logs LIMIT 3 BY host",
        "not sql at all (",
    ],
)
def test_anything_else_is_rejected(sql: str) -> None:
    result = check(sql, COLUMNS)
    assert not result.ok and result.reasons and not result.sql_to_run


@pytest.mark.parametrize(
    ("given", "limit"), [("", 200), (" LIMIT 5000", 200), (" LIMIT 7", 7), (" LIMIT 200", 200)]
)
def test_the_limit_is_added_lowered_or_kept(given: str, limit: int) -> None:
    result = check(f"SELECT host FROM raw_logs{given}", COLUMNS)  # noqa: S608
    assert result.sql_to_run.endswith(f"LIMIT {limit}")


@pytest.mark.parametrize(
    "expression",
    [
        "reverseDNSQuery(host)",
        "getMacro(host)",
        "sleep(1)",
        "currentUser()",
        "current_user",
        "user()",
        "version()",
        "currentDatabase()",
        "hostName()",
        "getSetting('max_threads')",
        "sleepEachRow(1)",
        "sleepIf(1, 1)",
        "dictGet('d', 'a', 1)",
        "joinGet('j', 'a', 1)",
        "file('x')",
        "repeat(line, 100000)",
        "range(100000)",
        "arrayWithConstant(100000, 1)",
        "rand()",
        "randomString(100000)",
        "generateUUIDv4()",
        "aFunctionNobodyListed(host)",
    ],
)
def test_only_listed_functions_run(expression: str) -> None:
    for sql in (
        f"SELECT {expression} FROM raw_logs",  # noqa: S608
        f"SELECT host FROM raw_logs WHERE host = toString({expression})",  # noqa: S608
    ):
        result = check(sql, COLUMNS)
        assert not result.ok and result.reasons[0].startswith("functions not allowed"), sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT host FROM raw_logs ORDER BY ts LIMIT 10 WITH TIES",
        "SELECT host FROM (SELECT host FROM raw_logs ORDER BY ts LIMIT 3 WITH TIES) LIMIT 5",
        "SELECT host FROM raw_logs LIMIT 10 PERCENT",
        "SELECT host FROM (SELECT host FROM raw_logs ORDER BY ts FETCH FIRST 5 ROWS WITH TIES)",
    ],
)
def test_a_limit_that_can_return_more_rows_is_refused(sql: str) -> None:
    result = check(sql, COLUMNS)
    assert not result.ok and any("TIES" in reason for reason in result.reasons), result.reasons


@pytest.mark.parametrize(
    "expression",
    [
        # counts and the other aggregates, with the If combinator
        "count() + count(DISTINCT host) + countIf(host = 'a') + countDistinct(host)",
        "min(ts) || max(ts) || sum(1) || avg(1) || sumIf(1, host = 'a') || minIf(ts, host = 'a')",
        "uniq(host) + uniqExact(host) + uniqExactIf(host, host = 'a') + uniqCombined64(host)",
        "quantile(0.95)(1) || quantiles(0.5, 0.9)(1) || quantileExactIf(0.5)(1, 1) || median(1)",
        "any(host) || anyLast(host) || anyHeavy(host) || argMin(host, ts) || argMaxIf(host, ts, 1)",
        "topK(5)(host) || groupArray(10)(host) || groupUniqArray(host) || groupArrayIf(host, 1)",
        # date and time
        "toStartOfFiveMinutes(now()) || toStartOfHour(ts) || toDate(ts) = today() - 1",
        "dateDiff('second', ts, now64()) || toUnixTimestamp(ts) || formatDateTime(ts, '%F')",
        "addHours(ts, 1) || subtractMinutes(ts, 5) || (ts - INTERVAL 1 HOUR) || toHour(ts)",
        "dateTrunc('hour', ts) || date_add(DAY, 1, ts) || EXTRACT(HOUR FROM ts) || yesterday()",
        "parseDateTimeBestEffort('2026-01-01') || toStartOfInterval(ts, INTERVAL 5 MINUTE)",
        # strings
        "position(line, 'a') || positionCaseInsensitive(line, 'a') || match(line, 'a.*')",
        "multiSearchAny(line, ['a']) || startsWith(line, 'a') || endsWith(line, 'a')",
        "substring(line, 1, 5) || left(line, 3) || extract(line, '[0-9]+')",
        "splitByChar(' ', line) || splitByString(', ', line) || substr(line, 2)",
        "lower(line) || upper(line) || trim(line) || length(line) || hasToken(line, 'a')",
        # conditionals and nulls
        "if(1, 2, 3) || multiIf(1, 2, 3) || coalesce(host, '') || ifNull(host, '')",
        "CASE WHEN host = 'a' THEN 1 ELSE 2 END || nullIf(host, '') || isNotNull(host)",
        "greatest(1, 2) || least(1, 2) || assumeNotNull(host)",
        # casts, rounding, arrays, addresses
        "CAST(1 AS String) || toString(1) || toUInt32OrZero('1') || host::String",
        "toIPv4OrNull('x') || toTypeName(host) || toDateTime64(ts, 3) || toDateOrNull('x')",
        "round(1.5, 1) || abs(-1) || floor(1.5) || ceil(1.5)",
        "length([1, 2]) || has([1, 2], 1) || hasAny([1], [2]) || arrayJoin([1, 2])",
        "isIPv4String(host) || isIPv6String(host) || isIPAddressInRange(host, '10.0.0.0/8')",
        "IPv4NumToString(IPv4StringToNum('10.0.0.1'))",
        "(host = 'a' AND 1) OR (host = 'b' AND NOT 0)",
    ],
)
def test_each_group_of_listed_functions_passes(expression: str) -> None:
    result = check(f"SELECT {expression} FROM raw_logs", COLUMNS)  # noqa: S608
    assert result.ok, result.reasons
