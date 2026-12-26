"""No SQL built from strings in the gateway, and the committed OpenAPI file is current."""

from __future__ import annotations

import ast
import json
import re
from datetime import datetime, timedelta, timezone

from gateway.app import router
from gateway.ch import as_utc
from investigator.config import ROOT

from tests.gateway import fakes

SOURCES = ROOT / "services" / "gateway" / "src" / "gateway"
OPENAPI = ROOT / "services" / "gateway" / "openapi.json"


def test_no_sql_is_built_from_strings() -> None:
    offenders = []
    for path in SOURCES.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.JoinedStr):
                continue
            text = "".join(str(v.value) for v in node.values if isinstance(v, ast.Constant)).upper()
            if "SELECT " in text or "INSERT " in text:
                offenders.append(f"{path.name}:{node.lineno}")
    assert not offenders


def openapi_text() -> str:
    schema = fakes.build().client.app.openapi()  # type: ignore[attr-defined]
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def test_the_committed_openapi_file_is_current() -> None:
    """Refresh with: uv run python -m tests.gateway.test_static"""
    assert OPENAPI.read_text(encoding="utf-8") == openapi_text()


if __name__ == "__main__":
    OPENAPI.write_text(openapi_text(), encoding="utf-8", newline="\n")


def test_alert_times_are_returned_as_utc() -> None:
    naive = datetime(2026, 12, 24, 18, 39, 33)
    assert as_utc(naive).isoformat() == "2026-12-24T18:39:33+00:00"
    aware = naive.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert as_utc(aware) is aware


def test_the_console_forwards_only_the_api_routes() -> None:
    """/metrics stays on the gateway's own port and /healthz is for the container runtime."""
    config = (ROOT / "console" / "next.config.ts").read_text(encoding="utf-8")
    sources = re.findall(r'"/api/([^"]*)"', config)
    patterns = [
        re.compile("/" + re.sub(r":path\*", ".*", re.sub(r"/:path\*$", "(/.*)?", s)) + "$")
        for s in sources
    ]
    private = {"/healthz", "/metrics"}
    for route in router.routes:
        path = re.sub(r"\{[^}]+\}", "x", route.path)  # type: ignore[attr-defined]
        assert any(p.match(path) for p in patterns) == (path not in private), path
    for hidden in ("/docs", "/openapi.json", "/redoc", "/metrics", "/healthz"):
        assert not any(p.match(hidden) for p in patterns), hidden
