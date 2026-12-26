"""The chart against the rest of the repo: partitions, versions, limits, probes and users.

The tests that need rendered templates are skipped when `make k8s-tools` has not been run.
"""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import k8s
from scripts.k8s_tools import KUBECTL_VERSION, path_of

ROOT = Path(__file__).resolve().parents[2]
APPS = {"flow-scorer", "log-scorer", "agent-service", "correlator", "gateway", "console"}
needs_helm = pytest.mark.skipif(
    not path_of("helm").exists(), reason="helm is not installed (`make k8s-tools`)"
)


def _values(name: str = "values") -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((k8s.CHART / f"{name}.yaml").read_text("utf-8"))
    return loaded


@cache
def _render(name: str) -> tuple[str, list[dict[str, Any]]]:
    text = subprocess.run(
        [
            *(str(path_of("helm")), "template", "sentinelstream", str(k8s.CHART)),
            *("--namespace", "sentinelstream", "--values", str(k8s.CHART / f"{name}.yaml")),
        ],
        env=k8s.environment(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    return text, [doc for doc in yaml.safe_load_all(text) if doc]


def _workloads(name: str) -> dict[str, dict[str, Any]]:
    docs = _render(name)[1]
    return {d["metadata"]["name"]: d for d in docs if d["kind"] in ("StatefulSet", "Deployment")}


def test_max_replicas_equal_the_topic_partitions() -> None:
    topics = json.loads((ROOT / "infra/kafka/topics.json").read_text("utf-8"))["topics"]
    partitions = {t["name"]: t["partitions"] for t in topics}
    values = _values()
    assert values["flowScorer"]["autoscaling"]["maxReplicas"] == partitions["raw.flows"]
    assert values["logScorer"]["autoscaling"]["maxReplicas"] == partitions["raw.logs"]


def test_the_investigator_never_gets_a_second_replica() -> None:
    """Until taking an incident is atomic and recovery knows its owner (ADR 0044)."""
    for name in k8s.VALUES:
        service = _values(name).get("agentService", {})
        assert service.get("replicas", 1) == 1
        assert service.get("autoscaling", {}).get("maxReplicas", 1) == 1


def test_versions_match_the_repo() -> None:
    chart = yaml.safe_load((k8s.CHART / "Chart.yaml").read_text("utf-8"))
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    assert chart["appVersion"] == project["version"]
    node = yaml.safe_load(k8s.CLUSTER_CONFIG.read_text("utf-8"))["nodes"][0]["image"]
    assert f":{KUBECTL_VERSION}@sha256:" in node


def test_the_scrape_target_is_the_node_port() -> None:
    port = _values("values-kind")["agentService"]["metricsNodePort"]
    config = yaml.safe_load((ROOT / "infra/prometheus/prometheus.yml").read_text("utf-8"))
    jobs = {j["job_name"]: j["static_configs"][0]["targets"] for j in config["scrape_configs"]}
    assert jobs["agent-service-kind"] == [f"{k8s.NODE}:{port}"]


POSTGRES_ROLES = {
    "agent-service": ("investigator_service", "POSTGRES_INVESTIGATOR_PASSWORD"),
    "gateway": ("gateway_service", "POSTGRES_GATEWAY_PASSWORD"),
}


@pytest.mark.parametrize("service", POSTGRES_ROLES)
def test_compose_gives_each_service_its_own_postgres_role(service: str) -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text("utf-8"))["services"]
    role, variable = POSTGRES_ROLES[service]
    env = compose[service]["environment"]
    assert env["POSTGRES_USER"] == role
    assert env["POSTGRES_PASSWORD"] == f"${{{variable}:-}}"


@needs_helm
@pytest.mark.parametrize("service", POSTGRES_ROLES)
def test_the_chart_gives_each_service_its_own_postgres_role(service: str) -> None:
    role, variable = POSTGRES_ROLES[service]
    container = _workloads("values-all")[service]["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e for e in container["env"]}
    assert env["POSTGRES_USER"]["value"] == role
    assert env["POSTGRES_PASSWORD"]["valueFrom"]["secretKeyRef"]["key"] == variable


def test_the_charts_secret_has_no_owner_account() -> None:
    assert not {"POSTGRES_USER", "POSTGRES_PASSWORD"} & set(k8s.SECRET_KEYS)
    assert {variable for _, variable in POSTGRES_ROLES.values()} <= set(k8s.SECRET_KEYS)


def test_memory_limits_are_not_above_the_compose_limits() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text("utf-8"))["services"]
    values = _values()
    names = {"flowScorer": "flow-scorer", "logScorer": "log-scorer",
             "agentService": "agent-service", "correlator": "correlator",
             "gateway": "gateway", "console": "console"}  # fmt: skip
    for key, service in names.items():
        limit = compose[service]["deploy"]["resources"]["limits"]["memory"]
        chart = values[key]["resources"]["limits"]["memory"]
        assert int(chart.removesuffix("Mi")) <= int(limit.removesuffix("m")), service


def test_the_log_scorer_memory_matches_the_measurement() -> None:
    """The request covers one loaded model, the limit is the one `make scorer-memory` derived."""
    report = json.loads((ROOT / "eval/scoring/memory.json").read_text("utf-8"))
    run = next(r for r in report["runs"] if r["name"] == "log-scorer")
    one_model = max(
        s["cgroup_mib"] for s in run["steps"] if not s["step"].startswith("second model")
    )
    resources = _values()["logScorer"]["resources"]
    assert int(resources["requests"]["memory"].removesuffix("Mi")) >= one_model
    limit = int(resources["limits"]["memory"].removesuffix("Mi"))
    assert limit == report["limits"]["log-scorer"]["limit_mib"]


def test_the_correlator_memory_settings_match_the_measurement() -> None:
    """Heap, limit and request are the ones `make correlator-memory` derived (ADR 0017)."""
    runs = json.loads((ROOT / "eval/correlation/memory.json").read_text("utf-8"))["runs"]
    first, last = runs[0]["derived"], runs[-1]["derived"]
    dockerfile = (ROOT / "services/correlator/Dockerfile").read_text("utf-8")
    assert f"-Xmx{first['heap_mib']}m " in dockerfile
    assert "MaxRAMPercentage" not in dockerfile
    resources = _values()["correlator"]["resources"]
    assert resources["limits"]["memory"] == f"{last['limit_mib']}Mi"
    assert resources["requests"]["memory"] == f"{last['request_mib']}Mi"
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text("utf-8"))
    limit = compose["services"]["correlator"]["deploy"]["resources"]["limits"]["memory"]
    assert limit == f"{last['limit_mib']}m"


@needs_helm
@pytest.mark.parametrize("name", k8s.VALUES)
def test_every_container_has_limits_probes_and_a_plain_user(name: str) -> None:
    for workload in _workloads(name).values():
        spec = workload["spec"]["template"]["spec"]
        assert spec["securityContext"]["runAsNonRoot"] is True
        assert spec["securityContext"]["runAsUser"] > 0
        assert spec["enableServiceLinks"] is False
        for container in spec["containers"]:
            assert container["resources"]["limits"]["memory"]
            assert container["resources"]["requests"]
            assert container["livenessProbe"] and container["readinessProbe"]
            assert container["securityContext"]["readOnlyRootFilesystem"] is True


@needs_helm
def test_what_each_values_file_runs() -> None:
    assert set(_workloads("values")) == {"flow-scorer"}
    assert set(_workloads("values-ci")) == {"flow-scorer"}
    assert set(_workloads("values-kind")) == {"flow-scorer", "log-scorer", "agent-service"}
    assert set(_workloads("values-all")) == APPS


@needs_helm
def test_the_flow_scorer_has_a_stable_member_id() -> None:
    workload = _workloads("values-kind")["flow-scorer"]
    assert workload["kind"] == "StatefulSet"
    assert "replicas" not in workload["spec"]  # KEDA owns it; an upgrade must not reset it
    env = {e["name"]: e for e in workload["spec"]["template"]["spec"]["containers"][0]["env"]}
    field = env["KAFKA_GROUP_INSTANCE_ID"]["valueFrom"]["fieldRef"]["fieldPath"]
    assert field == "metadata.name"
    assert env["KAFKA_ASSIGNOR"]["value"] == "cooperative-sticky"


@needs_helm
def test_scaler_triggers() -> None:
    scaled = {
        d["metadata"]["name"]: d["spec"]
        for d in _render("values-kind")[1]
        if d["kind"] == "ScaledObject"
    }
    flow = scaled["flow-scorer"]["triggers"][0]
    assert flow["type"] == "kafka"
    assert flow["metadata"]["topic"] == "raw.flows"
    assert flow["metadata"]["bootstrapServers"] == "kafka.sentinelstream.svc.cluster.local:9092"
    agent = scaled["agent-service"]["triggers"][0]
    assert (agent["type"], agent["metadata"]["query"]) == ("prometheus", "max(inv_queue_depth)")
    assert not any(d["kind"] == "ScaledObject" for d in _render("values-ci")[1])


@needs_helm
def test_secrets_are_only_referenced() -> None:
    text, docs = _render("values-all")
    assert not any(d["kind"] == "Secret" for d in docs)
    used = set(re.findall(r"key: ([A-Z_]+)", text))
    assert used <= set(k8s.SECRET_KEYS)
