import re

from scripts.ch_migrate import MIGRATIONS, guard


def _files() -> list[tuple[bool, list[str]]]:
    """(guarded by `-- only-if:`, statements) per migration, in order."""
    files = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        sql = re.sub(r"--.*", "", text)
        files.append((guard(text) is not None, [s.strip() for s in sql.split(";") if s.strip()]))
    return files


def _statements() -> list[str]:
    return [statement for _, statements in _files() for statement in statements]


def test_every_statement_is_repeatable() -> None:
    assert _statements()
    for guarded, statements in _files():
        for s in statements:
            # GRANT is repeatable by nature: granting what is already granted changes nothing.
            # DROP is only allowed in a guarded file, which stops running once applied.
            drop = guarded and s.startswith("DROP TABLE IF EXISTS ")
            assert drop or "IF NOT EXISTS" in s or s.startswith("GRANT "), s


def test_raw_flows_consumer_reads_small_blocks() -> None:
    """The default block of about a million flow rows exceeds the server's memory cap (ADR 0041)."""
    queue = [s for s in _statements() if "EXISTS sentinel.raw_flows_queue (" in s][-1]
    block = re.search(r"kafka_max_block_size = (\d+)", queue)
    assert block and int(block[1]) <= 16384
    newest = sorted(MIGRATIONS.glob("*_raw_flows_block_size.sql"))[-1].read_text(encoding="utf-8")
    condition = guard(newest)
    assert condition and f"kafka_max_block_size = {block[1]}" in condition


def test_every_kafka_queue_has_an_error_view() -> None:
    sql = "\n".join(_statements())
    queues = set(re.findall(r"CREATE TABLE IF NOT EXISTS (sentinel\.\w+_queue)", sql))
    with_errors = {
        match[1]
        for statement in _statements()
        if "TO sentinel.kafka_errors" in statement
        and (match := re.search(r"FROM (sentinel\.\w+_queue)", statement))
    }
    assert queues
    assert queues == with_errors


def test_incidents_table_keeps_the_highest_revision() -> None:
    sql = "\n".join(_statements())
    assert "ReplacingMergeTree(revision)" in sql
    assert "sentinel.incidents_open_queue" in sql
