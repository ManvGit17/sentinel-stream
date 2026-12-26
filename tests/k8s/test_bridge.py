"""The bridge manifests from fake `docker inspect` output, and the Secret (no cluster needed)."""

from __future__ import annotations

import base64
import json
import subprocess
from typing import Any

import pytest

from scripts import k8s
from scripts.k8s_bridge import SERVICES, addresses, manifest, render


def _container(service: str, ip: str, running: bool = True, network: str = "net") -> dict[str, Any]:
    return {
        "Config": {"Labels": {"com.docker.compose.service": service}},
        "State": {"Running": running},
        "NetworkSettings": {"Networks": {network: {"IPAddress": ip}}},
    }


def test_addresses_take_running_data_services_on_the_compose_network() -> None:
    inspected = [
        _container("kafka", "172.18.0.4"),
        _container("redis", "172.18.0.5", running=False),
        _container("mlflow", "172.19.0.9", network="other"),
        _container("flow-scorer", "172.18.0.7"),
    ]
    assert addresses(inspected, "net") == {"kafka": "172.18.0.4"}


def test_each_service_gets_a_service_without_selector_and_a_linked_slice() -> None:
    items = manifest({"clickhouse": "172.18.0.6"})["items"]
    service, piece = items
    assert (service["kind"], piece["kind"]) == ("Service", "EndpointSlice")
    assert service["metadata"]["name"] == "clickhouse"
    assert "selector" not in service["spec"]
    assert piece["metadata"]["labels"]["kubernetes.io/service-name"] == "clickhouse"
    assert piece["endpoints"][0]["addresses"] == ["172.18.0.6"]
    # A slice is matched to its Service by port name as well.
    assert {(p["name"], p["port"]) for p in service["spec"]["ports"]} == {
        (p["name"], p["port"]) for p in piece["ports"]
    }


def test_kafka_also_exists_for_keda_unless_keda_is_absent() -> None:
    found = {"kafka": "172.18.0.4", "redis": "172.18.0.5"}

    def places(extra: bool) -> set[tuple[str, str]]:
        items = manifest(found, extra)["items"]
        return {(i["metadata"]["namespace"], i["metadata"]["name"]) for i in items}

    assert ("keda", "kafka") in places(True) and ("keda", "redis") not in places(True)
    assert all(namespace == "sentinelstream" for namespace, _ in places(False))


def test_the_same_input_renders_the_same_manifest() -> None:
    found = {name: f"172.18.0.{i}" for i, name in enumerate(SERVICES, 2)}
    assert render(found) == render(dict(reversed(found.items())))


def test_the_bridge_creates_its_namespace_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """On a cluster that `up` did not make, as in the kind workflow, the namespace is missing."""
    applied: list[str] = []

    def kubectl(*args: str, **options: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == "apply":
            applied.append(json.loads(options["stdin"])["kind"])
        return subprocess.CompletedProcess(args, 0 if args[0] == "apply" else 1, "", "")

    node: list[dict[str, Any]] = [{"NetworkSettings": {"Networks": {"net": {}}}}]
    monkeypatch.setattr(k8s, "kubectl", kubectl)
    monkeypatch.setattr(k8s, "network", lambda: "net")
    monkeypatch.setattr(k8s, "compose_containers", lambda: [_container("kafka", "172.18.0.4")])
    monkeypatch.setattr(
        k8s, "run", lambda args, **_: subprocess.CompletedProcess(args, 0, json.dumps(node), "")
    )
    k8s.bridge()
    assert applied == ["Namespace", "List"]


def test_the_secret_holds_only_the_listed_names_that_have_a_value() -> None:
    env = {"POSTGRES_DB": "u", "LANGFUSE_HOST": "", "GRAFANA_ADMIN_PASSWORD": "x"}
    body = json.loads(k8s.secret_manifest(env))
    assert body["data"] == {"POSTGRES_DB": base64.b64encode(b"u").decode()}


def test_problems_names_what_is_not_ready() -> None:
    def item(name: str, status: str, reason: str = "") -> dict[str, Any]:
        condition = {"type": "Ready", "status": status, "reason": reason}
        return {"metadata": {"name": name}, "status": {"conditions": [condition]}}

    pods = {"items": [item("a", "True"), item("b", "False"), item("t", "False", "PodCompleted")]}
    scaled = {"items": [{"metadata": {"name": "new"}, "status": {}}]}
    assert k8s.problems(pods, scaled) == ["pod b is not Ready", "ScaledObject new is not Ready"]
