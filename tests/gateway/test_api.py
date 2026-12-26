"""Incidents, decisions, follow-ups and requeue against the fake store."""

from __future__ import annotations

import pytest

from tests.gateway import fakes

BASE = f"/incidents/{fakes.INCIDENT}"


def logged_in(**store: object) -> fakes.App:
    app = fakes.build(**store)
    app.login()
    return app


def decide(app: fakes.App, proposal: str, decision: str = "approved", incident: str = "") -> int:
    base = f"/incidents/{incident}" if incident else BASE
    return app.client.post(
        f"{base}/decision",
        json={"proposal_id": proposal, "decision": decision},
        headers=fakes.HEADERS,
    ).status_code


def test_list_filters_and_shapes_the_rows() -> None:
    app = logged_in()
    [item] = app.client.get("/incidents", params={"severity": "high"}).json()["items"]
    assert item["incident_id"] == fakes.INCIDENT and item["verdict"] == "malicious"
    assert app.client.get("/incidents", params={"status": "done"}).json()["items"] == []
    assert app.client.get("/incidents", params={"limit": 101}).status_code == 422
    assert app.client.get("/incidents", params={"cursor": "junk"}).status_code == 422


def test_detail_has_the_report_the_proposals_and_the_trace_link() -> None:
    detail = logged_in().client.get(BASE).json()
    assert detail["report"]["verdict"] == "malicious"
    assert [p["gate_allowed"] for p in detail["proposals"]] == [True, False]
    assert detail["steps"][0]["llm_requests"] == 1
    assert detail["langfuse_url"] == "https://cloud.langfuse.com/project/p1/traces/abc"


def test_unknown_incident_is_404() -> None:
    app = logged_in()
    assert app.client.get("/incidents/00000000-0000-4000-8000-000000000000").status_code == 404


def test_alerts_are_read_by_the_incidents_ids() -> None:
    app = logged_in()
    [alert] = app.client.get(f"{BASE}/alerts").json()
    assert alert["label"] == "PortScan" and alert["top_features"][0]["name"] == "f"
    assert app.alerts.asked == sorted(fakes.payload()["alert_ids"])


def test_an_approval_is_recorded_with_the_session_user() -> None:
    app = logged_in()
    assert decide(app, fakes.ALLOWED) == 200
    [row] = app.store.decisions
    assert row["analyst"] == "analyst" and row["decision"] == "approved"


@pytest.mark.parametrize(
    ("store", "proposal", "why"),
    [
        ({}, "33333333-3333-4333-8333-333333333333", "wrong proposal"),
        ({}, fakes.BLOCKED, "gate blocked"),
        ({"status": "done"}, fakes.ALLOWED, "not awaiting approval"),
        ({"latest_revision": 2}, fakes.ALLOWED, "older revision"),
    ],
)
def test_refused_decisions_are_409(store: dict[str, object], proposal: str, why: str) -> None:
    app = logged_in(**store)
    assert decide(app, proposal) == 409, why
    assert not app.store.decisions


def test_a_second_decision_is_409() -> None:
    app = logged_in()
    assert decide(app, fakes.ALLOWED) == 200
    assert decide(app, fakes.ALLOWED, "rejected") == 409
    assert len(app.store.decisions) == 1


def test_followups_are_queued_refused_without_budget_or_report_and_bounded() -> None:
    app = logged_in()
    url = f"{BASE}/followups"
    created = app.client.post(url, json={"question": "what else?"}, headers=fakes.HEADERS)
    assert created.status_code == 201 and created.json()["status"] == "queued"
    assert len(app.client.get(url).json()) == 1
    long = app.client.post(url, json={"question": "x" * 501}, headers=fakes.HEADERS)
    assert long.status_code == 422
    spent = logged_in(exhausted=True)
    assert spent.client.post(url, json={"question": "q"}, headers=fakes.HEADERS).status_code == 429
    empty = logged_in(report=False)
    assert empty.client.post(url, json={"question": "q"}, headers=fakes.HEADERS).status_code == 409


def test_requeue_is_admin_only_and_only_when_a_full_run_is_needed() -> None:
    url = f"/admin/incidents/{fakes.INCIDENT}/requeue"
    app = fakes.build(needs_full_run=True)
    app.login("admin")
    assert app.client.post(url, headers=fakes.HEADERS).status_code == 202
    assert app.store.requeues == [(fakes.INCIDENT, "admin")]
    done = fakes.build()
    done.login("admin")
    assert done.client.post(url, headers=fakes.HEADERS).status_code == 409


def test_meta_names_the_backend() -> None:
    assert logged_in(backend="scripted").client.get("/meta").json()["llm_backend"] == "scripted"
