import re

from scripts.ch_migrate import MIGRATIONS


def _statements() -> list[str]:
    statements = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        sql = re.sub(r"--.*", "", path.read_text(encoding="utf-8"))
        statements += [s.strip() for s in sql.split(";") if s.strip()]
    return statements


def test_every_statement_is_repeatable() -> None:
    assert _statements()
    assert all("IF NOT EXISTS" in s for s in _statements())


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
